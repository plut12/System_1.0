import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

async function moduleUrl(path, transform = source => source) {
  const source = await readFile(new URL('../src/' + path + '.ts', import.meta.url), 'utf8')
  const { outputText } = ts.transpileModule(transform(source), {
    compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
  })
  return 'data:text/javascript;base64,' + Buffer.from(outputText).toString('base64')
}

const editor = await moduleUrl('lib/catalogLayoutEditor')
const { newBlock } = await import(editor)
const { researchAction, researchAdditions } = await import(await moduleUrl('lib/researchExperts',
  source => source.replace("'./catalogLayoutEditor'", JSON.stringify(editor))))
const lengthModule = await moduleUrl('lib/textLength')
const { taskGuide, taskOutputs, taskPrompt, appendTask } = await import(await moduleUrl('lib/researchTask',
  source => source.replace("'./textLength'", JSON.stringify(lengthModule))))
const { previewResearchExperts, submitResearchExperts } = await import(await moduleUrl('api/researchExperts',
  source => source.replace("import { api } from './client'",
    'function api<T>(path: string, init?: RequestInit) { return { path, method: init?.method, body: init?.body && JSON.parse(init.body) } }')))

const agents = ['04', '05', '06', '10', '12'].map(code => ({
  id: 'definition-' + code, key: 'role-' + code, status: 'published', name: '科研专家 R' + code,
}))
const candidates = agents.map(({ id }) => ({ id, type: 'agent', surface: 'experts' }))
const blocks = [
  ['科研写作与审校', 'category', [0, 1, 2, 3, 4], 'navy'],
  ['立项与开题', 'scene', [0, 1, 4], 'navy'],
  ['实施与变更', 'scene', [2, 4], 'teal'],
  ['总结与复审', 'scene', [3, 4], 'indigo'],
].map(([title, kind, indexes, cover]) => ({
  title, kind, cover, limit: Math.min(indexes.length, 3), description: title + '说明',
  items: indexes.map((i, j) => ({ key: agents[i].key, note: title + '推荐' + i, pinned: j === 0 })),
}))
const preview = {
  organization: '测试组织', digest: 'd'.repeat(64), scope: 'all', issues: [], can_create: false, can_publish: false,
  agents, skills: [{ status: 'builtin' }, { status: 'published' }], blocks,
}
const layout = { mode: 'custom', blocks: [newBlock('experts', 'feature', [])] }

test('科研专家按范围预览，创建与发布分用不同接口，只提交当前预览范围和摘要', () => {
  assert.equal(previewResearchExperts('pilot').path, '/admin/research-experts/preview?scope=pilot')
  assert.equal(previewResearchExperts('all').path, '/admin/research-experts/preview?scope=all')
  for (const operation of ['drafts', 'publish']) {
    assert.deepEqual(submitResearchExperts(operation, preview), {
      path: '/admin/research-experts/' + operation, method: 'POST',
      body: { scope: 'all', expected_digest: preview.digest },
    })
  }
})

test('草稿和待发布项目分开处理，缺项、冲突或预览摘要失效不能进入发布确认', () => {
  const draft = { ...preview, skills: [{ status: 'draft' }], can_publish: true }
  const mixed = { ...draft, can_create: true, skills: [...draft.skills, { status: 'missing' }] }
  assert.equal(researchAction(preview), 'done')
  assert.equal(researchAction(mixed), 'drafts')
  assert.equal(researchAction(draft), 'publish')
  for (const bad of [{ issues: ['缺少技能'] }, { digest: '' }, { can_publish: false },
    { skills: [{ status: 'missing' }] }, { agents: [{ status: 'conflict' }] }, { organization: '' }]) {
    assert.equal(researchAction({ ...draft, ...bad }), 'blocked')
  }
})

test('仅引用当前组织候选定义，四处复用同一位审校专家，保留推荐语、顺序和置顶', () => {
  const before = structuredClone(layout)
  const added = researchAdditions(layout, candidates, preview)
  assert.deepEqual(layout, before)
  assert.equal(new Set(added.map(b => b.id)).size, 4)
  assert.ok(added.every(b => b.scope === 'agent' && b.surface === 'experts'))
  assert.deepEqual(added.map(b => b.items.length), [5, 3, 2, 2])
  assert.deepEqual(added.slice(1).map(b => b.cover), ['navy', 'teal', 'indigo'])
  assert.deepEqual(added[0].items.map(i => i.id), candidates.map(c => c.id))
  assert.ok(added.every(b => b.items[0].pinned && !b.items.at(-1).pinned && b.items.at(-1).id === agents[4].id))
  assert.equal(new Set(added.map(b => b.items.at(-1).note)).size, 4)
  const custom = { mode: 'custom', blocks: [...layout.blocks, ...added] }
  assert.deepEqual(researchAdditions(custom, candidates, preview), [])
  assert.deepEqual(researchAdditions({ ...custom, blocks: custom.blocks.slice(0, -1) }, candidates, preview)
    .map(b => b.title), [blocks.at(-1).title])
})

test('同名、已归档、人工调整的板块一律保留，冲突发生在最后一张时也不部分写入', () => {
  for (const changed of [{ title: ' ' + blocks.at(-1).title }, { archived: true }, { visible: false }, { scope: 'both' }, { description: '自定义' },
    { group_ids: ['group'] }, { starts_at: '2027-06-01' }, { items: [] }]) {
    const last = researchAdditions(layout, candidates, preview).at(-1)
    const current = { mode: 'custom', blocks: [{ ...last, ...changed }] }
    const before = structuredClone(current)
    assert.throws(() => researchAdditions(current, candidates, preview), /同名板块/)
    assert.deepEqual(current, before)
  }
})

test('拒绝未发布、失效或非单专家引用，不改默认模式及超容量布局', () => {
  assert.throws(() => researchAdditions({ ...layout, mode: 'default' }, candidates, preview), /自定义/)
  assert.throws(() => researchAdditions({ ...layout, blocks: Array(147).fill(layout.blocks[0]) }, candidates, preview), /150/)
  assert.throws(() => researchAdditions(layout, candidates, { ...preview, scope: 'pilot' }), /发布/)
  assert.throws(() => researchAdditions(layout, candidates, { ...preview, skills: [{ status: 'draft' }] }), /发布/)
  assert.throws(() => researchAdditions(layout, candidates, { ...preview, blocks: blocks.slice(1) }), /不完整/)
  assert.throws(() => researchAdditions(layout, candidates, { ...preview, agents: [...agents.slice(0, 4), { ...agents[4], status: 'draft' }] }), /发布/)
  assert.throws(() => researchAdditions(layout, candidates.slice(1), preview), /候选/)
  assert.throws(() => researchAdditions(layout, candidates.map(row => ({ ...row, type: 'team' })), preview), /候选/)
  const unknown = structuredClone(preview)
  unknown.blocks[3].items[0].key = 'another-expert'
  assert.throws(() => researchAdditions(layout, candidates, unknown), /未发布/)
})

const guide = { code: 'R06', choices: [
  { name: '会议纪要', instruction: '保留建议状态。' },
  { name: '变更申请', instruction: '列出变更前后差异。' },
] }
const fields = { choice: '变更申请', output: 'word', project: '  项目甲  ', source: '批复 v2 第三页', range: '本季度' }

test('任务表单仅接受匹配角色类型的发布指南，团队需要负责人', () => {
  const role = { key: 'project-docs', expert_type: 'agent', research_guide: guide }
  assert.equal(taskGuide(role), guide)
  assert.equal(taskGuide({ key: 'project-docs' }), undefined)
  assert.equal(taskGuide({ ...role, key: 'project-docs-text' }), undefined)
  assert.equal(taskGuide({ ...role, expert_type: 'team' }), undefined)
  const team = { ...guide, lead: '阶段联审负责人', code: 'T01' }
  assert.equal(taskGuide({ ...role, research_guide: team }), undefined)
  assert.equal(taskGuide({ ...role, expert_type: 'team', research_guide: team }), team)
  assert.equal(taskGuide({ ...role, research_guide: { choices: [] } }), undefined)
})

test('文种与交付方式单选，选填项只使用用户提供的内容，审校专家不导出 Word 或 PDF', () => {
  for (const code of ['R04', 'R05', 'R06', 'R10']) {
    assert.deepEqual(taskOutputs(code).map(output => output.value), ['chat', 'markdown', 'word', 'pdf'])
  }
  const prompt = taskPrompt(guide, fields)
  for (const part of ['项目甲', fields.source, fields.range, fields.choice, guide.choices[1].instruction, 'Word']) {
    assert.ok(prompt.includes(part))
  }
  assert.doesNotMatch(prompt, /PDF|会议纪要|保留建议状态/)
  const audit = { code: 'R12', choices: [{ name: '复审问题单', instruction: '沿用原编号。' }] }
  const review = { choice: '复审问题单', project: ' ', source: '', range: '' }
  assert.deepEqual(taskOutputs('R12').map(output => output.value), ['chat', 'markdown'])
  assert.match(taskPrompt(audit, { ...review, output: 'markdown' }), /Markdown 问题单/)
  assert.doesNotMatch(taskPrompt(audit, { ...review, output: 'chat' }), /项目名称|材料来源|日期或范围|Markdown/)
  for (const output of ['word', 'pdf']) assert.equal(taskPrompt(audit, { ...review, output }), '')
  assert.equal(taskPrompt(audit, { ...fields, output: 'chat' }), '')
})

test('带入任务保留完整原稿，同一段不重复追加，合并超出专家上限时不截断', () => {
  const task = taskPrompt(guide, fields) + '\n这是手动补充的要求。'
  const draft = '  首页已有输入  '
  const merged = appendTask(draft, task)
  assert.equal(merged, draft + '\n\n' + task)
  assert.equal(appendTask('', task), task)
  assert.equal(appendTask(merged, task.replaceAll('\n', '\r\n')), merged)
  assert.equal(appendTask(merged + '\n\n后续要求', task), merged + '\n\n后续要求')
  assert.equal(appendTask('已有一句话', '一句话'), '已有一句话\n\n一句话')
  assert.equal(appendTask(draft, ' '), draft)
  const limit = '字'.repeat(5997)
  assert.equal(appendTask(limit, '📄'), limit + '\n\n📄')
  assert.equal(appendTask(limit, '多字'), null)
})

test('新版任务表单按发布指南带入字段，新基金专家仅交付对话或 Markdown', () => {
  const funding = { code: 'R14', choices: [{ name: '按本批指南准备材料', instruction: '定位正式通知。' }],
    fields: [{ key: 'funder', label: '发布机构' }, { key: 'batch', label: '资助年度与受理批次' },
      { key: 'internal_notice', label: '内审通知' }] }
  const form = { ...fields, choice: funding.choices[0].name, output: 'markdown',
    details: { funder: '  省基金委 ', batch: '2027 年度，2026 年第一批', internal_notice: ' ', extra: '忽略字段' } }
  const prompt = taskPrompt(funding, form)
  assert.match(prompt, /发布机构　省基金委\n资助年度与受理批次　2027 年度，2026 年第一批/)
  assert.match(prompt, /Markdown/)
  assert.doesNotMatch(prompt, /内审通知|忽略字段/)
  for (const code of ['R13', 'R14', 'R15']) {
    assert.deepEqual(taskOutputs(code).map(output => output.value), ['chat', 'markdown'])
    for (const output of ['word', 'pdf']) assert.equal(taskPrompt({ ...funding, code }, { ...form, output }), '')
  }
  assert.doesNotMatch(taskPrompt({ ...funding, fields: undefined }, form), /发布机构/)
})
