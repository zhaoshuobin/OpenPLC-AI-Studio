/**
 * OpenPLC-AI-Studio M5 BLE 中继协议零依赖 Node.js 单元测试
 * 覆盖：
 * 1. 纯 JS IEEE CRC-32 与 SHA-256 标准测试向量及 Node crypto 交叉比对
 * 2. MTU 与特征缓冲上限协商：chunkMax = min(MTU - 3, CHARACTERISTIC_BYTES)
 * 3. SimulatedBleDevice 严格校验：CRC 篡改、乱序 seq、越界 offset、超长 chunk、提前 COMMIT、篡改 rxBuffer
 * 4. MockBleRelay 完整闭环：正常全量下发 -> COMMITTED
 * 5. MockBleRelay 断线重连闭环：中途中断 FAILED -> RESUME 按设备确认偏移续传 -> COMMITTED
 * 6. MockBleRelay 用户中止闭环：ABORT -> ABORTED
 */
const assert = require('assert')
const crypto = require('crypto')
const PROTOCOL = require('../config/protocol')
const { sha256Bytes } = require('../utils/sha256')
const { crc32Bytes } = require('../utils/crc32')
const { SimulatedBleDevice, MockBleRelay } = require('../utils/ble_mock_relay')

function makeSamplePayload(size) {
  const buf = new Uint8Array(size)
  for (let i = 0; i < size; i++) {
    buf[i] = (i * 31 + 17) & 0xff
  }
  return buf
}

/**
 * 模拟服务端 /api/download-tasks/{id}/events 严格状态机（与 M2 后端规则一致）
 */
function createStrictMockBackend(payloadBytes) {
  const expectedSha = crypto.createHash('sha256').update(payloadBytes).digest('hex')
  const state = {
    status: 'PACKAGE_READY',
    attemptId: 0,
    totalBytes: payloadBytes.length,
    confirmedOffset: 0,
    lastSeq: 0,
    expectedSha,
    events: [],
    eventKeys: new Set(),
  }

  async function requestFn(path, method, body) {
    assert.strictEqual(method, 'POST')
    assert.ok(path.includes('/events'), `unexpected path: ${path}`)
    if (body.event_key && state.eventKeys.has(body.event_key)) {
      return { idempotent: true, task_status: state.status }
    }
    const etype = body.event_type
    if (state.status === 'COMMITTED' || state.status === 'ABORTED') {
      throw new Error(`HTTP 409 [TASK_TERMINATED]: ${state.status}`)
    }

    if (etype === 'CLIENT_FETCHED') {
      assert.ok(['CREATED', 'PACKAGE_READY', 'CLIENT_FETCHED'].includes(state.status))
      state.status = 'CLIENT_FETCHED'
    } else if (etype === 'BEGIN') {
      assert.ok(['CREATED', 'PACKAGE_READY', 'CLIENT_FETCHED', 'FAILED'].includes(state.status))
      state.attemptId += 1
      state.status = 'TRANSFERRING'
      state.confirmedOffset = 0
      state.lastSeq = 0
    } else if (etype === 'DATA') {
      assert.strictEqual(state.status, 'TRANSFERRING')
      assert.strictEqual(body.seq, state.lastSeq + 1)
      const start = state.confirmedOffset
      const end = body.offset
      assert.ok(end > start && end <= state.totalBytes)
      assert.strictEqual(body.chunk_size, end - start)
      assert.ok(body.crc32 && body.crc32.length === 8, 'DATA must carry 8-hex crc32')
      const expectedCrc = crc32Bytes(payloadBytes.subarray(start, end))
      assert.strictEqual(body.crc32, expectedCrc, 'DATA crc32 mismatch on backend')
    } else if (etype === 'ACK') {
      assert.strictEqual(state.status, 'TRANSFERRING')
      assert.strictEqual(body.seq, state.lastSeq + 1)
      const matchingData = state.events.find(
        (ev) =>
          ev.attemptId === state.attemptId &&
          ev.event_type === 'DATA' &&
          ev.seq === body.seq &&
          ev.offset === body.offset
      )
      assert.ok(matchingData, 'ACK without matching DATA in current attempt')
      state.confirmedOffset = body.offset
      state.lastSeq = body.seq
    } else if (etype === 'FAILED') {
      assert.ok(['TRANSFERRING', 'VERIFYING'].includes(state.status))
      state.status = 'FAILED'
    } else if (etype === 'RESUME') {
      assert.ok(['FAILED', 'TRANSFERRING'].includes(state.status))
      assert.strictEqual(body.offset, state.confirmedOffset)
      state.status = 'TRANSFERRING'
    } else if (etype === 'END') {
      assert.strictEqual(state.status, 'TRANSFERRING')
      assert.strictEqual(state.confirmedOffset, state.totalBytes)
      assert.strictEqual(body.offset, state.totalBytes)
      assert.strictEqual(body.sha256, state.expectedSha)
      state.status = 'VERIFYING'
    } else if (etype === 'COMMIT') {
      assert.strictEqual(state.status, 'VERIFYING')
      assert.strictEqual(body.sha256, state.expectedSha)
      state.status = 'COMMITTED'
    } else if (etype === 'ABORT') {
      state.status = 'ABORTED'
    } else {
      throw new Error(`Unknown event_type: ${etype}`)
    }

    if (body.event_key) state.eventKeys.add(body.event_key)
    state.events.push({ attemptId: state.attemptId, ...body })
    return {
      idempotent: false,
      task_status: state.status,
      attempt_id: state.attemptId,
      confirmed_offset: state.confirmedOffset,
      last_seq: state.lastSeq,
    }
  }

  return { state, requestFn, expectedSha }
}

async function runTests() {
  const passed = []

  // Test 1: Pure JS CRC-32 & SHA-256 vectors
  {
    assert.strictEqual(crc32Bytes('123456789'), 'cbf43926', 'IEEE 802.3 CRC32 standard check vector')
    assert.strictEqual(crc32Bytes(new Uint8Array(0)), '00000000')
    const sample = makeSamplePayload(1024)
    const nodeSha = crypto.createHash('sha256').update(sample).digest('hex')
    assert.strictEqual(sha256Bytes(sample), nodeSha, 'Pure-JS SHA-256 must match Node crypto')
    assert.strictEqual(
      sha256Bytes('abc'),
      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad'
    )
    passed.push('1. Pure-JS IEEE CRC-32 & SHA-256 vectors match reference implementations')
  }

  // Test 2: MTU & characteristic buffer negotiation
  {
    const dev = new SimulatedBleDevice()
    const c1 = dev.connect()
    assert.strictEqual(c1.mtu, 247)
    assert.strictEqual(c1.characteristicBytes, 200)
    assert.strictEqual(c1.chunkMax, 200, 'min(247 - 3, 200) must equal 200')

    const c2 = dev.connect({ mtu: 185, characteristicBytes: 200 })
    assert.strictEqual(c2.chunkMax, 182, 'min(185 - 3, 200) must equal 182')
    passed.push('2. BLE MTU & characteristic buffer chunkMax negotiation')
  }

  // Test 3: SimulatedBleDevice strict error rejections
  {
    const dev = new SimulatedBleDevice()
    dev.connect()
    const payload = makeSamplePayload(450)
    dev.begin(payload.length)

    // 3a. Chunk overflow (> chunkMax)
    assert.throws(
      () => dev.writeChunk(new Uint8Array(201), 1, 201, crc32Bytes(new Uint8Array(201))),
      /CHUNK_OVERFLOW/
    )

    // 3b. Missing CRC32
    const c1 = payload.subarray(0, 200)
    assert.throws(() => dev.writeChunk(c1, 1, 200, ''), /CRC_REQUIRED/)

    // 3c. Tampered CRC32
    assert.throws(() => dev.writeChunk(c1, 1, 200, 'deadbeef'), /CRC_MISMATCH/)

    // 3d. Out-of-order seq
    assert.throws(() => dev.writeChunk(c1, 2, 200, crc32Bytes(c1)), /SEQ_MISMATCH/)

    // 3e. Valid chunk 1 accepted
    const ack1 = dev.writeChunk(c1, 1, 200, crc32Bytes(c1))
    assert.strictEqual(ack1.offset, 200)

    // 3f. Premature COMMIT before END
    assert.throws(() => dev.commit(sha256Bytes(payload)), /INVALID_STATE_TRANSITION/)

    // 3g. Premature END before full bytes received
    assert.throws(() => dev.end(payload.length, sha256Bytes(payload)), /INCOMPLETE_TRANSFER/)

    // 3h. Complete remaining chunks, then pass wrong expectedSha256 at END -> rejected
    const c2 = payload.subarray(200, 400)
    const c3 = payload.subarray(400, 450)
    dev.writeChunk(c2, 2, 400, crc32Bytes(c2))
    dev.writeChunk(c3, 3, 450, crc32Bytes(c3))
    assert.throws(() => dev.end(payload.length, '0'.repeat(64)), /CHECKSUM_MISMATCH/)

    passed.push('3. SimulatedBleDevice rejects overflow, bad CRC32, bad seq, premature COMMIT & bad SHA-256')
  }

  // Test 4: Full normal relay to COMMITTED with independent rxBuffer SHA-256
  {
    const payload = makeSamplePayload(913)
    const mock = createStrictMockBackend(payload)
    const relay = new MockBleRelay(null, null, {
      requestFn: mock.requestFn,
      pacingDelayMs: 0,
    })
    await relay.connectMockDevice()
    const res = await relay.relayPackageToDevice({
      taskId: 101,
      arrayBuffer: payload,
      expectedSha256: mock.expectedSha,
      simulateInterrupt: false,
    })

    assert.strictEqual(res.status, 'COMMITTED')
    assert.strictEqual(res.sha256, mock.expectedSha)
    assert.strictEqual(mock.state.status, 'COMMITTED')
    assert.strictEqual(mock.state.confirmedOffset, payload.length)
    // Verify device rxBuffer bytes match original payload byte-for-byte
    assert.deepStrictEqual(relay.device.rxBuffer, payload)
    // 913 / 200 => 5 DATA chunks + 5 ACK frames
    const dataEvents = mock.state.events.filter((e) => e.event_type === 'DATA')
    assert.strictEqual(dataEvents.length, 5)
    assert.ok(dataEvents.every((e) => e.chunk_size <= 200 && e.crc32.length === 8))
    passed.push('4. Normal full BLE relay completes COMMITTED with byte-exact device rxBuffer')
  }

  // Test 5: Mid-transfer disconnect + FAILED + RESUME from confirmed offset -> COMMITTED
  {
    const payload = makeSamplePayload(1050)
    const mock = createStrictMockBackend(payload)
    const relay = new MockBleRelay(null, null, {
      requestFn: mock.requestFn,
      pacingDelayMs: 0,
    })
    await relay.connectMockDevice()
    const res = await relay.relayPackageToDevice({
      taskId: 102,
      arrayBuffer: payload,
      expectedSha256: mock.expectedSha,
      simulateInterrupt: true,
    })

    assert.strictEqual(res.status, 'COMMITTED')
    assert.strictEqual(mock.state.status, 'COMMITTED')
    assert.deepStrictEqual(relay.device.rxBuffer, payload)
    const types = mock.state.events.map((e) => e.event_type)
    assert.ok(types.includes('FAILED'), 'Interrupt flow must report FAILED')
    assert.ok(types.includes('RESUME'), 'Interrupt flow must report RESUME')
    const failEv = mock.state.events.find((e) => e.event_type === 'FAILED')
    const resumeEv = mock.state.events.find((e) => e.event_type === 'RESUME')
    assert.strictEqual(resumeEv.offset, failEv.offset, 'RESUME offset must match device confirmed offset')
    assert.ok(resumeEv.offset > 0 && resumeEv.offset < payload.length)
    passed.push('5. Mid-transfer disconnect FAILED -> RESUME from confirmed offset -> COMMITTED')
  }

  // Test 6: ABORT mid-transfer cleanly stops
  {
    const payload = makeSamplePayload(800)
    const mock = createStrictMockBackend(payload)
    let dataCount = 0
    const relay = new MockBleRelay(null, null, {
      requestFn: async (path, method, body) => {
        const out = await mock.requestFn(path, method, body)
        if (body.event_type === 'ACK') {
          dataCount += 1
          if (dataCount === 1) relay.abort()
        }
        return out
      },
      pacingDelayMs: 0,
    })
    await relay.connectMockDevice()
    const res = await relay.relayPackageToDevice({
      taskId: 103,
      arrayBuffer: payload,
      expectedSha256: mock.expectedSha,
    })
    assert.strictEqual(res.status, 'ABORTED')
    assert.strictEqual(mock.state.status, 'ABORTED')
    assert.strictEqual(res.offset, 200)
    passed.push('6. Mid-transfer ABORT cleanly stops and marks task ABORTED')
  }

  // Test 7 (B3-01): Non-finite MTU / characteristicBytes (NaN / Infinity) rejected
  {
    const dev = new SimulatedBleDevice()
    assert.throws(() => dev.connect({ mtu: NaN }), /INVALID_BLE_PARAMS/)
    assert.throws(() => dev.connect({ mtu: Infinity }), /INVALID_BLE_PARAMS/)
    assert.throws(() => dev.connect({ characteristicBytes: NaN }), /INVALID_BLE_PARAMS/)
    assert.throws(() => dev.connect({ mtu: 3 }), /INVALID_BLE_PARAMS/)
    passed.push('7. Non-finite/invalid MTU and characteristicBytes (NaN/Infinity) are rejected')
  }

  // Test 8 (B3-01): Async abort during pacing sleep exits cleanly without INVALID_STATE and reports ABORT to backend
  {
    const payload = makeSamplePayload(1000)
    const mock = createStrictMockBackend(payload)
    const relay = new MockBleRelay(null, null, {
      requestFn: mock.requestFn,
      pacingDelayMs: 40,
    })
    await relay.connectMockDevice()
    const timer = setTimeout(() => relay.abort(), 15)
    const res = await relay.relayPackageToDevice({
      taskId: 104,
      arrayBuffer: payload,
      expectedSha256: mock.expectedSha,
      alreadyFetched: true,
    })
    clearTimeout(timer)
    assert.strictEqual(res.status, 'ABORTED')
    assert.strictEqual(mock.state.status, 'ABORTED')
    assert.strictEqual(relay.device.state, 'ABORTED')
    assert.ok(mock.state.events.some((e) => e.event_type === 'ABORT'), 'Backend must receive ABORT event')
    assert.ok(!mock.state.events.some((e) => e.event_type === 'CLIENT_FETCHED'), 'alreadyFetched=true avoids duplicate CLIENT_FETCHED')
    passed.push('8. Async abort during sleep avoids INVALID_STATE race, reports ABORT, and skips duplicate CLIENT_FETCHED')
  }

  console.log(`\nALL ${passed.length} BLE PROTOCOL TESTS PASSED:`)
  passed.forEach((line) => console.log(`  [PASS] ${line}`))
}

runTests().catch((err) => {
  console.error('[FAIL]', err)
  process.exit(1)
})
