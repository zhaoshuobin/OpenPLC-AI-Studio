# OpenPLC-AI-Studio 微信小程序 BLE 固件中继端

> ⚠️ **实现范围声明**：本目录采用 **模拟 BLE 桩模式（`SimulatedBleDevice`），未做物理真机 BLE 验证**。所有传输均经过真实内存接收缓冲区 `Uint8Array` 拼接、逐帧 IEEE 802.3 CRC-32 校验、设备侧独立 SHA-256 重算与严格状态机门禁，绝不使用普通蓝牙连接状态或 HTTP 拉包成功冒充设备提交成功。

## 目录结构

```text
miniprogram/
├── config/protocol.js          # 集中管理 REST API 路径、BLE GATT UUID、MTU/特征缓冲约束与事件常量
├── utils/api.js                # wx.request 封装（Bearer Token + X-Project-ID + ArrayBuffer 拉包）
├── utils/crc32.js              # 零依赖纯 JS IEEE 802.3 CRC-32（与 Python zlib.crc32 完全一致）
├── utils/sha256.js             # 零依赖纯 JS SHA-256（兼容微信小程序 ArrayBuffer/Uint8Array）
├── utils/ble_mock_relay.js     # SimulatedBleDevice 接收缓冲状态机 + MockBleRelay 中继编排器
├── pages/index/                # 单页控制台（鉴权、模拟 BLE 连接、能力上报、分块中继、日志与控制）
└── tests/test_ble_protocol.cjs # Node.js 零依赖协议自动化单测（CI 自动执行）
```

## 传输协议与安全不变量

1. **分块约束**：单帧严格满足 `chunkMax = min(MTU - 3, CHARACTERISTIC_BYTES)`（默认 `min(247 - 3, 200) = 200B`）。
2. **逐帧校验**：每一帧 `DATA` 必须携带 `seq`、`offset`、`chunk_size` 与 8 位小写十六进制 `crc32`；设备侧与服务端双重校验 `CRC-32`，篡改即拒（`CRC_MISMATCH`）。
3. **断点续传**：模拟链路中断触发 `FAILED` 后，设备保留已写入的 `rxBuffer` 与 `receivedOffset`；重连后按设备确认偏移发送 `RESUME` 续传。
4. **整包校验与严格提交**：`END` 阶段由模拟设备独立对 `rxBuffer` 重算 `SHA-256`，一致后进入 `VERIFYING`；仅当设备执行 `COMMIT` ACK 后，服务端任务才会落盘为 `COMMITTED`。

## 使用方法

1. 启动 OpenPLC-AI-Studio 后端服务（默认 `http://127.0.0.1:8000`）。
2. 使用微信开发者工具导入 `miniprogram/` 目录（测试号 `touristappid`，已配置 `urlCheck: false`）。
3. 在小程序中登录（默认演示账号 `admin / admin123` 或 `engineer_a / user123`），连接模拟 BLE 设备并拉取 Web 端已批准生成的发布包进行下发演示。

## 运行协议单测

```bash
node miniprogram/tests/test_ble_protocol.cjs
```
