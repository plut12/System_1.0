// 模拟并发响应、令牌刷新与账号切换，验证请求客户端正确隔离凭据和过期数据。
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

let moduleId = 0
// 读取并转译请求客户端，为每个场景加载独立的模块状态。
async function client() {
  const source = await readFile(new URL('../src/api/client.ts', import.meta.url), 'utf8')
  const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
  return import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}#${moduleId++}`)
}
// 按指定状态码构造 JSON 响应。
const json = (body, status = 200) => new Response(JSON.stringify(body), { status })
// 创建可由测试主动释放的异步结果，控制并发响应顺序。
const deferred = () => {
  let resolve
  // 保存完成回调，使请求在测试指定的时机继续。
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}

// 验证旧令牌的迟到 401 复用已刷新的令牌。
test('late 401 from an old token reuses the already refreshed token', async t => {
  const api = await client(), slow = deferred()
  let refreshes = 0
  // 按请求路径模拟刷新与业务响应，统计刷新次数。
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    if (url.endsWith('/auth/refresh')) { refreshes++; return json({ access_token: 'new-token' }) }
    if (init.headers.get('Authorization') === 'Bearer new-token') return json({ ok: true })
    return url.endsWith('/slow') ? slow.promise : json({}, 401)
  })
  api.setToken('old-token')
  const pending = api.authorizedFetch('/slow')
  await api.authorizedFetch('/fast')
  slow.resolve(json({}, 401))
  await pending
  assert.equal(refreshes, 1)
})

// 验证刷新后的网络故障仍遵守统一 API 错误契约。
test('network failure after refresh retains the common API error contract', async t => {
  const api = await client()
  let requests = 0
  // 让刷新成功而重放请求失败，检查网络错误映射。
  t.mock.method(globalThis, 'fetch', async url => {
    if (url.endsWith('/auth/refresh')) return json({ access_token: 'new-token' })
    if (++requests === 1) return json({}, 401)
    throw new TypeError('Failed to fetch')
  })
  api.setToken('old-token')
  // 核对错误使用网络错误码及无 HTTP 响应的状态。
  await assert.rejects(api.authorizedFetch('/files'), error => error.code === 'NETWORK_ERROR' && error.status === 0)
})

// 验证退出前发起的刷新不能重新登录旧账号。
test('a refresh started before logout cannot restore the old login', async t => {
  const api = await client(), refresh = deferred()
  // 推迟刷新响应直到测试已执行退出。
  t.mock.method(globalThis, 'fetch', async () => refresh.promise)
  api.setToken('old-token')
  const pending = api.refreshAccess()
  api.setToken(null)
  refresh.resolve(json({ access_token: 'stale-token' }))
  assert.equal(await pending, false)
})

// 验证旧请求不能清除刚刚登录的新账号。
test('an old request cannot clear a newly authenticated account', async t => {
  const api = await client(), slow = deferred()
  let cleared = 0
  // 暂缓业务响应，待账号切换后才释放。
  t.mock.method(globalThis, 'fetch', async () => slow.promise)
  // 记录客户端实际触发身份清理的次数。
  api.setUnauthorizedHandler(() => { cleared++ })
  api.setToken('account-a')
  const pending = api.authorizedFetch('/files')
  api.setToken('account-b')
  slow.resolve(json({}, 401))
  await assert.rejects(pending)
  assert.equal(cleared, 0)
})

// 验证并发 401 请求共用一次令牌刷新。
test('parallel 401 responses share one refresh request', async t => {
  const api = await client(), refresh = deferred()
  let refreshes = 0
  // 统计刷新请求并通过同一道等待信号释放。
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    if (url.endsWith('/auth/refresh')) { refreshes++; return refresh.promise }
    return json({}, init.headers.get('Authorization') === 'Bearer new-token' ? 200 : 401)
  })
  api.setToken('old-token')
  const pending = Promise.all([api.authorizedFetch('/files'), api.authorizedFetch('/conversations')])
  // 让出一次事件循环，使并发请求都能进入刷新路径。
  await new Promise(resolve => setImmediate(resolve))
  refresh.resolve(json({ access_token: 'new-token' }))
  await pending
  assert.equal(refreshes, 1)
})

// 验证切换账号后舍弃旧账号成功响应。
test('successful old-account responses are discarded after account changes', async t => {
  const api = await client(), response = deferred()
  // 推迟成功响应以跨越账号切换边界。
  t.mock.method(globalThis, 'fetch', async () => response.promise)
  api.setToken('account-a')
  const pending = api.authorizedFetch('/files')
  api.setToken('account-b')
  response.resolve(json({ private: 'account-a' }))
  // 核对旧响应报告身份已变更。
  await assert.rejects(pending, error => error.code === 'SESSION_CHANGED')
})

// 验证取消带认证请求时仍向上传播取消异常。
test('aborting an authorized request preserves AbortError', async t => {
  const api = await client()
  // 模拟浏览器取消请求时抛出的异常。
  t.mock.method(globalThis, 'fetch', async () => { throw new DOMException('Cancelled', 'AbortError') })
  // 断言取消保留浏览器原有异常类型。
  await assert.rejects(api.authorizedFetch('/files'), error => error.name === 'AbortError')
})

// 验证刷新响应缺少合法令牌时不建立登录身份。
test('invalid refresh payload never becomes an authenticated token', async t => {
  const api = await client()
  // 返回类型不符合要求的访问令牌。
  t.mock.method(globalThis, 'fetch', async () => json({ access_token: 42 }))
  assert.equal(await api.refreshAccess(), false)
})

// 验证刷新失败会消费响应体，且拒绝错误体中的令牌。
test('a failed refresh consumes its body without accepting an error token', async t => {
  const api = await client(), response = json({ access_token: 'must-not-install' }, 401)
  // 返回可跟踪读取次数的刷新响应。
  t.mock.method(globalThis, 'fetch', async () => response)
  assert.equal(await api.refreshAccess(), false)
  assert.equal(response.bodyUsed, true)
})

// 验证解析响应体期间切换账号不会交付旧数据。
test('a delayed JSON body cannot deliver old account data after switching accounts', async t => {
  const api = await client(), body = deferred(), parsing = deferred()
  const response = json({})
  // 通知测试已开始解析，等待切换账号后才给出正文。
  response.json = async () => { parsing.resolve(); return body.promise }
  // 返回正文读取可被测试控制的响应。
  t.mock.method(globalThis, 'fetch', async () => response)
  api.setToken('account-a')
  const pending = api.api('/files')
  await parsing.promise
  api.setToken('account-b')
  body.resolve({ items: ['private-a'] })
  // 确认延迟解析触发身份变更错误。
  await assert.rejects(pending, error => error.code === 'SESSION_CHANGED')
})

// 验证并发 403 只刷新一次身份，且不重放写请求。
test('parallel 403 responses refresh identity once without replaying any mutation', async t => {
  const api = await client(), gate = deferred()
  let refreshes = 0, writes = 0
  api.setToken('valid-token')
  // 记录身份刷新次数，并保持刷新待定以制造并发。
  api.setForbiddenHandler(async () => { refreshes++; await gate.promise })
  // 统计写入尝试并模拟服务端拒绝访问。
  t.mock.method(globalThis, 'fetch', async () => { writes++; return json({ error: { code: 'FORBIDDEN', message: '权限已改变' } }, 403) })
  const pending = Promise.allSettled([api.authorizedFetch('/admin/users/x', { method: 'PATCH', body: '{}' }), api.authorizedFetch('/admin/roles/x', { method: 'DELETE' })])
  // 等待所有并发请求进入权限刷新路径。
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(refreshes, 1); gate.resolve()
  const results = await pending
  assert.equal(writes, 2)
  // 逐项核对原始写请求都以 403 结束。
  assert.ok(results.every(result => result.status === 'rejected' && result.reason.status === 403))
})

// 验证身份刷新失败时保留原始 403，身份接口自身不会递归刷新。
test('failed identity refresh preserves the original forbidden response and never recurses on me', async t => {
  const api = await client()
  let refreshes = 0
  // 模拟身份刷新离线失败并记录调用次数。
  api.setForbiddenHandler(async () => { refreshes++; throw new Error('offline') })
  // 返回带原始错误消息的拒绝响应。
  t.mock.method(globalThis, 'fetch', async () => json({ error: { code: 'FORBIDDEN', message: '原请求失败' } }, 403))
  // 核对调用方仍收到原始拒绝状态与消息。
  await assert.rejects(api.authorizedFetch('/files'), error => error.status === 403 && error.message === '原请求失败')
  // 核对读取当前身份也能正常返回拒绝错误。
  await assert.rejects(api.authorizedFetch('/auth/me'), error => error.status === 403)
  assert.equal(refreshes, 1)
})

// 验证浏览器锁前排队的旧刷新不会在退出后使用新账号的 Cookie。
test('a refresh queued behind a browser lock cannot consume a new account cookie after logout', async t => {
  const api = await client(), gate = deferred()
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  let requests = 0, locks = 0
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { locks: {
    // 模拟等待浏览器锁，放行后再调用受保护的刷新。
    request: async (name, perform) => { assert.equal(name, 'haigong-auth-refresh'); locks++; await gate.promise; return perform() },
  } } })
  // 测试结束后恢复原有浏览器对象属性。
  t.after(() => { if (descriptor) Object.defineProperty(globalThis, 'navigator', descriptor); else delete globalThis.navigator })
  // 记录真正发出的网络请求以检查排队任务是否已失效。
  t.mock.method(globalThis, 'fetch', async () => { requests++; return json({ access_token: 'stale' }) })
  api.setToken('old-token')
  const pending = api.refreshAccess()
  api.setToken(null); gate.resolve()
  assert.equal(await pending, false)
  assert.equal(locks, 1); assert.equal(requests, 0)
})
