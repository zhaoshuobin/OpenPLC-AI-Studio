/**
 * 模拟 BLE 设备与文件中继引擎（未做真机验证）
 *
 * 1. SimulatedBleDevice：
 *    - 维护真实设备侧 Uint8Array 接收缓冲区 rxBuffer、attemptId、receivedOffset、lastSeq 与状态机
 *    - 严格协商单包上限 chunkMax = min(MTU - 3, CHARACTERISTIC_BYTES)
 *    - 每帧 writeChunk 校验连接态、分块长度上限、连续 seq/offset 及逐帧 IEEE CRC-32
 *    - 断线重连后保留已写入 rxBuffer 与 receivedOffset，支持按设备确认偏移 RESUME 续传
 *    - END 阶段独立在设备侧对 rxBuffer 全量计算纯 JS SHA-256，校验一致才进入 VERIFYING
 *    - COMMIT 仅允许从 VERIFYING 迁移到 COMMITTED（绝不提前提交）
 *
 * 2. MockBleRelay：
 *    - 编排 SimulatedBleDevice 与服务端严格状态机 (/api/download-tasks/{id}/events)
 *    - 支持注入 requestFn / pacingDelayMs，便于 Node.js 单元测试直接跑通协议全链路
 */
const PROTOCOL = require('../config/protocol')
const { sha256Bytes } = require('./sha256')
const { crc32Bytes } = require('./crc32')

function sleep(ms) {
  if (!ms || ms <= 0) return Promise.resolve()
  return new Promise((r) => setTimeout(r, ms))
}

function defaultRequestJson(path, method, data) {
  const { requestJson } = require('./api')
  return requestJson(path, method, data)
}

class SimulatedBleDevice {
  constructor(options = {}) {
    this.deviceInfo = options.deviceInfo || PROTOCOL.MOCK_DEVICE
    this.connected = false
    this.mtu = PROTOCOL.BLE.DEFAULT_MTU
    this.characteristicBytes = PROTOCOL.BLE.CHARACTERISTIC_BYTES
    this.chunkMax = Math.min(
      this.mtu - PROTOCOL.BLE.ATT_HEADER_BYTES,
      this.characteristicBytes
    )
    this.state = 'IDLE'
    this.attemptId = 0
    this.totalBytes = 0
    this.rxBuffer = null
    this.receivedOffset = 0
    this.lastSeq = 0
    this.computedSha256 = ''
  }

  connect(params = {}) {
    const mtu = params.mtu !== undefined ? Number(params.mtu) : PROTOCOL.BLE.DEFAULT_MTU
    const characteristicBytes =
      params.characteristicBytes !== undefined
        ? Number(params.characteristicBytes)
        : PROTOCOL.BLE.CHARACTERISTIC_BYTES
    if (
      !Number.isFinite(mtu) ||
      !Number.isFinite(characteristicBytes) ||
      mtu <= PROTOCOL.BLE.ATT_HEADER_BYTES ||
      characteristicBytes <= 0
    ) {
      throw new Error('INVALID_BLE_PARAMS: MTU 或特征缓冲区长度必须为合法有限正数')
    }
    this.mtu = mtu
    this.characteristicBytes = characteristicBytes
    this.chunkMax = Math.min(
      this.mtu - PROTOCOL.BLE.ATT_HEADER_BYTES,
      this.characteristicBytes
    )
    this.connected = true
    return {
      connected: true,
      mtu: this.mtu,
      characteristicBytes: this.characteristicBytes,
      chunkMax: this.chunkMax,
      device: this.deviceInfo,
    }
  }

  begin(totalBytes) {
    if (!this.connected) {
      throw new Error('DEVICE_DISCONNECTED: 请先连接模拟 BLE 设备')
    }
    if (!Number.isInteger(totalBytes) || totalBytes <= 0) {
      throw new Error(`INVALID_TOTAL_BYTES: totalBytes=${totalBytes}`)
    }
    this.attemptId += 1
    this.totalBytes = totalBytes
    this.rxBuffer = new Uint8Array(totalBytes)
    this.receivedOffset = 0
    this.lastSeq = 0
    this.computedSha256 = ''
    this.state = 'TRANSFERRING'
    return {
      attemptId: this.attemptId,
      totalBytes: this.totalBytes,
      mtu: this.mtu,
      characteristicBytes: this.characteristicBytes,
      chunkMax: this.chunkMax,
      state: this.state,
    }
  }

  writeChunk(chunk, seq, offsetEnd, crc32) {
    if (!this.connected) {
      throw new Error('DEVICE_DISCONNECTED: BLE 链路未连接，拒绝写入分块')
    }
    if (this.state !== 'TRANSFERRING') {
      throw new Error(`INVALID_STATE: 当前设备状态 ${this.state} 不允许 writeChunk`)
    }
    if (!(chunk instanceof Uint8Array) || chunk.length === 0) {
      throw new Error('INVALID_CHUNK: 分块必须为非空 Uint8Array')
    }
    if (chunk.length > this.chunkMax) {
      throw new Error(
        `CHUNK_OVERFLOW: 分块大小 ${chunk.length}B 超过协商上限 ${this.chunkMax}B`
      )
    }
    if (seq !== this.lastSeq + 1) {
      throw new Error(`SEQ_MISMATCH: 期望 seq=${this.lastSeq + 1}，收到 seq=${seq}`)
    }
    const expectedOffsetEnd = this.receivedOffset + chunk.length
    if (offsetEnd !== expectedOffsetEnd || offsetEnd > this.totalBytes) {
      throw new Error(
        `OFFSET_MISMATCH: 期望 offset=${expectedOffsetEnd} (<= ${this.totalBytes})，收到 ${offsetEnd}`
      )
    }
    if (!crc32 || typeof crc32 !== 'string') {
      throw new Error(`CRC_REQUIRED: seq=${seq} 缺少 CRC32 校验码`)
    }
    const actualCrc = crc32Bytes(chunk)
    if (crc32.toLowerCase().trim() !== actualCrc) {
      throw new Error(
        `CRC_MISMATCH: seq=${seq} CRC32 不匹配 (received=${crc32}, actual=${actualCrc})`
      )
    }

    // 真实写入设备侧接收缓冲区
    this.rxBuffer.set(chunk, this.receivedOffset)
    this.receivedOffset = offsetEnd
    this.lastSeq = seq
    return {
      ack: true,
      attemptId: this.attemptId,
      seq,
      offset: this.receivedOffset,
      chunkSize: chunk.length,
      crc32: actualCrc,
    }
  }

  disconnect() {
    this.connected = false
    if (this.state === 'TRANSFERRING' || this.state === 'VERIFYING') {
      this.state = 'FAILED'
    }
    return {
      connected: false,
      state: this.state,
      receivedOffset: this.receivedOffset,
      lastSeq: this.lastSeq,
    }
  }

  reconnectAndResume() {
    if (this.state !== 'FAILED') {
      throw new Error(`INVALID_STATE: 设备状态 ${this.state} 不允许 RESUME`)
    }
    this.connected = true
    this.state = 'TRANSFERRING'
    return {
      connected: true,
      state: this.state,
      attemptId: this.attemptId,
      confirmedOffset: this.receivedOffset,
      lastSeq: this.lastSeq,
    }
  }

  end(totalBytes, expectedSha256) {
    if (!this.connected) {
      throw new Error('DEVICE_DISCONNECTED: 设备未连接，无法执行 END 校验')
    }
    if (this.state !== 'TRANSFERRING') {
      throw new Error(`INVALID_STATE: 当前设备状态 ${this.state} 不允许 END`)
    }
    if (totalBytes !== this.totalBytes || this.receivedOffset !== this.totalBytes) {
      throw new Error(
        `INCOMPLETE_TRANSFER: 设备已接收 ${this.receivedOffset}B / 总大小 ${this.totalBytes}B`
      )
    }
    // 独立在设备侧对完整 rxBuffer 计算 SHA-256
    const deviceSha = sha256Bytes(this.rxBuffer)
    if (expectedSha256 && deviceSha !== expectedSha256.toLowerCase().trim()) {
      this.state = 'FAILED'
      throw new Error(
        `CHECKSUM_MISMATCH: 设备 rxBuffer SHA-256=${deviceSha} != 期望 ${expectedSha256}`
      )
    }
    this.computedSha256 = deviceSha
    this.state = 'VERIFYING'
    return {
      verified: true,
      state: this.state,
      totalBytes: this.totalBytes,
      sha256: deviceSha,
    }
  }

  commit(expectedSha256) {
    if (!this.connected) {
      throw new Error('DEVICE_DISCONNECTED: 设备未连接，无法 COMMIT')
    }
    if (this.state !== 'VERIFYING') {
      throw new Error(
        `INVALID_STATE_TRANSITION: 仅在 END 校验通过进入 VERIFYING 后才允许 COMMIT (当前: ${this.state})`
      )
    }
    if (!expectedSha256 || expectedSha256.toLowerCase().trim() !== this.computedSha256) {
      throw new Error('CHECKSUM_MISMATCH: COMMIT SHA-256 与设备校验摘要不一致')
    }
    this.state = 'COMMITTED'
    return {
      committed: true,
      state: this.state,
      totalBytes: this.totalBytes,
      sha256: this.computedSha256,
    }
  }

  abort() {
    this.state = 'ABORTED'
    return {
      aborted: true,
      state: this.state,
      offset: this.receivedOffset,
    }
  }

  getStatus() {
    return {
      mode: PROTOCOL.MODE_BADGE,
      connected: this.connected,
      state: this.state,
      mtu: this.mtu,
      characteristicBytes: this.characteristicBytes,
      chunkMax: this.chunkMax,
      attemptId: this.attemptId,
      totalBytes: this.totalBytes,
      confirmedOffset: this.receivedOffset,
      lastSeq: this.lastSeq,
    }
  }
}

class MockBleRelay {
  constructor(onLog, onProgress, options = {}) {
    this.onLog = onLog || (() => {})
    this.onProgress = onProgress || (() => {})
    this.requestFn = options.requestFn || defaultRequestJson
    this.pacingDelayMs =
      options.pacingDelayMs !== undefined ? options.pacingDelayMs : PROTOCOL.BLE.PACING_DELAY_MS
    this.device = options.device || new SimulatedBleDevice()
    this.aborted = false
  }

  log(msg) {
    const now = new Date()
    const ts = `${String(now.getHours()).padStart(2, '0')}:${String(now.getMinutes()).padStart(2, '0')}:${String(now.getSeconds()).padStart(2, '0')}`
    this.onLog(`[${ts}] ${msg}`)
  }

  async connectMockDevice(params = {}) {
    this.log(`[BLE-MOCK] 扫描到设备 ${this.device.deviceInfo.device_uid} (RSSI=${this.device.deviceInfo.rssi}dBm)`)
    await sleep(Math.min(this.pacingDelayMs * 3, 180))
    const info = this.device.connect(params)
    this.log(
      `[BLE-MOCK] 连接成功（未做真机验证）| MTU=${info.mtu}B, 特征缓冲=${info.characteristicBytes}B -> 单包上限=${info.chunkMax}B`
    )
    return info
  }

  abort() {
    this.aborted = true
    this.log('[BLE-MOCK] 收到用户 ABORT 指令，将在当前安全检查点中止中继并上报服务端...')
  }

  async _finalizeAbort(taskId, attemptTag, seq, offset, totalBytes, localSha) {
    this.device.abort()
    await this.requestFn(PROTOCOL.API.DOWNLOAD_TASK_EVENTS(taskId), 'POST', {
      event_key: `MP_ABORT:${taskId}:${attemptTag}:${seq}`,
      event_type: PROTOCOL.EVENTS.ABORT,
      seq,
      offset,
      detail: { reason: 'user_aborted_in_miniprogram' },
    })
    this.onProgress({
      percent: totalBytes > 0 ? Math.round((offset / totalBytes) * 100) : 0,
      status: 'ABORTED',
      offset,
      totalBytes,
    })
    return { status: 'ABORTED', sha256: localSha, offset, totalBytes }
  }

  getStatus() {
    return this.device.getStatus()
  }

  async relayPackageToDevice({
    taskId,
    arrayBuffer,
    expectedSha256,
    simulateInterrupt = false,
    alreadyFetched = false,
  }) {
    if (!this.device.connected) {
      throw new Error('请先扫描并连接模拟 AI-PLC 设备')
    }
    this.aborted = false
    const bytes = arrayBuffer instanceof Uint8Array ? arrayBuffer : new Uint8Array(arrayBuffer)
    const totalBytes = bytes.length
    const localSha = sha256Bytes(bytes)

    // 1. CLIENT_FETCHED (使用与服务端一致的幂等 event_key，若拉包时已携带 task_id 触发则不再重复上报)
    this.log(`[HTTP] 发布包拉取完成 (${totalBytes}B)，客户端 SHA-256=${localSha.slice(0, 16)}...`)
    if (!alreadyFetched) {
      await this.requestFn(PROTOCOL.API.DOWNLOAD_TASK_EVENTS(taskId), 'POST', {
        event_key: `HTTP_FETCH:${taskId}`,
        event_type: PROTOCOL.EVENTS.CLIENT_FETCHED,
        seq: 0,
        offset: 0,
        detail: { source: 'miniprogram_simulated_ble', note: 'HTTP拉包完成(未提交设备)' },
      })
    }

    // 2. BEGIN（初始化设备侧 rxBuffer，并让服务端递增 attempt_id）
    const beginInfo = this.device.begin(totalBytes)
    const attemptTag = `a${beginInfo.attemptId}`
    this.log(
      `[BLE-TX] BEGIN (${attemptTag}) | total=${totalBytes}B | mtu=${beginInfo.mtu}B | chunkMax=${beginInfo.chunkMax}B`
    )
    await this.requestFn(PROTOCOL.API.DOWNLOAD_TASK_EVENTS(taskId), 'POST', {
      event_key: `MP_BEGIN:${taskId}:${attemptTag}`,
      event_type: PROTOCOL.EVENTS.BEGIN,
      seq: 0,
      offset: 0,
      detail: {
        mtu: beginInfo.mtu,
        characteristic_bytes: beginInfo.characteristicBytes,
        chunk_max: beginInfo.chunkMax,
      },
    })

    // 3. DATA 分块 (含 IEEE CRC-32) + 设备侧写入确认 + ACK (+ 可选模拟断线 RESUME)
    let offset = 0
    let seq = 1
    let interruptedOnce = false
    const halfPoint = Math.max(beginInfo.chunkMax, Math.floor(totalBytes / 2))

    while (offset < totalBytes) {
      if (this.aborted) {
        return await this._finalizeAbort(taskId, attemptTag, seq, offset, totalBytes, localSha)
      }

      const end = Math.min(totalBytes, offset + beginInfo.chunkMax)
      const chunk = bytes.subarray(offset, end)
      const chunkCrc = crc32Bytes(chunk)
      await sleep(this.pacingDelayMs)

      // 睡眠期间若用户点击 ABORT，在 writeChunk 前干净中止并上报服务端 ABORT，消除 INVALID_STATE 竞态
      if (this.aborted) {
        return await this._finalizeAbort(taskId, attemptTag, seq, offset, totalBytes, localSha)
      }

      // 真实写入 SimulatedBleDevice 接收缓冲并由设备校验 CRC32 / seq / offset
      const devAck = this.device.writeChunk(chunk, seq, end, chunkCrc)

      // 上报 DATA (携带强制 crc32 与 chunk_size) + 设备 ACK
      await this.requestFn(PROTOCOL.API.DOWNLOAD_TASK_EVENTS(taskId), 'POST', {
        event_key: `MP_DATA:${taskId}:${attemptTag}:${seq}:${end}`,
        event_type: PROTOCOL.EVENTS.DATA,
        seq,
        offset: end,
        chunk_size: chunk.length,
        crc32: chunkCrc,
        detail: { chunk_bytes: chunk.length },
      })
      await this.requestFn(PROTOCOL.API.DOWNLOAD_TASK_EVENTS(taskId), 'POST', {
        event_key: `MP_ACK:${taskId}:${attemptTag}:${seq}:${end}`,
        event_type: PROTOCOL.EVENTS.ACK,
        seq,
        offset: end,
        detail: { device_ack: devAck.ack, crc32: devAck.crc32 },
      })

      offset = devAck.offset
      const pct = Math.round((offset / totalBytes) * 100)
      this.log(
        `[BLE-DATA/ACK] seq=${seq} (+${chunk.length}B, crc32=${chunkCrc}) -> rxOffset=${offset}/${totalBytes}B (${pct}%)`
      )
      this.onProgress({ percent: pct, status: 'TRANSFERRING', offset, totalBytes })

      // 模拟蓝牙链路中断 + 重连查询设备已确认偏移 + RESUME 断点续传
      if (simulateInterrupt && !interruptedOnce && offset >= halfPoint && offset < totalBytes) {
        interruptedOnce = true
        const disc = this.device.disconnect()
        this.log(`[BLE-WARN] 模拟蓝牙链路中断于 rxOffset=${disc.receivedOffset}B！上报 FAILED...`)
        await this.requestFn(PROTOCOL.API.DOWNLOAD_TASK_EVENTS(taskId), 'POST', {
          event_key: `MP_FAIL:${taskId}:${attemptTag}:${seq}:${disc.receivedOffset}`,
          event_type: PROTOCOL.EVENTS.FAILED,
          seq,
          offset: disc.receivedOffset,
          detail: { reason: 'simulated_ble_disconnect' },
        })
        this.onProgress({ percent: pct, status: 'FAILED (重连中...)', offset: disc.receivedOffset, totalBytes })
        await sleep(Math.min(this.pacingDelayMs * 6, 350))

        if (this.aborted) {
          return await this._finalizeAbort(taskId, attemptTag, seq, disc.receivedOffset, totalBytes, localSha)
        }

        const resumeInfo = this.device.reconnectAndResume()
        this.log(
          `[BLE-RESUME] 重连成功！查询设备已确认 rxOffset=${resumeInfo.confirmedOffset}B (lastSeq=${resumeInfo.lastSeq})，发送 RESUME`
        )
        await this.requestFn(PROTOCOL.API.DOWNLOAD_TASK_EVENTS(taskId), 'POST', {
          event_key: `MP_RESUME:${taskId}:${attemptTag}:${resumeInfo.lastSeq}:${resumeInfo.confirmedOffset}`,
          event_type: PROTOCOL.EVENTS.RESUME,
          seq: resumeInfo.lastSeq,
          offset: resumeInfo.confirmedOffset,
          detail: { resume_from: resumeInfo.confirmedOffset },
        })
        offset = resumeInfo.confirmedOffset
        seq = resumeInfo.lastSeq
      }

      seq += 1
    }

    if (this.aborted) {
      return await this._finalizeAbort(taskId, attemptTag, seq, offset, totalBytes, localSha)
    }

    // 4. END：在模拟设备侧对完整 rxBuffer 独立重算 SHA-256 并比对
    const devEnd = this.device.end(totalBytes, expectedSha256)
    this.log(
      `[BLE-END] 设备侧 rxBuffer 重算 SHA-256=${devEnd.sha256.slice(0, 16)}... (总长度=${totalBytes}B，校验通过 -> VERIFYING)`
    )
    await this.requestFn(PROTOCOL.API.DOWNLOAD_TASK_EVENTS(taskId), 'POST', {
      event_key: `MP_END:${taskId}:${attemptTag}:${seq}:${totalBytes}`,
      event_type: PROTOCOL.EVENTS.END,
      seq,
      offset: totalBytes,
      sha256: devEnd.sha256,
      detail: { device_rx_verified: true },
    })
    this.onProgress({ percent: 100, status: 'VERIFYING', offset: totalBytes, totalBytes })
    await sleep(Math.min(this.pacingDelayMs * 3, 180))

    // 5. COMMIT：仅在设备侧进入 VERIFYING 且执行 COMMIT ACK 后，服务端才可落盘 COMMITTED
    const devCommit = this.device.commit(devEnd.sha256)
    const commitRes = await this.requestFn(PROTOCOL.API.DOWNLOAD_TASK_EVENTS(taskId), 'POST', {
      event_key: `MP_COMMIT:${taskId}:${attemptTag}:${seq + 1}:${totalBytes}`,
      event_type: PROTOCOL.EVENTS.COMMIT,
      seq: seq + 1,
      offset: totalBytes,
      sha256: devCommit.sha256,
      detail: { device_commit_ack: true, simulated: true },
    })
    const finalStatus = (commitRes && commitRes.task_status) || devCommit.state
    this.log(`[BLE-COMMIT] 收到模拟设备 COMMIT ACK -> 服务端任务状态已落盘为 ${finalStatus}！`)
    this.onProgress({ percent: 100, status: finalStatus, offset: totalBytes, totalBytes })
    return { status: finalStatus, sha256: devCommit.sha256, totalBytes }
  }
}

module.exports = {
  SimulatedBleDevice,
  MockBleRelay,
}
