import { api, authorizedFetch } from './client'
import type { CapabilityPackageImport, CapabilityPackagePreview } from './capabilityPackages'
import type { ChatSkill } from './conversation'

export interface MarketSkill extends ChatSkill {
  category: string; featured: boolean; use_count: number; install_count: number; updated_at: string
}
export interface HubSkill {
  slug: string; name: string; description: string; category: string; version: string; author: string
  downloads: number; stars: number; paid: boolean; requires_api_key: boolean; changelog?: string
  local: HubLocalSkill | null
}
export interface HubLocalSkill {
  skill_id: string; key: string; status: 'draft' | 'hidden' | 'disabled' | 'available'
  added: boolean; imported_version: string; published_version: string | null; release_no: number | null
  has_draft_update: boolean; blocker: string | null
}
export type HubPreview = CapabilityPackagePreview & { installation_blocker: string | null }
export interface SkillSuite {
  id: string; name: string; source: string; description: string; version: string | null
  skills: Pick<ChatSkill, 'id' | 'key' | 'name' | 'chat_available' | 'usage_modes'>[]
  available: boolean; installed: boolean; enabled: boolean
}
const prefix = '/skills/market'
const hubPath = (slug: string) => `${prefix}/skillhub/${encodeURIComponent(slug)}`
const suitePath = (id: string) => `${prefix}/suites/${encodeURIComponent(id)}`

export const recommendedSkills = () => api<{ items: MarketSkill[] }>(`${prefix}/recommended`)
export const hubCategories = () => api<{ items: { key: string; name: string }[] }>(`${prefix}/skillhub/categories`)
export const hubSkills = (q: string, category: string, sort: string, page: number, signal: AbortSignal) =>
  api<{ items: HubSkill[]; total: number }>(`${prefix}/skillhub?${new URLSearchParams({ q, category, sort, page: String(page) })}`, { signal })
export const hubTopicSkills = (block: string, q: string, sort: string, page: number, signal: AbortSignal) =>
  api<{ items: HubSkill[]; total: number; unavailable?: string[] }>(`/catalog-layouts/skills/hub/${encodeURIComponent(block)}?${
    new URLSearchParams({ q, sort, page: String(page), limit: '24' })}`, { signal })
export const hubDetail = (slug: string, signal: AbortSignal) => api<HubSkill>(hubPath(slug), { signal })
export const previewHubSkill = (slug: string, version: string, signal: AbortSignal) =>
  api<HubPreview>(`${hubPath(slug)}/preview`, { method: 'POST', body: JSON.stringify({ version }), signal })
export const importHubSkill = (slug: string, version: string, preview: HubPreview, install: boolean) =>
  api<CapabilityPackageImport & { local: HubLocalSkill | null }>(`${hubPath(slug)}/import`, { method: 'POST', body: JSON.stringify({
    version, install, expected_sha256: preview.package.sha256, target_skill_id: preview.update_target?.id,
    expected_version: preview.update_target?.expected_version,
  }) })
export const skillSuites = () => api<{ items: SkillSuite[] }>(`${prefix}/suites`)
export const addSkillSuite = (id: string) => api<{ enabled: boolean }>(suitePath(id), { method: 'POST' })
export const setSuiteEnabled = (id: string, enabled: boolean) =>
  api<{ enabled: boolean }>(suitePath(id), { method: 'PUT', body: JSON.stringify({ enabled }) })
export const removeSkillSuite = (id: string) => authorizedFetch(suitePath(id), { method: 'DELETE' })
