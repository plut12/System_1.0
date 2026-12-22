import type { LayoutBlock, MemberLayout, Surface } from '../api/catalogLayouts'

export interface CategoryOption {
  id: string
  title: string
  description?: string
  count?: number
}

export interface CatalogGroup<T> extends CategoryOption {
  entries: T[]
  notes: Map<string, string>
  block?: LayoutBlock
}

/** 先与成员有权浏览的完整目录求交，再由各页面搜索。全部始终直接使用原目录。 */
export function projectLayout<T extends { id: string }>(
  layout: MemberLayout | undefined, surface: Surface, entries: T[],
  legacy?: (item: T) => string, type?: 'agent' | 'team',
) {
  const categories: CatalogGroup<T>[] = [], highlights: CatalogGroup<T>[] = []
  if (!layout?.custom) {
    if (legacy) {
      const byTitle = new Map<string, T[]>()
      for (const item of entries) {
        const title = legacy(item)
        if (!title || title === '全部') continue
        if (!byTitle.has(title)) byTitle.set(title, [])
        byTitle.get(title)!.push(item)
      }
      byTitle.forEach((rows, title) => categories.push({ id: title, title, entries: rows, notes: new Map() }))
    }
    return { categories, highlights }
  }
  const byId = new Map(entries.map(item => [item.id, item]))
  for (const block of layout.blocks) {
    if (block.surface !== surface || block.kind === 'source') continue
    if (type && block.kind === 'category' && block.scope !== 'both' && block.scope !== type) continue
    const rows: T[] = [], notes = new Map<string, string>()
    // 置顶仅在本板块生效，同组内保留服务端顺序。
    for (const ref of [...block.items].sort((a, b) => Number(b.pinned) - Number(a.pinned))) {
      const item = byId.get(ref.id)
      if (!item || notes.has(ref.id)) continue
      rows.push(item)
      notes.set(ref.id, ref.note)
    }
    if (!rows.length) continue
    const target = block.kind === 'category' ? categories : highlights
    target.push({ id: block.id, title: block.title, description: block.description, count: rows.length,
      entries: rows, notes, block })
  }
  return { categories, highlights }
}

/** 上游按类目键分页，自选专题由服务端解析 slug，不能用当前页判断是否为空。 */
export function hubOptions(layout?: MemberLayout) {
  return layout?.custom ? layout.blocks.filter(block => block.surface === 'hub'
    && (block.kind === 'source' || block.kind === 'category')) : []
}
