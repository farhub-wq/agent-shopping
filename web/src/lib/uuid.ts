/**
 * 生成 UUID v4。
 * crypto.randomUUID 是 Secure Context 限定 API：仅在 HTTPS 或 localhost 下存在，
 * 用明文 HTTP 访问公网 IP 时它是 undefined，直接调用会抛异常并让整棵 React 树卸载（白屏）。
 * 这里做能力降级：优先 randomUUID，其次 getRandomValues 手写 v4，最后退回 Math.random。
 */
export function safeUuid(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === "function") {
    return c.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (c && typeof c.getRandomValues === "function") {
    c.getRandomValues(bytes);
  } else {
    for (let i = 0; i < bytes.length; i += 1) {
      bytes[i] = Math.floor(Math.random() * 256);
    }
  }
  // 按 RFC 4122 设置版本位与变体位
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
