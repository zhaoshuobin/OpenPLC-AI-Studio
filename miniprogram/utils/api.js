/**
 * 微信小程序 HTTP/JSON 与 ArrayBuffer 拉包客户端
 * 使用 Bearer Token + X-Project-ID 头与 OpenPLC-AI-Studio 后端严格对齐
 */
const PROTOCOL = require('../config/protocol')

function safeGetApp() {
  try {
    return typeof getApp === 'function' ? getApp() : null
  } catch (_) {
    return null
  }
}

function getBaseUrl() {
  const app = safeGetApp()
  return (app && app.globalData && app.globalData.baseUrl) || PROTOCOL.DEFAULT_BASE_URL
}

function getToken() {
  const app = safeGetApp()
  return (app && app.globalData && app.globalData.token) || ''
}

function getProjectId() {
  const app = safeGetApp()
  return (app && app.globalData && app.globalData.projectId) || PROTOCOL.DEFAULT_PROJECT_ID
}

function requestJson(path, method = 'GET', data = undefined) {
  return new Promise((resolve, reject) => {
    const header = {
      'Content-Type': 'application/json',
      'X-Project-ID': String(getProjectId()),
    }
    const token = getToken()
    if (token) header.Authorization = `Bearer ${token}`

    wx.request({
      url: getBaseUrl() + path,
      method,
      data,
      header,
      timeout: 15000,
      success(res) {
        if (res.statusCode >= 200 && res.statusCode < 300) {
          resolve(res.data)
        } else {
          const code = res.data && res.data.error && res.data.error.code
          const msg =
            (res.data && res.data.error && res.data.error.message) ||
            `HTTP ${res.statusCode}`
          reject(new Error(`HTTP ${res.statusCode}${code ? ` [${code}]` : ''}: ${msg}`))
        }
      },
      fail(err) {
        reject(new Error(err.errMsg || '网络请求失败，请确认 OpenPLC-AI-Studio 后端服务已启动'))
      },
    })
  })
}

function requestArrayBuffer(path) {
  return new Promise((resolve, reject) => {
    const header = {
      'X-Project-ID': String(getProjectId()),
    }
    const token = getToken()
    if (token) header.Authorization = `Bearer ${token}`

    wx.request({
      url: getBaseUrl() + path,
      method: 'GET',
      responseType: 'arraybuffer',
      header,
      timeout: 20000,
      success(res) {
        if (res.statusCode >= 200 && res.statusCode < 300 && res.data instanceof ArrayBuffer) {
          resolve(res.data)
        } else {
          reject(new Error(`拉取发布包失败: HTTP ${res.statusCode}`))
        }
      },
      fail(err) {
        reject(new Error(err.errMsg || '拉取发布包网络失败'))
      },
    })
  })
}

module.exports = {
  requestJson,
  requestArrayBuffer,
}
