import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import { ref } from 'vue'
import ts from 'typescript'

const moduleUrl = code => 'data:text/javascript;base64,' + Buffer.from(code).toString('base64')
async function setup(t, name, fixture, exposed) {
  const key = '__projectWorkspaceTest' + crypto.randomUUID().replaceAll('-', '')
  globalThis[key] = fixture
  t.after(() => { delete globalThis[key] })
  const prefix = 'const fixture=globalThis.' + key + ';'
  const source = await readFile(new URL('../src/components/' + name + '.vue', import.meta.url), 'utf8')
  const script = prefix + 'const defineProps=()=>fixture.props; const defineEmits=()=>fixture.emit;\n'
    + source.match(/<script setup lang="ts">([\s\S]*?)<\/script>/)[1] + '\nexport {' + exposed + '}'
  const modules = {
    vue: 'export {ref,computed} from "' + import.meta.resolve('vue') + '"; export const inject=()=>fixture.host,onMounted=()=>{},onBeforeUnmount=()=>{}',
    '../stores/auth': 'export const useAuth=()=>fixture.auth',
    '../api/client': 'export const api=(...args)=>fixture.api(...args),formatBytes=String',
    '../api/workspaces': 'export const refreshWorkspaceNavigation=()=>{},createSpace=()=>{}',
    'naive-ui': 'export const useMessage=()=>({success:()=>{},error:()=>{}})',
  }
  let code = ts.transpileModule(script, {compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.ES2022}}).outputText
  for(const [name, stub] of Object.entries(modules)) code=code.replaceAll("from '"+name+"'",'from "'+moduleUrl(prefix+stub)+'"')
  return import(moduleUrl(code))
}

test('a private chat attachment is linked by file ID without uploading, and archive and file permission are respected', async t => {
  const requests=[], emitted=[]
  const conversation = ref({project_workspace_id:'space',project_workspace_archived:false})
  const permissions = ref(true)
  const file = {id:'private-file',status:'ready',size_bytes:7,name:'读数.txt'}
  const ui = await setup(t,'WorkspaceLinkButton',{
    props:{file},host:{selection:ref({id:'space',name:'风机'}),conversation},
    auth:{can:()=>permissions.value},emit:(...args)=>emitted.push(args),
    api:async (path,options)=>{requests.push([path,options.method,JSON.parse(options.body)]);return {id:'entry'}},
  },'available,link')
  await ui.link()
  assert.deepEqual(requests,[['/workspaces/space/entries','POST',{kind:'file',file_id:'private-file'}]])
  assert.equal(emitted[0][1].workspace_entry_id,'entry')
  assert.equal(emitted[0][1].workspace_source_id,'space')
  conversation.value.project_workspace_archived=true
  assert.equal(ui.available.value,false)
  await ui.link()
  conversation.value.project_workspace_archived=false
  permissions.value=false
  await ui.link()
  assert.equal(requests.length,1)
})

test('directory import preflight uses server extensions and size and shares the in-flight config request', async t => {
  const paths=[]
  let resolveOptions
  const options = new Promise(resolve => {resolveOptions=resolve})
  const ui = await setup(t,'WorkspaceImport',{
    props:{},auth:{user:{org:{id:'org'},membership_id:'member'}},emit:()=>{},
    api:async path=>{paths.push(path);return options},
  },'importOptions,select,intent,rejected')
  const makeFile=(name, text)=>{
    const file=new File([text],name)
    Object.defineProperty(file,'webkitRelativePath',{value:'项目/设计/'+name})
    return file
  }
  const warm=ui.importOptions()
  const selected=ui.select({target:{value:'',files:[
    makeFile('说明.md','x'), makeFile('实测.csv','12345'), makeFile('报告.PDF','123')
  ]}})
  resolveOptions({formats:['.pdf','.csv'],max_upload_bytes:4})
  await Promise.all([warm,selected])
  assert.deepEqual(paths,['/workspaces/import-options'])
  assert.deepEqual(ui.rejected.value,['设计/说明.md','设计/实测.csv'])
  assert.deepEqual(ui.intent.value.items.map(i=>i.relative_path),['设计/报告.PDF'])
  assert.equal(ui.intent.value.items[0].size_bytes,3)
})
