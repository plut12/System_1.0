<!-- 收集登录凭据并调用身份服务，在验证成功后进入工作台。 -->
<script setup lang="ts">
import { computed, nextTick, ref, useTemplateRef } from 'vue'
import { gsap } from 'gsap'
import { useRoute, useRouter } from 'vue-router'
import { NButton, NInput, NForm, NFormItem, useMessage, type InputInst } from 'naive-ui'
import { Waves, ArrowRight, Eye, EyeOff, ShieldCheck } from 'lucide-vue-next'
import { loginDestination } from '../router'
import { useEntranceMotion } from '../composables/useEntranceMotion'
import { useAuth } from '../stores/auth'
const username = ref(''), password = ref(''), loading = ref(false)
const auth = useAuth(), route = useRoute(), router = useRouter(), toast = useMessage()
const attempted = ref(false), passwordVisible = ref(false)
const usernameInput = ref<InputInst>(), passwordInput = ref<InputInst>()
const usernameMissing = computed(() => attempted.value && !username.value.trim())
const passwordMissing = computed(() => attempted.value && !password.value)
const loginPage = useTemplateRef<HTMLElement>('loginPage')
useEntranceMotion(loginPage, () => {
  const intro = gsap.timeline({ defaults: { ease: 'power2.out' } })
  intro.from('.ocean-line', {
    scaleX: 0.2, transformOrigin: 'left center', duration: 0.32, clearProps: 'transform,transformOrigin',
  }, 0)
  intro.from('.login-heading h1, .login-card h2', {
    y: 5, opacity: 0.7, duration: 0.28, stagger: 0.04, clearProps: 'transform,opacity',
  }, 0)
})
/** 防止重复提交地执行登录，成功后按已验证路由目标跳转，失败保留安全提示。 */
async function submit() {
  if (loading.value) return
  attempted.value = true
  if (usernameMissing.value || passwordMissing.value) {
    await nextTick()
    const firstMissing = usernameMissing.value ? usernameInput : passwordInput
    firstMissing.value?.focus()
    return
  }
  loading.value = true
  try {
    await auth.login(username.value.trim(), password.value)
    await router.replace(loginDestination(route.query.redirect))
  }
  catch (e) { toast.error((e as Error).message) }
  finally { loading.value = false }
}
</script>
<template>
  <div ref="loginPage" class="login-page"><div class="login-intro"><div class="brand"><span class="brand-mark"><Waves :size="25" /></span>海工工作台</div><div class="login-heading"><span class="ocean-line" /><h1>让知识汇聚，<br />让工作向前。</h1><p>连接项目资料与团队协作，<br />为下一步智能化工作，准备一个清晰的起点。</p><span class="login-note"><ShieldCheck :size="17" /> 团队私有空间 · 按角色授权</span></div><div class="ocean-art" aria-hidden="true"><div /><div /><div /></div><span class="login-footer">海工智能工作台 / 0.1</span></div><div class="login-form-area"><section class="login-card"><h2>登录工作空间</h2><p>使用管理员为你分配的团队账号</p>
      <NForm novalidate @submit.prevent="submit">
        <NFormItem label="账号" required :label-props="{ for: 'login-username' }" :validation-status="usernameMissing ? 'error' : undefined">
          <NInput ref="usernameInput" v-model:value="username" placeholder="请输入账号" size="large"
            :input-props="{ id: 'login-username', name: 'username', autocomplete: 'username', required: true,
              'aria-label': '账号', 'aria-invalid': usernameMissing || undefined, 'aria-describedby': usernameMissing ? 'login-username-error' : undefined }" />
          <template v-if="usernameMissing" #feedback><span id="login-username-error">请输入账号</span></template>
        </NFormItem>
        <NFormItem label="密码" required :label-props="{ for: 'login-password' }" :validation-status="passwordMissing ? 'error' : undefined">
          <NInput ref="passwordInput" v-model:value="password" :type="passwordVisible ? 'text' : 'password'" placeholder="请输入密码" size="large"
            :input-props="{ id: 'login-password', name: 'password', autocomplete: 'current-password', required: true,
              'aria-label': '密码', 'aria-invalid': passwordMissing || undefined, 'aria-describedby': passwordMissing ? 'login-password-error' : undefined }">
            <template #suffix>
              <button type="button" class="login-password-toggle" :aria-label="passwordVisible ? '隐藏密码' : '显示密码'"
                :aria-pressed="passwordVisible" @click="passwordVisible = !passwordVisible">
                <EyeOff v-if="passwordVisible" :size="18" aria-hidden="true" /><Eye v-else :size="18" aria-hidden="true" />
              </button>
            </template>
          </NInput>
          <template v-if="passwordMissing" #feedback><span id="login-password-error">请输入密码</span></template>
        </NFormItem>
        <NButton attr-type="submit" type="primary" size="large" block :loading="loading">登录<template #icon><ArrowRight :size="17" /></template></NButton>
      </NForm>
      <p class="login-help">账号由团队管理员统一管理。<br />如需开通或恢复账号，请联系团队管理员。</p></section></div></div>
</template>

<style scoped>
.login-password-toggle { display: inline-grid; place-items: center; width: 32px; height: 32px; padding: 0; border: 0; border-radius: 4px; background: transparent; color: var(--text-secondary); }
.login-password-toggle:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 0; }
</style>
