import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { createPinia, setActivePinia } from 'pinia'
import { reactive } from 'vue'
import ts from 'typescript'

const url = source => 'data:text/javascript;base64,' + Buffer.from(source).toString('base64')
const source = await readFile(new URL('../src/stores/workspaceDesktop.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, { compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022 } })
const code = outputText.replace("from 'vue'", `from '${import.meta.resolve('vue')}'`)
  .replace("from 'pinia'", `from '${import.meta.resolve('pinia')}'`)
  .replace("from '../api/workspaces'", `from '${url(`
    export const getWorkspaceDesktop=(...args)=>globalThis.desktopCase.status(...args)
    export const getWorkspaceFolder=(...args)=>globalThis.desktopCase.folder(...args)
    export const pickWorkspaceFolder=(...args)=>globalThis.desktopCase.pick(...args)
    export const openWorkspaceFolder=(...args)=>globalThis.desktopCase.open(...args)
  `)}'`)
  .replace("from '../lib/browserDirectories'", `from '${url('export const directoryOwner=user=>user?.membership_id,workspaceDirectory=(...args)=>globalThis.desktopCase.directory(...args)')}'`)
  .replace("from './auth'", `from '${url('export const useAuth=()=>globalThis.desktopCase.auth')}'`)
const { useWorkspaceDesktop } = await import(url(code))

async function fixture(t, fields) {
  setActivePinia(createPinia())
  const env = {
    auth: reactive({ user: { membership_id: 'first' }, viewEpoch: 0, can: () => true }),
    status: async () => ({ available: true }),
    directory: async () => undefined,
    ...fields,
  }
  globalThis.desktopCase = env
  const desktop = useWorkspaceDesktop()
  t.after(() => { desktop.$dispose(); delete globalThis.desktopCase })
  await Promise.resolve()
  return { desktop, env }
}

test('registered spaces open by id without checking an obsolete browser directory', async t => {
  let lookups = 0
  const { desktop } = await fixture(t, {
    directory: async () => { lookups++; return { name: '另一同名目录' } },
    open: async (id, folder, action) => {
      assert.deepEqual([id, folder, action], ['registered', undefined, undefined])
      return { status: 'opened' }
    },
  })
  assert.equal((await desktop.open('registered', undefined, new AbortController().signal)).status, 'opened')
  assert.equal(lookups, 0)
})

test('opening a legacy space never chooses a directory until the user explicitly links one', async t => {
  const calls = []
  let source = 'browser'
  const { desktop } = await fixture(t, {
    directory: async (owner, id) => {
      assert.deepEqual([owner, id], ['first', 'space'])
      return { name: '资料' }
    },
    open: async (id, folder, action) => {
      calls.push([id, folder, action])
      return action ? { status: 'cancelled' } : { status: 'needs_binding', source }
    },
  })
  const signal = new AbortController().signal
  assert.equal((await desktop.open('space', undefined, signal)).status, 'needs_binding')
  assert.deepEqual(calls, [['space', undefined, undefined]])
  assert.equal((await desktop.open('space', 'choose', signal)).status, 'cancelled')
  assert.deepEqual(calls[1], ['space', '资料', 'choose'])
  source = 'unknown'
  assert.deepEqual(await desktop.open('space', undefined, signal), { status: 'needs_binding', source: 'browser' })
  assert.equal(calls.length, 3)
})

test('all open buttons share a lock and a late handle from a previous account never opens a folder', async t => {
  let release, probes = 0, opened = 0
  const { desktop, env } = await fixture(t, {
    status: async () => { probes++; return { available: true } },
    directory: () => new Promise(resolve => { release = resolve }),
    open: async () => { opened++; return { status: 'opened' } },
  })
  const otherButton = useWorkspaceDesktop()
  const signal = new AbortController().signal
  const initial = desktop.open('space', 'choose', signal)
  assert.equal(otherButton.opening, true)
  assert.equal(await otherButton.open('space', undefined, new AbortController().signal), undefined)
  assert.equal(probes, 1)
  env.auth.user.membership_id = 'second'
  await Promise.resolve()
  release({ name: '旧账号的文件夹' })
  await assert.rejects(initial, { name: 'AbortError' })
  assert.equal(opened, 0)
  assert.equal(probes, 2)
  assert.equal(otherButton.opening, false)
})
