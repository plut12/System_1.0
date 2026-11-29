<script setup lang="ts">
import { ref } from 'vue'
import { NButton } from 'naive-ui'
import { api } from '../api/client'
import { downloadAttachment } from '../api/conversation'
import type { AcademicProject } from '../api/academic'

const props = defineProps<{ id: string }>()
const project = ref<AcademicProject | null>(), busy = ref(false), error = ref('')
async function refresh() {
  busy.value = true; project.value = undefined; error.value = ''
  try { project.value = (await api<{ project: AcademicProject | null }>('/academic/conversations/' + props.id)).project }
  catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
</script>
<template>
  <section><RouterLink :to="'/chat/' + id">打开专家工作区</RouterLink> · <NButton text :loading="busy" @click="refresh">查看当前成果</NButton>
    <p v-if="error" role="alert">{{ error }}</p><p v-else-if="project === null">等待选择写作模板</p>
    <template v-if="project"><p>{{ project.title }} · 稿件版本 {{ project.document_revision }}</p>
      <details v-for="section in project.document?.sections" :key="section.id"><summary>{{ section.heading }}</summary>
        <template v-for="(block, i) in section.blocks" :key="i"><p v-if="block.type === 'paragraph'">{{ block.text }}</p>
          <ul v-else-if="block.type === 'list'"><li v-for="(line, j) in block.items" :key="j">{{ line }}</li></ul>
          <table v-else><thead><tr><th v-for="(col, j) in block.columns" :key="j">{{ col }}</th></tr></thead><tbody><tr v-for="(row, j) in block.rows" :key="j"><td v-for="(cell, k) in row" :key="k">{{ cell }}</td></tr></tbody></table>
        </template></details>
      <NButton v-for="file in project.exports" :key="file.file_id" :disabled="!file.available" @click="downloadAttachment({id:file.file_id,name:file.name,size_bytes:file.size_bytes,status:'ready'}).catch(e => error = String(e))">{{ file.name }}</NButton>
    </template>
  </section>
</template>
