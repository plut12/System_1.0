import type { AdminBlock, Candidate, Layout } from '../api/catalogLayouts'
import type { ResearchPreview } from '../api/researchExperts'
import { newBlock } from './catalogLayoutEditor'

export function researchAction(preview: ResearchPreview) {
  const entries = [...preview.agents, ...preview.skills]
  if (!preview.organization || !preview.digest || !preview.agents.length || preview.issues.length
    || entries.some(row => row.status === 'conflict')) return 'blocked'
  if (entries.some(row => row.status === 'missing')) return preview.can_create ? 'drafts' : 'blocked'
  if (entries.some(row => row.status === 'draft')) return preview.can_publish ? 'publish' : 'blocked'
  return 'done'
}

function sameBlock(current: AdminBlock, template: AdminBlock) {
  return current.title === template.title && current.scope === 'agent' && current.visible && !current.archived
    && !current.starts_at && !current.ends_at && !current.group_ids.length
    && !current.excluded_ids.length && !Object.values(current.rule).some(Boolean)
    && current.description === template.description && current.cover === template.cover
    && current.limit === template.limit && current.items.length === template.items.length
    && current.items.every(({ id, pinned, note }, i) => {
      const expected = template.items[i]
      return id === expected.id && pinned === expected.pinned && note === expected.note
    })
}

// 先在内存里核对所有候选和冲突。整组通过后才把新增板块交给编辑器。
export function researchAdditions(layout: Layout, candidates: Candidate[], preview: ResearchPreview): AdminBlock[] {
  if (layout.mode !== 'custom') throw new Error('请先切换至自定义布局。')
  if (preview.scope !== 'all' || preview.agents.length !== 5 || researchAction(preview) !== 'done'
    || preview.agents.some(agent => agent.status !== 'published')) {
    throw new Error('请先在「专家与技能管理 → 科研专家」核对并发布全部五位文件版专家。')
  }
  const ids = new Map<string, string>()
  for (const agent of preview.agents) {
    if (!agent.id || !candidates.some(row => row.surface === 'experts' && row.type === 'agent' && row.id === agent.id)) {
      throw new Error('当前候选中没有「' + agent.name + '」。请核对可见范围或刷新目录。')
    }
    ids.set(agent.key, agent.id)
  }
  if (ids.size !== 5 || new Set(ids.values()).size !== 5
    || preview.blocks.filter(block => block.kind === 'category').length !== 1
    || preview.blocks.filter(block => block.kind === 'scene').length !== 3) {
    throw new Error('科研专家或场景配置不完整，请重新核对。')
  }
  const additions: AdminBlock[] = []
  const normalize = (s: string) => s.normalize('NFKC').trim().toLowerCase()
  for (const template of preview.blocks) {
    const block = newBlock('experts', template.kind, [])
    block.title = template.title
    block.description = template.description
    block.scope = 'agent'
    block.cover = template.cover
    block.limit = template.limit
    block.items = template.items.map(({ key, pinned, note }) => {
      const id = ids.get(key)
      if (!id) throw new Error('「' + template.title + '」包含未发布的专家。')
      return { id, pinned, note }
    })
    if (!block.items.length || new Set(block.items.map(item => item.id)).size !== block.items.length) {
      throw new Error('「' + block.title + '」的专家列表为空或有重复。')
    }
    const existing = [...layout.blocks, ...additions].filter(b => b.surface === 'experts' && b.kind === block.kind
      && b.scope !== 'team' && normalize(b.title) === normalize(block.title))
    if (!existing.length) additions.push(block)
    else if (existing.length !== 1 || !sameBlock(existing[0], block)) {
      throw new Error('「' + block.title + '」已有同名板块，设置与模板不同。请先核对原板块，本次未改动。')
    }
  }
  if (layout.blocks.length + additions.length > 150) throw new Error('加入科研场景将超过 150 个板块的上限。')
  return additions
}
