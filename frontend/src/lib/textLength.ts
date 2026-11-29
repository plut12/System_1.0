/** 与消息接口一致，按 Unicode 码点计数，代理对组成的字符计为一字。 */
export function textLength(text: string): number {
  let count = 0
  for (const _ of text) count++
  return count
}
