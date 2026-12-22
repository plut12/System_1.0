import type { AdminBlock, Candidate, Layout, LayoutItem, ModuleKey, Surface } from '../api/catalogLayouts'

export const modules: Record<ModuleKey, { name: string; surfaces: Surface[] }> = {
  agents: { name: '专家与专家团', surfaces: ['experts'] },
  skills: { name: '技能', surfaces: ['recommended', 'hub', 'suites'] },
  tools: { name: '工具与连接', surfaces: ['apps', 'tools'] },
}
export const surfaceNames: Record<Surface, string> = {
  experts: '专家与专家团', recommended: '推荐技能', hub: 'SkillHub', suites: '套件', apps: '应用连接器', tools: '内置工具',
}
export const kindNames = { category: '横向分类', scene: '场景卡', feature: '精选区', source: '来源分类' }
export const typeNames: Record<string, string> = {
  agent: '专家', team: '专家团', skill: '技能', suite: '套件', app: '连接器', tool: '工具', hub: 'SkillHub',
}
export function kinds(surface: Surface): AdminBlock['kind'][] {
  if (surface === 'experts') return ['scene', 'feature', 'category']
  if (surface === 'hub') return ['source', 'category']
  return ['feature', 'category']
}

// 局域网的 HTTP 环境不一定支持 randomUUID。
export function uuid() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  return [...bytes].map((byte, i) => ([4, 6, 8, 10].includes(i) ? '-' : '') + byte.toString(16).padStart(2, '0')).join('')
}
export function copy<T>(input: T): T {
  return JSON.parse(JSON.stringify(input))
}
export function newBlock(surface: Surface, kind: AdminBlock['kind'], blocks: AdminBlock[], original?: AdminBlock): AdminBlock {
  const used = new Set(blocks.filter(b => b.surface === surface).map(b => b.title))
  const base = original ? [...original.title].slice(0, 15).join('') + ' 副本' : '新建' + (kind === 'category' && surface === 'hub' ? '自选专题' : kindNames[kind])
  let title = base
  for (let i = 2; used.has(title); i++) title = base + ' ' + i
  const id = uuid()
  if (original) return { ...copy(original), id, title, visible: false, archived: false }
  return {
    id, surface, kind, title, description: '', scope: 'both', visible: true, archived: false,
    cover: 'navy', source_key: '', limit: kind === 'feature' ? 2 : 3, starts_at: null, ends_at: null,
    items: [], group_ids: [], rule: { category: '', tag: '', stage: '' }, excluded_ids: [],
  }
}

// 同一来源下的板块相互独立，保留不参与当前排序的其他板块位置。
export function shift<T>(all: T[], ordered: T[], current: T, step: number) {
  const index = ordered.indexOf(current)
  const from = all.indexOf(current), to = all.indexOf(ordered[index + step])
  if (index >= 0 && from >= 0 && to >= 0) [all[from], all[to]] = [all[to], all[from]]
}
export function fits(block: AdminBlock, candidate: Candidate) {
  return candidate.surface === block.surface && (block.scope === 'both' || candidate.type === block.scope)
}
function normalize(value: string) {
  return value.normalize('NFKC').trim().toLowerCase()
}
export function ruleMatches(block: AdminBlock, candidate: Candidate) {
  const { category, tag, stage } = block.rule
  return !!(category || tag || stage) && fits(block, candidate) && (!category || normalize(candidate.category) === normalize(category))
    && (!tag || candidate.tags.some(value => normalize(value) === normalize(tag))) && (!stage || normalize(candidate.stage) === normalize(stage))
}
export function memberships(blocks: AdminBlock[], candidate: Candidate) {
  return blocks.filter(b => !b.archived && fits(b, candidate) && (
    b.items.some(item => item.id === candidate.id) || (ruleMatches(b, candidate) && !b.excluded_ids.includes(candidate.id))
  ))
}
export function addItems(target: AdminBlock, items: LayoutItem[]) {
  const included = new Set(target.items.map(item => item.id))
  for (const item of items) {
    if (!included.has(item.id)) target.items.push({ ...item })
    included.add(item.id)
  }
  target.excluded_ids = target.excluded_ids.filter(id => !included.has(id))
}
export function itemLimit(block: AdminBlock) {
  return block.surface === 'hub' ? 24 : 500
}
export function transferProblem(target: AdminBlock, items: LayoutItem[], candidates: Candidate[]) {
  if (items.some(item => target.items.some(row => row.id === item.id))) return '目标已有部分所选内容，请先取消勾选重复项。'
  if (items.length + target.items.length > itemLimit(target)) return '超出目标板块的容量。'
  if (target.surface !== 'hub' && items.some(item => !candidates.some(row => row.id === item.id && fits(target, row)))) {
    return '所选内容已失效或不符合目标的类型范围。'
  }
  return ''
}
export function removeItems(block: AdminBlock, ids: string[], candidates: Candidate[]) {
  block.items = block.items.filter(item => !ids.includes(item.id))
  // 自动收录条件仍会命中的项目需同时排除，避免移出后立即又出现。
  for (const row of candidates) {
    if (ids.includes(row.id) && ruleMatches(block, row) && !block.excluded_ids.includes(row.id)) block.excluded_ids.push(row.id)
  }
}

export function layoutChanges(current: Layout, next: Layout) {
  const changes: string[] = []
  if (current.mode !== next.mode) changes.push(next.mode === 'default' ? '恢复系统默认目录' : '启用自定义布局')
  const before = new Map(current.blocks.map(b => [b.id, b]))
  const after = new Set(next.blocks.map(b => b.id))
  for (const b of current.blocks) if (!after.has(b.id)) changes.push(surfaceNames[b.surface] + ' · 移出「' + b.title + '」')
  for (const b of next.blocks) {
    const prior = before.get(b.id)
    const prefix = surfaceNames[b.surface] + ' · ' + b.title + '　'
    if (!prior) { changes.push(prefix + '新增' + kindNames[b.kind] + '，手选 ' + b.items.length + ' 项'); continue }
    const details: string[] = []
    if (prior.title !== b.title) details.push('原名「' + prior.title + '」')
    if (prior.archived !== b.archived) details.push(b.archived ? '归档' : '恢复')
    if (prior.visible !== b.visible) details.push(b.visible ? '显示' : '隐藏')
    if (prior.scope !== b.scope || prior.group_ids.join() !== b.group_ids.join()) details.push('调整受众或类型')
    if (prior.starts_at !== b.starts_at || prior.ends_at !== b.ends_at) details.push('更改展示时间')
    if (JSON.stringify(prior.rule) !== JSON.stringify(b.rule) || prior.excluded_ids.join() !== b.excluded_ids.join()) details.push('调整收录条件')
    if (JSON.stringify(prior.items) !== JSON.stringify(b.items)) {
      const added = b.items.filter(item => !prior.items.some(o => o.id === item.id)).length
      const removed = prior.items.length + added - b.items.length
      details.push(added || removed ? '加入 ' + added + ' 项，移出 ' + removed + ' 项' : '调整排序、置顶或推荐语')
    }
    if (!details.length && JSON.stringify(b) !== JSON.stringify(prior)) details.push('更新展示设置')
    if (details.length) changes.push(prefix + details.join('、'))
  }
  const oldOrder = current.blocks.filter(b => after.has(b.id)).map(b => b.id)
  const newOrder = next.blocks.filter(b => before.has(b.id)).map(b => b.id)
  if (oldOrder.join() !== newOrder.join()) changes.push('调整板块顺序')
  return changes
}
