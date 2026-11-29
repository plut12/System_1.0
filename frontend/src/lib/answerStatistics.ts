// 按 Unicode 码点统计回答字符，并整理服务端返回的模型用量供回答页脚显示。
/** 按 Unicode 码点计算已保存回答的字符数，与 Python 的 len(str) 一致。 */
export function answerStatistics(content: string, outputTokens?: number) {
  let characters = 0
  for (const _character of content) characters++
  const tokens = typeof outputTokens === 'number' && Number.isSafeInteger(outputTokens) && outputTokens >= 0
    ? outputTokens : undefined
  return {
    characters,
    tokens,
    charactersLabel: `${characters.toLocaleString('zh-CN')} 字符`,
    tokensLabel: tokens === undefined ? 'Token 未提供' : `${tokens.toLocaleString('zh-CN')} Token`,
  }
}
