import assert from 'node:assert/strict'
import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'

async function helper(name, stub) {
  let source = await readFile(new URL('../src/lib/' + name + '.ts', import.meta.url), 'utf8')
  if (stub) source = source.replace(/^import .*?$/m, stub)
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 },
  })
  return import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'))
}

const { connectorCards, connectorStatus, matchesConnector, feishuCliSkills } = await helper('connectorCatalog')
const { authorizationTarget, beginConnection, captureIntegrationCallback, finishIntegrationCallback, needsDesktopLogin, desktopConnections } =
  await helper('integrationCallback', 'const completeIntegration = () => ({id:"github"})')
const github = {
  id: 'github', name: 'GitHub', category: '研发协作', description: '查看开放的 PR', availability: 'pending',
  examples: [{ action: 'get_pr_summary', draft: '查看变更规模' }, { action: 'list_open_prs', draft: '查看更新' }],
}
const connected = {
  id: 'github', kind: 'github', name: 'GitHub', connection: { status: 'connected', account_label: '当前账号' },
  actions: [{ effect: 'read', key: 'list_open_prs', name: '查看列表' }],
}
const catalog = { templates: [github], devices: [], items: [] }

test('飞书 CLI 只展示、搜索组织获批的技能，个人授权需先阅读说明', () => {
  const allowed = { key: 'lark-calendar', title: '日历', description: '找到共同空闲时间' }
  const other = { key: 'lark-mail', title: '邮件', description: '列出未读邮件' }
  const service = { ...connected, connection: null, id: 'feishu', kind: 'feishu', name: '飞书', auth_mode: 'cli',
    actions: [{ key: allowed.key, name: allowed.title, effect: 'read' }],
    cli_skills: [allowed, other, allowed] }
  assert.deepEqual(feishuCliSkills(service), [allowed])
  assert.deepEqual(feishuCliSkills({ ...service, auth_mode: 'personal' }), [])
  assert.deepEqual(feishuCliSkills({ ...service, id: 'docs' }), [])
  const entry = connectorCards({ ...catalog, templates: [], items: [service] }, false)[0]
  assert.ok(matchesConnector(entry, '空闲时间'))
  assert.equal(matchesConnector(entry, '未读邮件'), false)
  assert.deepEqual(beginConnection(service), { item: service })
})

test('飞书高风险命令明确显示实际追加的参数，风险与效果不一致时阻止确认', async () => {
  const { feishuCliApproval } = await helper('feishuConnector')
  const pending = { name: 'lark_cli', arguments: { argv: ['calendar', '+transfer'] },
    authorization: { restricted: true, arguments_sha256: 'b'.repeat(64),
      scope: { account_label: '演示账号', skill: 'lark-calendar', effect: 'write', risk: 'high-risk-write' } } }
  const approval = feishuCliApproval(pending)
  assert.equal(approval.highRisk, true)
  assert.deepEqual(approval.command, ['lark-cli', 'calendar', '+transfer', '--as', 'user', '--yes'])
  pending.authorization.scope.effect = 'read'
  assert.equal(feishuCliApproval(pending), undefined)
  for (const [risk, argv, suffix] of [
    ['schema', ['schema', 'calendar.events.list'], []],
    ['schema', ['event', 'list'], ['--json']],
    ['help', ['calendar', '+agenda', '--help'], []],
  ]) {
    pending.arguments.argv = argv
    pending.authorization.scope.risk = risk
    const local = feishuCliApproval(pending)
    assert.equal(local.local, true)
    assert.deepEqual(local.command, ['lark-cli', ...argv, ...suffix])
  }
})

test('飞书消息在确认前展示真实收件人和原始正文，区分当前账号与指定会话', async () => {
  const { feishuCliApproval } = await helper('feishuConnector')
  const body = '本周研究\n[论文](https://example.test/1)'
  const pending = { name: 'lark_cli', arguments: { argv: ['im', '+messages-send', '--user-id', 'me', '--markdown', body] },
    authorization: { restricted: true, arguments_sha256: 'e'.repeat(64),
      scope: { account_label: '演示账号', skill: 'lark-shared', resolved_skill: 'lark-im', effect: 'write', risk: 'write' } } }
  const approved = feishuCliApproval(pending)
  assert.equal(approved.skill, 'lark-im')
  assert.deepEqual(approved.message, { recipient: '当前账号本人（演示账号）', body })
  pending.arguments.argv = ['im', '+messages-send', '--chat-id', 'oc_demo', '--text', body]
  assert.deepEqual(feishuCliApproval(pending).message, { recipient: '会话 oc_demo', body })
})

test('飞书仅展示开放的示例，写入提示限定为发给本人和新增一条记录', () => {
  const actions = [
    { key: 'send_self', effect: 'send' }, { key: 'read_calendar', effect: 'read' },
    { key: 'read_document', effect: 'read' }, { key: 'append_record', effect: 'create' },
    { key: 'send_other', effect: 'send' },
  ]
  const service = { ...connected, id: 'feishu', kind: 'feishu', name: '飞书', actions }
  const template = { ...github, id: 'feishu', name: '飞书', availability: 'available',
    examples: actions.map(({ key }) => ({ action: key, draft: key })) }
  const examples = item => connectorCards({ ...catalog, templates: [template], items: [item] }, false)[0].examples.map(e => e.index)
  assert.deepEqual(examples(service), [0, 1, 2, 3])
  assert.deepEqual(examples({ ...service, kind: 'openapi' }), [1, 2])
  assert.deepEqual(examples({ ...service, actions: [{ key: 'send_self', effect: 'create' }, actions[1]] }), [1])
})

test('飞书日期按北京时间切日，按选定操作提取对应的资源', async () => {
  const { shanghaiDate, feishuResource, validFeishuResource } = await helper('feishuConnector')
  assert.equal(shanghaiDate(new Date('2026-12-14T16:00:00Z')), '2026-12-15')
  const doc = 'https://example.feishu.cn/docx/Abcdefgh', sheet = 'https://example.feishu.cn/sheets/Abcdefgh?sheet=AB_-1'
  const wiki = 'https://example.feishu.cn/wiki/Abcdefgh'
  const draft = [doc, wiki, sheet].join(' ')
  for (const [key, value] of [['read_document', doc], ['read_wiki', wiki], ['read_sheet', sheet], ['read_tasks', 'mine']])
    assert.equal(feishuResource(key, draft).value, value)
  assert.equal(feishuResource('read_sheet', doc).value, '')
  assert.equal(feishuResource('read_document', doc.replace('.cn', '.cn.invalid')).value, '')
  const folder = 'https://example.feishu.cn/drive/folder/FolderABC123'
  assert.equal(feishuResource('read_drive', folder).value, folder)
  assert.equal(feishuResource('read_mail', '').value, 'inbox')
  assert.equal(validFeishuResource('search_contact', '人'.repeat(50)), true)
  assert.equal(validFeishuResource('search_contact', '人'.repeat(51)), false)
  assert.equal(validFeishuResource('search_contact', "Anne O'Neil"), true)
  assert.equal(validFeishuResource('search_contact', '人名@example.org'), false)
  assert.equal(validFeishuResource('search_contact', '1234567'), false)
  assert.equal(validFeishuResource('read_meeting', '会议号 12345'), false)
  assert.equal(validFeishuResource('read_meeting', '01234'), false)
  assert.equal(validFeishuResource('read_meeting', '1'.repeat(21)), false)
})

test('多维表格只接受指定表链接及一条扁平 JSON 记录', async () => {
  const { validTableLink, validRecord } = await helper('feishuConnector')
  const url = 'https://example.feishu.cn/base/Abcdefgh?table=tblABC'
  assert.ok(validTableLink(url))
  assert.ok(validTableLink(url + '&view=vew123'))
  for (const value of [url + '&table=tblOther', url + '#url', url + '&redirect=other', url.replace('.cn', '.cn.invalid'), url.replace('https', 'http')])
    assert.equal(validTableLink(value), false)
  assert.ok(validRecord('{"内容":"测试","数值":2.5,"完成":true}'))
  for (const row of ['[]', '{}', '文本', '{"  ":true}', '{"a":[]}', '{"x":1e999}', '{"x":null}',
      JSON.stringify(Object.fromEntries(Array.from({ length: 101 }, (_, key) => [key, key])))])
    assert.equal(validRecord(row), false)
})

test('公开模板保留示例，不产生连接项，不将历史私有服务放入发现页', () => {
  const data = { ...catalog, unavailable: [{ id: 'previous', connection: { status: 'expired' } }] }
  const [entry] = connectorCards(data, false)
  assert.equal(connectorCards(data, false).length, 1)
  assert.equal(entry.service, undefined)
  assert.equal(entry.examples.length, 2)
  assert.equal(connectorStatus(entry.service), '待管理员开通')
  const [hidden] = connectorCards(data, true)
  assert.equal(hidden.id, 'previous')
  assert.equal(connectorStatus(hidden.service), '已停用')
  assert.equal(connectorCards(catalog, true).length, 0)
})

test('示例仅限获批的只读动作，过滤后保留原始下标和搜索范围', () => {
  const data = { ...catalog, templates: [{ ...github, availability: 'available' }], items: [connected] }
  const [entry] = connectorCards(data, false)
  assert.equal(entry.service, connected)
  assert.deepEqual(entry.examples.map(example => example.index), [1])
  assert.equal(matchesConnector(entry, '变更规模'), false)
  assert.equal(matchesConnector(entry, ' GITHUB '), true)
  assert.equal(matchesConnector(entry, '研发协作'), true)
  assert.equal(matchesConnector(entry, '当前账号'), true)
  assert.equal(connectorStatus(connected), '已授权')
  assert.equal(connectorStatus({ ...connected, connection: { status: 'expired' } }), '需要重连')
  assert.equal(connectorCards(data, true).length, 1)
  assert.equal(connectorCards({ ...catalog, items: [connected] }, false)[0].service, undefined)
  assert.equal(connectorCards({ ...catalog, templates: [], items: [connected] }, false)[0].service, connected)
})

test('授权地址限定到当前提供商的 HTTPS 授权入口', () => {
  const git = 'https://github.com/login/oauth/authorize'
  const doc = 'https://accounts.feishu.cn/open-apis/authen/v1/authorize'
  assert.equal(authorizationTarget('github', git), git)
  assert.equal(authorizationTarget('feishu', doc), doc)
  for (const url of [doc, git + '/extra', git + '#fragment', git.replace('https:', 'http:'),
    git.replace('.com', '.com.example.invalid'), git.replace('.com', '.com:9443')]) {
    assert.throws(() => authorizationTarget('github', url))
  }
  assert.throws(() => authorizationTarget('feishu', git))
  assert.throws(() => authorizationTarget('openapi', git))
})

test('只有获准读取 PR 的首次 GitHub 连接会同步开窗，重连与其他服务保留确认步骤', () => {
  const item = { ...connected, connection: null }
  const popup = {}
  const opened = []
  globalThis.window = { open: (...args) => { opened.push(args); return popup } }
  try {
    for (const service of [connected, { ...connected, connection: { status: 'expired' } },
      { ...item, kind: 'feishu' }, { ...item, kind: 'mcp' }, { ...item, actions: [] }]) {
      assert.deepEqual(beginConnection(service), { item: service })
    }
    assert.equal(opened.length, 0)
    assert.equal(beginConnection(item).initialPopup, popup)
    assert.equal(opened.length, 1)
    assert.deepEqual(opened[0].slice(0, 2), ['about:blank', '_blank'])
    window.open = () => null
    assert.equal(beginConnection(item).initialPopup, null)
    window.open = () => { throw new Error('blocked') }
    assert.equal(beginConnection(item).initialPopup, null)
  } finally {
    delete globalThis.window
  }
})

test('本机 GitHub 回调仅在来源不一致时提示固定的 HTTPS 工作台，不信任其他跳转地址', () => {
  const local = 'https://haigong.localhost:18443'
  const old = 'http://127.0.0.1:15173'
  const auth = origin => 'https://github.com/login/oauth/authorize?' + new URLSearchParams({
    redirect_uri: origin + '/integrations/callback',
  })
  assert.equal(desktopConnections, local + '/agents?tab=tools')
  assert.equal(needsDesktopLogin('github', auth(local), old), true)
  assert.equal(needsDesktopLogin('github', auth(local), local), false)
  assert.equal(needsDesktopLogin('github', auth('https://untrusted.invalid'), old), false)
  assert.equal(needsDesktopLogin('feishu', auth(local), old), false)
})

test('只消费一次回调，清理地址栏，拒绝重复字段和未登录回调', async () => {
  const history = []
  globalThis.window = { location: { pathname: '/integrations/callback' },
    history: { replaceState: (_state, _title, path) => history.push(path) } }
  const valid = new URLSearchParams({ state: crypto.randomUUID(), code: crypto.randomUUID() })
  try {
    const submit = async (params, signedIn = true) => {
      window.location.search = params.toString()
      captureIntegrationCallback()
      assert.equal(history.at(-1), '/integrations/callback')
      return finishIntegrationCallback(signedIn)
    }
    assert.deepEqual(await submit(valid), { id: 'github' })
    assert.equal(await finishIntegrationCallback(true), null)
    assert.equal(await submit(valid, false), null)
    assert.equal(await submit('error=access_denied'), null)
    valid.append('state', crypto.randomUUID())
    assert.equal(await submit(valid), null)
  } finally {
    delete globalThis.window
  }
})
