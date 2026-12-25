/**
 * OpenPLC-AI-Studio 协议与 API 路径常量定义
 * 集中管理服务器接口路径、BLE GATT UUID、MTU/特征缓冲约束与传输状态事件，禁止散落硬编码
 */
const PROTOCOL = {
  // 默认本地服务地址（微信开发者工具已配置 urlCheck: false）
  DEFAULT_BASE_URL: 'http://127.0.0.1:8000',
  DEFAULT_PROJECT_ID: 1,

  // 与 Web 工作台完全共用的服务器 HTTP/JSON REST API
  API: {
    LOGIN: '/api/auth/login',
    LOGOUT: '/api/auth/logout',
    ME: '/api/me',
    PROJECTS: '/api/projects',
    DEVICES: '/api/devices',
    DEVICE_CAPABILITIES: (id) => `/api/devices/${id}/capabilities`,
    FLOWS: '/api/flows',
    RELEASES: '/api/releases',
    RELEASE_PACKAGE: (id, taskId) =>
      taskId ? `/api/releases/${id}/package?task_id=${taskId}` : `/api/releases/${id}/package`,
    DOWNLOAD_TASKS: '/api/download-tasks',
    DOWNLOAD_TASK_DETAIL: (id) => `/api/download-tasks/${id}`,
    DOWNLOAD_TASK_EVENTS: (id) => `/api/download-tasks/${id}/events`,
    RUN_LOGS: '/api/run-logs',
    RUNTIME_ACTIONS: '/api/runtime-actions',
  },

  // BLE GATT 文件中继服务 UUID 与分包约束
  BLE: {
    SERVICE_UUID: '6E400001-B5A3-F393-E0A9-E50E24DCCA9E',
    CHAR_CTRL_UUID: '6E400002-B5A3-F393-E0A9-E50E24DCCA9E',
    CHAR_DATA_UUID: '6E400003-B5A3-F393-E0A9-E50E24DCCA9E',
    CHAR_NOTIFY_UUID: '6E400004-B5A3-F393-E0A9-E50E24DCCA9E',
    DEFAULT_MTU: 247,
    ATT_HEADER_BYTES: 3, // 单帧上限不得超过 MTU - 3
    CHARACTERISTIC_BYTES: 200, // 模拟设备特征写缓冲上限，chunkMax = min(MTU - 3, CHARACTERISTIC_BYTES)
    PACING_DELAY_MS: 60, // 每块写入间隔，模拟设备特征缓冲背压
  },

  // 与服务端严格状态机一致的事件常量
  EVENTS: {
    CLIENT_FETCHED: 'CLIENT_FETCHED',
    BEGIN: 'BEGIN',
    DATA: 'DATA',
    ACK: 'ACK',
    RESUME: 'RESUME',
    END: 'END',
    COMMIT: 'COMMIT',
    FAILED: 'FAILED',
    ABORT: 'ABORT',
    STATUS: 'STATUS',
  },

  // 明确标注当前为模拟 BLE 桩实现（未做真机验证）
  MODE_BADGE: '模拟 BLE 桩模式（未做真机验证）',

  // 模拟扫描到的工业 PLC 设备及其硬件能力快照（与后端默认种子设备对齐）
  MOCK_DEVICE: {
    id: 1,
    device_uid: 'ESP32-S3-PLC-001',
    name: '1号温控产线 PLC 节点',
    chip: 'ESP32-S3',
    board: 'AI-PLC-S3-V2',
    firmware_version: 'v2.1.0',
    protocol_version: 'ble-ota-1.0',
    capability_version: 'cap-2.1.0',
    api_version: '1.0',
    rssi: -54,
    capabilities_payload: {
      chip: 'ESP32-S3',
      board: 'AI-PLC-S3-V2',
      firmware_version: 'v2.1.0',
      protocol_version: 'ble-ota-1.0',
      capability_version: 'cap-2.1.0',
      api_version: '1.0',
      channel_groups: [
        { group: 'DI', ports: ['GPIO4', 'GPIO5', 'GPIO6', 'GPIO7'], modes: ['INPUT', 'PULL_UP'] },
        { group: 'DO_RELAY', ports: ['GPIO12', 'GPIO13', 'GPIO14', 'GPIO15'], modes: ['OUTPUT', 'RELAY'] },
        { group: 'AI_ADC', ports: ['GPIO1', 'GPIO2'], modes: ['ADC_12BIT'] },
        { group: 'PWM', ports: ['GPIO16', 'GPIO17'], modes: ['PWM_1KHZ', 'PWM_5KHZ'] },
      ],
      pwm_channels: ['GPIO16', 'GPIO17'],
      relay_channels: ['GPIO12', 'GPIO13', 'GPIO14', 'GPIO15'],
      storage_kb: 4096,
      ble: {
        mtu_max: 247,
        chunk_max: 200,
        service_uuid: '6E400001-B5A3-F393-E0A9-E50E24DCCA9E',
      },
      micropython_runtime: {
        version: '1.23.0',
        modules: ['machine', 'time', 'json', 'plc_sdk'],
      },
      resource_limits: {
        max_script_bytes: 65536,
        max_ram_kb: 256,
        max_timers: 4,
      },
    },
  },
}

module.exports = PROTOCOL
