const PROTOCOL = require('../../config/protocol')
const { requestJson, requestArrayBuffer } = require('../../utils/api')
const { MockBleRelay } = require('../../utils/ble_mock_relay')

Page({
  data: {
    modeBadge: PROTOCOL.MODE_BADGE,
    baseUrl: PROTOCOL.DEFAULT_BASE_URL,
    usernameInput: '',
    passwordInput: '',
    projects: [],
    projectNames: [],
    projectIndex: 0,
    projectId: PROTOCOL.DEFAULT_PROJECT_ID,
    devices: [],
    deviceNames: [],
    deviceIndex: 0,
    selectedDeviceId: null,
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

  onUsernameInput(e) {
    this.setData({ usernameInput: (e.detail.value || '').trim() })
  },

  onPasswordInput(e) {
    this.setData({ passwordInput: e.detail.value || '' })
  },

  async doLogin(username, password) {
    if (!username || !password) {
      wx.showToast({ title: '请输入用户名和密码', icon: 'none' })
      return
    }
    try {
      const app = getApp()
      if (app && app.globalData) {
        app.globalData.baseUrl = this.data.baseUrl
        app.globalData.projectId = this.data.projectId
      }
      const res = await requestJson(PROTOCOL.API.LOGIN, 'POST', { username, password })
      app.globalData.token = res.access_token
      app.globalData.user = res.user
      this.setData({
        loggedIn: true,
        user: res.user,
        usernameInput: username,
        passwordInput: '',
      })
      this.appendLog(`[API] 登录成功：${res.user.username} (角色 ${res.user.role})`)
      await this.loadProjectsAndDevices()
    } catch (err) {
      wx.showToast({ title: '登录失败', icon: 'none' })
      this.appendLog(`[ERR] 登录失败: ${err.message}`)
    }
  },

  loginManual() {
    this.doLogin(this.data.usernameInput, this.data.passwordInput)
  },

  loginAdmin() {
    this.doLogin('admin', 'admin123')
  },

  loginEngineerA() {
    this.doLogin('engineer_a', 'user123')
  },

  async doLogout() {
    try {
      await requestJson(PROTOCOL.API.LOGOUT, 'POST')
    } catch (_) {
      // ignore network error during logout cleanup
    }
    const app = getApp()
    if (app && app.globalData) {
      app.globalData.token = ''
      app.globalData.user = null
      app.globalData.projectId = PROTOCOL.DEFAULT_PROJECT_ID
    }
    this.setData({
      loggedIn: false,
      user: null,
      projects: [],
      projectNames: [],
      projectIndex: 0,
      projectId: PROTOCOL.DEFAULT_PROJECT_ID,
      devices: [],
      deviceNames: [],
      deviceIndex: 0,
      selectedDeviceId: null,
      latestRelease: null,
      capReportedVer: '',
    })
    this.appendLog('[API] 已退出登录并吊销当前会话 Token')
    wx.showToast({ title: '已退出登录', icon: 'none' })
  },

  async loadProjectsAndDevices() {
    try {
      const pRes = await requestJson(PROTOCOL.API.PROJECTS, 'GET')
      const projects = pRes.items || []
      if (projects.length === 0) {
        this.setData({ projects: [], projectNames: [], devices: [], deviceNames: [], selectedDeviceId: null, latestRelease: null })
        this.appendLog('[INFO] 当前账号尚未加入任何项目')
        return
      }
      const nextProj = projects[0]
      const app = getApp()
      if (app && app.globalData) app.globalData.projectId = nextProj.id
      this.setData({
        projects,
        projectNames: projects.map((p) => `#${p.id} ${p.name}`),
        projectIndex: 0,
        projectId: nextProj.id,
      })
      await this.loadProjectDevices(nextProj.id)
      await this.loadLatestRelease()
    } catch (err) {
      this.appendLog(`[ERR] 加载项目列表失败: ${err.message}`)
    }
  },

  async loadProjectDevices(projectId) {
    try {
      const dRes = await requestJson(`${PROTOCOL.API.DEVICES}?project_id=${projectId}`, 'GET')
      const devices = dRes.items || []
      const firstDev = devices.length > 0 ? devices[0] : null
      this.setData({
        devices,
        deviceNames: devices.map((d) => `#${d.id} ${d.device_uid} (${d.capability_version})`),
        deviceIndex: 0,
        selectedDeviceId: firstDev ? firstDev.id : null,
      })
      if (!firstDev) {
        this.appendLog(`[INFO] 项目 #${projectId} 暂无注册设备`)
      }
    } catch (err) {
      this.appendLog(`[ERR] 加载项目设备失败: ${err.message}`)
    }
  },

  async onProjectChange(e) {
    const idx = Number(e.detail.value || 0)
    const proj = this.data.projects[idx]
    if (!proj) return
    const app = getApp()
    if (app && app.globalData) app.globalData.projectId = proj.id
    this.setData({ projectIndex: idx, projectId: proj.id, latestRelease: null, capReportedVer: '' })
    this.appendLog(`[API] 已切换项目空间：#${proj.id} ${proj.name}`)
    await this.loadProjectDevices(proj.id)
    await this.loadLatestRelease()
  },

  onDeviceChange(e) {
    const idx = Number(e.detail.value || 0)
    const dev = this.data.devices[idx]
    if (!dev) return
    this.setData({ deviceIndex: idx, selectedDeviceId: dev.id })
    this.appendLog(`[API] 已选择目标设备：#${dev.id} ${dev.device_uid}`)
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
    const devId = this.data.selectedDeviceId
    if (!devId) {
      wx.showToast({ title: '当前项目暂无设备', icon: 'none' })
      return
    }
    try {
      const res = await requestJson(
        PROTOCOL.API.DEVICE_CAPABILITIES(devId),
        'POST',
        PROTOCOL.MOCK_DEVICE.capabilities_payload
      )
      this.setData({ capReportedVer: res.capability_version })
      this.appendLog(
        `[API] 设备 #${devId} 能力快照已上报缓存: ${res.capability_version} (fw=${res.firmware_version})`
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
        this.appendLog('[INFO] 当前项目暂无已批准发布包，请先在 Web 工作台完成审核批准并生成发布包')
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
    const devId = this.data.selectedDeviceId
    if (!rel || !devId) {
      wx.showToast({ title: '缺少目标设备或发布包', icon: 'none' })
      return
    }
    this.setData({ transferring: true, transferStatus: 'PACKAGE_READY', transferPercent: 0 })
    try {
      // 1. 创建服务器下载任务
      const task = await requestJson(PROTOCOL.API.DOWNLOAD_TASKS, 'POST', {
        project_id: this.data.projectId,
        release_id: rel.id,
        device_id: devId,
      })
      this.appendLog(`[API] 创建下载任务 #${task.id} (设备 #${devId} · 初始状态: ${task.status})`)

      // 2. 拉取 ZIP 字节流（附带 task_id，服务端已记录幂等 HTTP_FETCH:{taskId}）
      const buf = await requestArrayBuffer(PROTOCOL.API.RELEASE_PACKAGE(rel.id, task.id))

      // 3. 启动模拟 BLE 设备中继（alreadyFetched: true 避免重复上报 CLIENT_FETCHED）
      const result = await this.relay.relayPackageToDevice({
        taskId: task.id,
        arrayBuffer: buf,
        expectedSha256: rel.manifest.package_sha256,
        simulateInterrupt,
        alreadyFetched: true,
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
    const devId = this.data.selectedDeviceId
    if (!devId) {
      wx.showToast({ title: '当前项目暂无设备', icon: 'none' })
      return
    }
    try {
      const res = await requestJson(
        `${PROTOCOL.API.RUN_LOGS}?project_id=${this.data.projectId}&device_id=${devId}&limit=6`,
        'GET'
      )
      const items = res.items || []
      this.appendLog(`[API] 拉取设备 #${devId} 运行日志 (${items.length} 条):`)
      items.forEach((it) => this.appendLog(`  [${it.level}] ${it.message}`))
    } catch (err) {
      this.appendLog(`[ERR] 拉取日志失败: ${err.message}`)
    }
  },

  async sendRuntimeAction(e) {
    const devId = this.data.selectedDeviceId
    if (!devId) {
      wx.showToast({ title: '当前项目暂无设备', icon: 'none' })
      return
    }
    const action = e.currentTarget.dataset.act
    try {
      const res = await requestJson(PROTOCOL.API.RUNTIME_ACTIONS, 'POST', {
        project_id: this.data.projectId,
        device_id: devId,
        action,
        payload: action === 'repl' ? 'print("Hello from OpenPLC MiniProgram")' : '',
      })
      this.appendLog(`[RUNTIME:${action.toUpperCase()}] ${res.result}`)
    } catch (err) {
      this.appendLog(`[ERR] 控制指令失败: ${err.message}`)
    }
  },
})
