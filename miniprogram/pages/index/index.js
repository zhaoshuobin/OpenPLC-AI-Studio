const PROTOCOL = require('../../config/protocol')
const { requestJson, requestArrayBuffer } = require('../../utils/api')
const { MockBleRelay } = require('../../utils/ble_mock_relay')

Page({
  data: {
    modeBadge: PROTOCOL.MODE_BADGE,
    baseUrl: PROTOCOL.DEFAULT_BASE_URL,
    projectId: PROTOCOL.DEFAULT_PROJECT_ID,
    loggedIn: false,
    user: null,
    bleConnected: false,
    deviceInfo: PROTOCOL.MOCK_DEVICE,
    mtu: PROTOCOL.BLE.DEFAULT_MTU,
    characteristicBytes: PROTOCOL.BLE.CHARACTERISTIC_BYTES,
    chunkMax: Math.min(
      PROTOCOL.BLE.DEFAULT_MTU - PROTOCOL.BLE.ATT_HEADER_BYTES,
      PROTOCOL.BLE.CHARACTERISTIC_BYTES
    ),
    capReportedVer: '',
    latestRelease: null,
    transferring: false,
    transferStatus: 'IDLE',
    transferPercent: 0,
    transferOffset: 0,
    transferTotal: 0,
    logs: [],
  },

  onLoad() {
    this.relay = new MockBleRelay(
      (line) => this.appendLog(line),
      (prog) => {
        this.setData({
          transferPercent: prog.percent,
          transferStatus: prog.status,
          transferOffset: prog.offset,
          transferTotal: prog.totalBytes,
        })
      }
    )
  },

  appendLog(line) {
    const next = [...this.data.logs, line].slice(-100)
    this.setData({ logs: next })
  },

  onBaseUrlInput(e) {
    const val = (e.detail.value || '').trim().replace(/\/+$/, '')
    this.setData({ baseUrl: val })
    const app = getApp()
    if (app && app.globalData) app.globalData.baseUrl = val
  },

  async doLogin(username, password) {
    try {
      const app = getApp()
      if (app && app.globalData) {
        app.globalData.baseUrl = this.data.baseUrl
        app.globalData.projectId = this.data.projectId
      }
      const res = await requestJson(PROTOCOL.API.LOGIN, 'POST', { username, password })
      app.globalData.token = res.access_token
      app.globalData.user = res.user
      this.setData({ loggedIn: true, user: res.user })
      this.appendLog(`[API] 登录成功：${res.user.username} (角色 ${res.user.role})`)
      await this.loadLatestRelease()
    } catch (err) {
      wx.showToast({ title: '登录失败', icon: 'none' })
      this.appendLog(`[ERR] 登录失败: ${err.message}`)
    }
  },

  loginAdmin() {
    this.doLogin('admin', 'admin123')
  },

  loginEngineerA() {
    this.doLogin('engineer_a', 'user123')
  },

  async scanAndConnect() {
    try {
      const res = await this.relay.connectMockDevice()
      this.setData({
        bleConnected: true,
        deviceInfo: res.device,
        mtu: res.mtu,
        characteristicBytes: res.characteristicBytes,
        chunkMax: res.chunkMax,
      })
      wx.showToast({ title: '模拟 BLE 已连接', icon: 'success' })
    } catch (err) {
      this.appendLog(`[ERR] BLE 连接失败: ${err.message}`)
    }
  },

  async reportCapabilities() {
    try {
      const devId = PROTOCOL.MOCK_DEVICE.id
      const res = await requestJson(
        PROTOCOL.API.DEVICE_CAPABILITIES(devId),
        'POST',
        PROTOCOL.MOCK_DEVICE.capabilities_payload
      )
      this.setData({ capReportedVer: res.capability_version })
      this.appendLog(
        `[API] 能力快照已上报服务器缓存: ${res.capability_version} (fw=${res.firmware_version})`
      )
      wx.showToast({ title: '能力上报成功', icon: 'success' })
    } catch (err) {
      this.appendLog(`[ERR] 能力上报失败: ${err.message}`)
      wx.showToast({ title: '无权或上报失败', icon: 'none' })
    }
  },

  async loadLatestRelease() {
    try {
      const res = await requestJson(
        `${PROTOCOL.API.RELEASES}?project_id=${this.data.projectId}`,
        'GET'
      )
      const items = res.items || []
      if (items.length === 0) {
        this.setData({ latestRelease: null })
        this.appendLog('[INFO] 云端暂无已批准发布包，请先在 Web 工作台完成审核批准并生成发布包')
        return
      }
      this.setData({ latestRelease: items[0] })
      this.appendLog(
        `[API] 已获取最新云端发布包: ${items[0].release_id} (${items[0].manifest.package_size}B)`
      )
    } catch (err) {
      this.appendLog(`[ERR] 获取发布包列表失败: ${err.message}`)
    }
  },

  async runRelay(simulateInterrupt) {
    const rel = this.data.latestRelease
    if (!rel) return
    this.setData({ transferring: true, transferStatus: 'PACKAGE_READY', transferPercent: 0 })
    try {
      // 1. 创建服务器下载任务
      const task = await requestJson(PROTOCOL.API.DOWNLOAD_TASKS, 'POST', {
        project_id: this.data.projectId,
        release_id: rel.id,
        device_id: PROTOCOL.MOCK_DEVICE.id,
      })
      this.appendLog(`[API] 创建下载任务 #${task.id} (初始状态: ${task.status})`)

      // 2. 拉取 ZIP 字节流（附带 task_id，服务端仅记录 CLIENT_FETCHED，不标记 COMMITTED）
      const buf = await requestArrayBuffer(PROTOCOL.API.RELEASE_PACKAGE(rel.id, task.id))

      // 3. 启动模拟 BLE 设备中继（min(MTU-3,200B) 分块 + 逐帧 CRC32 + 设备 rxBuffer + 断线 RESUME + 设备侧 SHA-256 + COMMIT）
      const result = await this.relay.relayPackageToDevice({
        taskId: task.id,
        arrayBuffer: buf,
        expectedSha256: rel.manifest.package_sha256,
        simulateInterrupt,
      })

      if (result.status === 'COMMITTED') {
        wx.showToast({ title: 'COMMIT 提交成功!', icon: 'success' })
      }
    } catch (err) {
      this.setData({ transferStatus: 'FAILED' })
      this.appendLog(`[ERR] BLE 中继异常: ${err.message}`)
      wx.showToast({ title: '下发异常', icon: 'none' })
    } finally {
      this.setData({ transferring: false })
    }
  },

  startNormalRelay() {
    this.runRelay(false)
  },

  startResumeRelay() {
    this.runRelay(true)
  },

  abortRelay() {
    this.relay.abort()
  },

  queryStatus() {
    const st = this.relay.getStatus()
    this.appendLog(`[STATUS] ${JSON.stringify(st)}`)
  },

  async refreshRunLogs() {
    try {
      const res = await requestJson(
        `${PROTOCOL.API.RUN_LOGS}?project_id=${this.data.projectId}&device_id=${PROTOCOL.MOCK_DEVICE.id}&limit=6`,
        'GET'
      )
      const items = res.items || []
      this.appendLog(`[API] 拉取云端运行日志 (${items.length} 条):`)
      items.forEach((it) => this.appendLog(`  [${it.level}] ${it.message}`))
    } catch (err) {
      this.appendLog(`[ERR] 拉取日志失败: ${err.message}`)
    }
  },

  async sendRuntimeAction(e) {
    const action = e.currentTarget.dataset.act
    try {
      const res = await requestJson(PROTOCOL.API.RUNTIME_ACTIONS, 'POST', {
        project_id: this.data.projectId,
        device_id: PROTOCOL.MOCK_DEVICE.id,
        action,
        payload: action === 'repl' ? 'print("Hello from OpenPLC MiniProgram")' : '',
      })
      this.appendLog(`[RUNTIME:${action.toUpperCase()}] ${res.result}`)
    } catch (err) {
      this.appendLog(`[ERR] 控制指令失败: ${err.message}`)
    }
  },
})
