// 按成员和组织比较身份信息的授权版本，避免较旧的响应覆盖当前用户权限。
interface Identity { id: string; membership_id: string; org: { id: string }; authz_version?: number }
/** 同一身份的迟到低版本响应不能覆盖新授权；账号切换由请求层的登录代次隔离。 */
export function mergeIdentity<T extends Identity>(current: T | null, incoming: T): T {
  const same = current?.id === incoming.id && current?.membership_id === incoming.membership_id && current?.org.id === incoming.org.id
  return same && (current?.authz_version || 0) > (incoming.authz_version || 0) ? current! : incoming
}
