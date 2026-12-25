/**
 * 零依赖纯 JavaScript IEEE 802.3 CRC-32 实现
 * 与服务端 Python `f"{zlib.crc32(chunk) & 0xFFFFFFFF:08x}"` 字节级完全一致
 */
const CRC32_TABLE = new Uint32Array(256)
for (let i = 0; i < 256; i++) {
  let c = i
  for (let k = 0; k < 8; k++) {
    c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1)
  }
  CRC32_TABLE[i] = c >>> 0
}

function toUint8Array(input) {
  if (input instanceof Uint8Array) return input
  if (input instanceof ArrayBuffer) return new Uint8Array(input)
  if (typeof input === 'string') {
    const arr = []
    for (let i = 0; i < input.length; i++) {
      let c = input.charCodeAt(i)
      if (c < 0x80) arr.push(c)
      else if (c < 0x800) arr.push(0xc0 | (c >> 6), 0x80 | (c & 0x3f))
      else if (c < 0xd800 || c >= 0xe000) {
        arr.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 0x3f), 0x80 | (c & 0x3f))
      } else {
        i++
        c = 0x10000 + (((c & 0x3ff) << 10) | (input.charCodeAt(i) & 0x3ff))
        arr.push(
          0xf0 | (c >> 18),
          0x80 | ((c >> 12) & 0x3f),
          0x80 | ((c >> 6) & 0x3f),
          0x80 | (c & 0x3f)
        )
      }
    }
    return new Uint8Array(arr)
  }
  throw new Error('Unsupported input type for crc32Bytes')
}

function crc32Bytes(input) {
  const bytes = toUint8Array(input)
  let crc = 0xffffffff
  for (let i = 0; i < bytes.length; i++) {
    crc = CRC32_TABLE[(crc ^ bytes[i]) & 0xff] ^ (crc >>> 8)
  }
  return ((crc ^ 0xffffffff) >>> 0).toString(16).padStart(8, '0')
}

module.exports = { crc32Bytes }
