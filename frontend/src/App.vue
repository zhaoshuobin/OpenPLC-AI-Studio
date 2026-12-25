<template>
  <div class="min-h-screen flex bg-slate-50">
    <!-- ==================== Industrial SaaS Login Screen ==================== -->
    <div v-if="!user" class="flex-1 grid grid-cols-1 lg:grid-cols-12 min-h-screen">
      <!-- Left Dark Brand Showcase -->
      <div class="hidden lg:flex lg:col-span-6 bg-slate-900 text-slate-100 p-12 flex-col justify-between relative overflow-hidden">
        <div class="space-y-2 z-10">
          <div class="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-blue-500/15 border border-blue-400/30 text-blue-300 text-xs font-medium">
            OpenPLC AI Studio · v2.0
          </div>
          <h1 class="text-3xl font-bold tracking-tight text-white pt-3">
            工业级 MicroPython PLC<br />AI 编程与安全下发工作台
          </h1>
          <p class="text-sm text-slate-400 max-w-md pt-2 leading-relaxed">
            面向开放式硬件控制器的全闭环工程平台：混合向量 RAG、可视化流程图确认门禁、AST 安全沙箱校验、AI 代码评审与断点续传下发状态机。
          </p>
        </div>

        <div class="grid grid-cols-2 gap-4 z-10 my-8">
          <div class="p-4 rounded-xl bg-slate-800/70 border border-slate-700/80 space-y-1">
            <div class="text-xs font-semibold text-blue-400">双门禁防漂移</div>
            <div class="text-xs text-slate-300">流程图 SHA-256 锁定 + AI/人工审查门禁，未通过严格 409 拦截</div>
          </div>
          <div class="p-4 rounded-xl bg-slate-800/70 border border-slate-700/80 space-y-1">
            <div class="text-xs font-semibold text-emerald-400">真 AST 安全沙箱</div>
            <div class="text-xs text-slate-300">模块导入白名单、防别名逃逸与硬件 GPIO 引脚静态核验</div>
          </div>
          <div class="p-4 rounded-xl bg-slate-800/70 border border-slate-700/80 space-y-1">
            <div class="text-xs font-semibold text-amber-400">轻量混合 RAG</div>
            <div class="text-xs text-slate-300">权限前置过滤 + BM25/向量 RRF 融合 + 防滑窗拼凑固定片段</div>
          </div>
          <div class="p-4 rounded-xl bg-slate-800/70 border border-slate-700/80 space-y-1">
            <div class="text-xs font-semibold text-sky-400">BYOK 零留痕</div>
            <div class="text-xs text-slate-300">支持离线 Mock 演示与浏览器纯内存临时 API Key 透传</div>
          </div>
        </div>

        <div class="text-xs text-slate-500 z-10 flex items-center justify-between border-t border-slate-800 pt-4">
          <span>ESP32-S3 · AI-PLC-S3-V2 · MicroPython 1.23</span>
          <span>HttpOnly Cookie · SQLite WAL</span>
        </div>
      </div>

      <!-- Right Login Card -->
      <div class="col-span-1 lg:col-span-6 flex items-center justify-center p-6 bg-slate-50">
        <div class="bg-white max-w-md w-full p-8 rounded-2xl border border-slate-200 shadow-sm space-y-6">
          <div class="space-y-1">
            <div class="lg:hidden text-xs font-semibold text-blue-600">OpenPLC AI Studio v2.0</div>
            <h2 class="text-2xl font-bold text-slate-900">登录工作台</h2>
            <p class="text-xs text-slate-500">
              Web 会话采用 <code>HttpOnly + SameSite=Strict</code> Cookie 保护；需同时测试 A/B 双角色请使用普通窗口 + 无痕窗口。
            </p>
          </div>

          <div v-if="loginErr" class="p-3 bg-red-50 border border-red-200 text-red-700 text-xs rounded-lg">
            {{ loginErr }}
          </div>

          <div class="space-y-4">
            <div>
              <label class="block text-xs font-medium text-slate-700 mb-1">用户名</label>
              <input
                v-model="loginForm.username"
                @keyup.enter="doLogin"
                class="w-full border border-slate-300 rounded-lg px-3.5 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                placeholder="admin 或 engineer_a"
              />
            </div>
            <div>
              <label class="block text-xs font-medium text-slate-700 mb-1">密码</label>
              <input
                v-model="loginForm.password"
                @keyup.enter="doLogin"
                type="password"
                class="w-full border border-slate-300 rounded-lg px-3.5 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
                placeholder="输入密码"
              />
            </div>
            <button
              @click="doLogin"
              :disabled="loggingIn"
              class="w-full py-2.5 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white rounded-lg font-medium text-sm transition"
            >
              {{ loggingIn ? '正在验证会话...' : '登录工作台' }}
            </button>
          </div>

          <div v-if="showDemoAccounts" class="pt-4 border-t border-slate-100 space-y-2">
            <div class="text-xs text-slate-400">快速填充演示账号：</div>
            <div class="grid grid-cols-2 gap-2 text-xs">
              <button
                @click="fillAccount('admin', 'admin123')"
                class="px-3 py-2 bg-slate-900 hover:bg-slate-800 text-white rounded-lg font-medium transition"
              >
                管理员 B (admin)
              </button>
              <button
                @click="fillAccount('engineer_a', 'user123')"
                class="px-3 py-2 bg-slate-100 hover:bg-slate-200 text-slate-800 rounded-lg font-medium transition"
              >
                工程师 A (engineer_a)
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- ==================== Main Industrial SaaS Shell ==================== -->
    <template v-else>
      <!-- Dark Left Sidebar -->
      <aside class="w-64 bg-slate-900 text-slate-200 flex flex-col shrink-0 border-r border-slate-800">
        <!-- Brand -->
        <div class="px-5 py-4 border-b border-slate-800 flex items-center justify-between">
          <div>
            <div class="font-bold text-white text-sm tracking-wide">OpenPLC AI Studio</div>
            <div class="text-[11px] text-slate-400">Industrial Workbench v2.0</div>
          </div>
          <span class="px-1.5 py-0.5 text-[10px] font-mono rounded bg-blue-600/20 text-blue-300 border border-blue-500/30">
            PLC
          </span>
        </div>

        <!-- Project Switcher -->
        <div class="p-3 border-b border-slate-800 space-y-2">
          <div class="flex items-center justify-between text-[11px] text-slate-400 px-1">
            <span>当前项目空间</span>
            <button @click="showNewProj = !showNewProj" class="text-blue-400 hover:text-blue-300">+ 新建</button>
          </div>
          <select
            v-model="selectedProjectId"
            @change="onSwitchProject"
            class="w-full bg-slate-800 border border-slate-700 text-slate-100 rounded-lg px-2.5 py-1.5 text-xs focus:outline-none focus:ring-1 focus:ring-blue-500"
          >
            <option v-for="p in projects" :key="p.id" :value="p.id">
              #{{ p.id }} {{ p.name }}
            </option>
          </select>

          <div v-if="showNewProj" class="p-2 bg-slate-800/90 rounded-lg border border-slate-700 space-y-1.5">
            <input
              v-model="newProjName"
              class="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1 text-xs text-white"
              placeholder="输入新项目名称"
            />
            <div class="flex justify-end gap-1.5">
              <button @click="showNewProj = false" class="px-2 py-0.5 text-[11px] text-slate-400">取消</button>
              <button @click="createProject" class="px-2.5 py-0.5 bg-blue-600 hover:bg-blue-500 text-white rounded text-[11px]">
                创建
              </button>
            </div>
          </div>
        </div>

        <!-- Navigation Menu -->
        <nav class="flex-1 p-3 space-y-5 overflow-y-auto">
          <div v-for="group in navGroups" :key="group.title" class="space-y-1">
            <div class="px-2.5 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
              {{ group.title }}
            </div>
            <button
              v-for="item in group.items"
              :key="item.key"
              @click="activeTab = item.key"
              :class="activeTab === item.key ? 'bg-blue-600 text-white shadow-sm' : 'text-slate-300 hover:bg-slate-800 hover:text-white'"
              class="w-full flex items-center justify-between px-3 py-2 rounded-lg text-xs font-medium transition"
            >
              <span>{{ item.label }}</span>
              <span v-if="item.badge" class="text-[10px] px-1.5 py-0.5 rounded bg-slate-800/80 text-slate-300">
                {{ item.badge }}
              </span>
            </button>
          </div>
        </nav>

        <!-- Sidebar Footer: BYOK & User -->
        <div class="p-3 border-t border-slate-800 space-y-2.5">
          <button
            @click="byokModalOpen = true"
            class="w-full flex items-center justify-between px-3 py-2 rounded-lg bg-slate-800 hover:bg-slate-700/80 border border-slate-700 text-xs transition"
          >
            <span class="flex items-center gap-2">
              <span :class="isByokActive ? 'bg-emerald-400' : 'bg-slate-500'" class="w-2 h-2 rounded-full"></span>
              <span>{{ isByokActive ? 'BYOK 内存密钥已启用' : '配置 BYOK 临时密钥' }}</span>
            </span>
            <span class="text-[10px] text-slate-400">设置</span>
          </button>

          <div class="flex items-center justify-between px-2 py-1.5 rounded-lg bg-slate-950/60 gap-1.5">
            <div class="min-w-0">
              <div class="text-xs font-semibold text-white truncate">{{ user.username }}</div>
              <div class="text-[10px] text-slate-400">
                {{ user.role === 'B' ? '管理员 (Role B)' : '工程师 (Role A)' }}
              </div>
            </div>
            <div class="flex items-center gap-1 shrink-0">
              <button
                @click="openPwdModal"
                class="px-2 py-1 text-[11px] bg-slate-800 hover:bg-blue-600/80 text-slate-300 hover:text-white rounded-md transition"
              >
                改密
              </button>
              <button
                @click="logout"
                class="px-2 py-1 text-[11px] bg-slate-800 hover:bg-red-600/80 text-slate-300 hover:text-white rounded-md transition"
              >
                退出
              </button>
            </div>
          </div>
        </div>
      </aside>

      <!-- Main Light Workbench -->
      <div class="flex-1 flex flex-col min-w-0">
        <!-- Top Context Bar -->
        <header class="bg-white border-b border-slate-200 px-6 py-3 flex flex-wrap items-center justify-between gap-3 sticky top-0 z-20">
          <div>
            <h2 class="text-base font-semibold text-slate-900">{{ currentHeader.title }}</h2>
            <p class="text-xs text-slate-500">{{ currentHeader.subtitle }}</p>
          </div>

          <div class="flex items-center gap-2.5 text-xs">
            <div v-if="devices.length" class="flex items-center gap-1.5 px-2.5 py-1 bg-slate-50 border border-slate-200 rounded-lg">
              <span class="w-2 h-2 rounded-full bg-emerald-500"></span>
              <select
                v-model="selectedDeviceId"
                @change="activeDeviceId = selectedDeviceId"
                class="bg-transparent text-slate-700 font-mono text-xs focus:outline-none"
              >
                <option v-for="d in devices" :key="d.id" :value="d.id">
                  {{ d.device_uid }} ({{ d.capability_version }})
                </option>
              </select>
            </div>
            <span v-else class="px-2.5 py-1 bg-amber-50 text-amber-700 border border-amber-200 rounded-lg">
              当前项目暂无设备
            </span>

            <span
              :class="llmModeBadge.cls"
              class="px-2.5 py-1 rounded-lg border font-medium"
            >
              {{ llmModeBadge.label }}
            </span>
          </div>
        </header>

        <div v-if="shellError" class="mx-6 mt-4 p-3 bg-red-50 border border-red-200 text-red-700 text-xs rounded-xl flex items-center justify-between">
          <span>{{ shellError }}</span>
          <button @click="shellError = ''" class="text-red-500 hover:text-red-700 font-semibold ml-3">✕</button>
        </div>

        <!-- Dynamic View Canvas -->
        <main class="flex-1 p-6 overflow-y-auto">
          <div class="max-w-7xl mx-auto">
            <FlowPanel
              v-if="activeTab === 'flow'"
              :key="`flow-${projectId}-${deviceId}`"
              :user="user"
              :projectId="projectId"
              :deviceId="deviceId"
              @go-code="(f: any) => { jumpFlowId = f.id; activeTab = 'code' }"
            />
            <CodeDeployPanel
              v-else-if="activeTab === 'code'"
              :key="`code-${projectId}-${deviceId}`"
              :user="user"
              :projectId="projectId"
              :deviceId="deviceId"
              :initialFlowId="jumpFlowId"
            />
            <AgentChatPanel
              v-else-if="activeTab === 'chat'"
              :key="`chat-${projectId}-${deviceId}`"
              :projectId="projectId"
              :deviceId="deviceId"
            />
            <RagPanel
              v-else-if="activeTab === 'rag'"
              :key="`rag-${projectId}`"
              :user="user"
              :projectId="projectId"
            />
            <BillingPanel
              v-else-if="activeTab === 'billing'"
              :key="`bill-${projectId}`"
              :projectId="projectId"
            />
            <AdminAuditPanel
              v-else-if="activeTab === 'admin' && user.role === 'B'"
              :key="`admin-${projectId}-${deviceId}`"
              :projectId="projectId"
              :deviceId="deviceId"
              @devices-changed="loadProjectDevices"
            />
          </div>
        </main>
      </div>
    </template>

    <ByokModal :open="byokModalOpen" @close="byokModalOpen = false" />

    <!-- Change Password Modal -->
    <div v-if="pwdModalOpen" class="fixed inset-0 z-50 bg-slate-900/60 backdrop-blur-sm flex items-center justify-center p-4">
      <div class="bg-white rounded-2xl max-w-md w-full border border-slate-200 shadow-2xl overflow-hidden">
        <div class="px-5 py-4 bg-slate-900 text-white flex items-center justify-between">
          <div>
            <h3 class="font-semibold text-sm">修改当前账号密码</h3>
            <p class="text-[11px] text-slate-400 mt-0.5">改密后旧会话 Token 将立即吊销并自动签发新凭证</p>
          </div>
          <button @click="pwdModalOpen = false" class="text-slate-400 hover:text-white text-sm px-2 py-1">✕</button>
        </div>

        <div class="p-5 space-y-3.5 text-xs">
          <div
            v-if="pwdMsg"
            :class="pwdMsgType === 'error' ? 'bg-red-50 border-red-200 text-red-700' : 'bg-emerald-50 border-emerald-200 text-emerald-700'"
            class="p-2.5 rounded-lg border"
          >
            {{ pwdMsg }}
          </div>
          <div>
            <label class="block text-slate-600 mb-1">原密码</label>
            <input
              v-model="pwdForm.old_password"
              type="password"
              autocomplete="current-password"
              class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
              placeholder="输入当前密码"
            />
          </div>
          <div>
            <label class="block text-slate-600 mb-1">新密码（至少 6 位）</label>
            <input
              v-model="pwdForm.new_password"
              type="password"
              autocomplete="new-password"
              class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
              placeholder="输入新密码"
            />
          </div>
          <div>
            <label class="block text-slate-600 mb-1">确认新密码</label>
            <input
              v-model="pwdForm.confirm_password"
              type="password"
              autocomplete="new-password"
              @keyup.enter="submitChangePassword"
              class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
              placeholder="再次输入新密码"
            />
          </div>
          <div class="flex justify-end gap-2 pt-2">
            <button @click="pwdModalOpen = false" class="px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg font-medium">
              关闭
            </button>
            <button
              @click="submitChangePassword"
              :disabled="pwdSubmitting"
              class="px-4 py-2 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white rounded-lg font-medium"
            >
              {{ pwdSubmitting ? '提交中...' : '确认修改密码' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { apiFetch, setActiveProjectId } from './api'
import { isByokActive, clearByok } from './stores/byok'
import ByokModal from './components/ByokModal.vue'
import RagPanel from './components/RagPanel.vue'
import FlowPanel from './components/FlowPanel.vue'
import CodeDeployPanel from './components/CodeDeployPanel.vue'
import AgentChatPanel from './components/AgentChatPanel.vue'
import BillingPanel from './components/BillingPanel.vue'
import AdminAuditPanel from './components/AdminAuditPanel.vue'

const user = ref<any>(null)
const loginForm = ref({ username: '', password: '' })
const loginErr = ref('')
const loggingIn = ref(false)

const serverShowDemoAccounts = ref(false)
const showDemoAccounts = computed(
  () => import.meta.env.VITE_SHOW_DEMO_ACCOUNTS !== 'false' && serverShowDemoAccounts.value
)

const pwdModalOpen = ref(false)
const pwdForm = ref({ old_password: '', new_password: '', confirm_password: '' })
const pwdMsg = ref('')
const pwdMsgType = ref<'ok' | 'error'>('ok')
const pwdSubmitting = ref(false)

const activeTab = ref('flow')
const projects = ref<any[]>([])
const selectedProjectId = ref<number>(1)
const activeProjectId = ref<number>(1)
const devices = ref<any[]>([])
const selectedDeviceId = ref<number | null>(null)
const activeDeviceId = ref<number | null>(null)
const jumpFlowId = ref<number | undefined>(undefined)

const showNewProj = ref(false)
const newProjName = ref('')
const byokModalOpen = ref(false)
const shellError = ref('')
const serverRealLlmConfigured = ref(false)

const projectId = computed(() => activeProjectId.value || 1)
const deviceId = computed<number | null>(() => activeDeviceId.value)

const llmModeBadge = computed(() => {
  if (isByokActive.value) {
    return { label: 'BYOK 真实模型就绪', cls: 'bg-emerald-50 text-emerald-700 border-emerald-200' }
  }
  if (serverRealLlmConfigured.value) {
    return { label: '服务端真实模型就绪', cls: 'bg-blue-50 text-blue-700 border-blue-200' }
  }
  return { label: 'Mock 离线模式', cls: 'bg-slate-100 text-slate-600 border-slate-200' }
})

const navGroups = computed(() => {
  const groups = [
    {
      title: '工程工作台',
      items: [
        { key: 'flow', label: '问卷与流程图', badge: '门禁' },
        { key: 'code', label: '代码审查与下发', badge: 'AST+AI' },
        { key: 'chat', label: 'AI 工程助手', badge: '多轮' },
      ],
    },
    {
      title: '知识资产',
      items: [{ key: 'rag', label: '混合知识库 (RAG)', badge: 'RRF' }],
    },
    {
      title: '运营与治理',
      items: [{ key: 'billing', label: '模型计费与配额', badge: '' }],
    },
  ]
  if (user.value?.role === 'B') {
    groups[2].items.push({ key: 'admin', label: '用户 / 设备 / 审计', badge: 'Admin' })
  }
  return groups
})

const headerMeta: Record<string, { title: string; subtitle: string }> = {
  flow: { title: '需求问卷与可视化流程图', subtitle: 'JSON 节点图为编辑真源 · 确认锁定生成 SHA-256 不可变快照' },
  code: { title: 'MicroPython 代码生成、AI 评审与模拟下发', subtitle: 'AST 安全沙箱校验 → AI/人工审查门禁 → 6 件套发布包 → CRC32 断点续传' },
  chat: { title: '多轮上下文 AI 工程助手', subtitle: '自动召回混合 RAG 引用与持久化会话记忆' },
  rag: { title: '公共硬件库与私有工艺库 (混合 RAG)', subtitle: '权限前置过滤 · BM25 + 256维向量 RRF 融合 · 固定前缀防拼凑' },
  billing: { title: 'LLM 计费统计与配额可视化', subtitle: '按 Provider / Model 实时追踪 Token 消耗与配额上限' },
  admin: { title: '系统治理、设备能力与全局审计', subtitle: '用户权限管理 · 逻辑禁用资产转移 · 硬件能力缓存与审计日志' },
}

const currentHeader = computed(() => headerMeta[activeTab.value] || headerMeta.flow)

function fillAccount(u: string, p: string) {
  loginForm.value.username = u
  loginForm.value.password = p
}

async function loadProjectDevices(targetProjectId?: number): Promise<boolean> {
  const pid = targetProjectId ?? activeProjectId.value
  try {
    shellError.value = ''
    const dRes = await apiFetch(`/api/devices?project_id=${pid}`)
    const nextDevices = dRes.items || []
    const nextDevId = nextDevices.length ? nextDevices[0].id : null
    devices.value = nextDevices
    selectedDeviceId.value = nextDevId
    // Commit projectId & deviceId atomically so child panels never mount with (newProject, oldDevice)
    activeProjectId.value = pid
    activeDeviceId.value = nextDevId
    return true
  } catch (e: any) {
    shellError.value = `加载项目 #${pid} 设备失败 (${e.status || 'ERR'}): ${e.message}`
    return false
  }
}

async function loadServerProviderStatus() {
  try {
    const pRes = await apiFetch('/api/llm/providers')
    serverRealLlmConfigured.value = (pRes.items || []).some(
      (p: any) => p.type === 'openai_compatible' && Boolean(p.configured)
    )
  } catch {
    serverRealLlmConfigured.value = false
  }
}

async function bootstrapContext() {
  const me = await apiFetch('/api/me')
  user.value = me
  const pRes = await apiFetch('/api/projects')
  projects.value = pRes.items || []
  if (projects.value.length) {
    selectedProjectId.value = projects.value[0].id
    setActiveProjectId(selectedProjectId.value)
  }
  await Promise.all([loadProjectDevices(selectedProjectId.value), loadServerProviderStatus()])
}

async function onSwitchProject() {
  const prevPid = activeProjectId.value
  const nextPid = selectedProjectId.value
  setActiveProjectId(nextPid)
  jumpFlowId.value = undefined
  const ok = await loadProjectDevices(nextPid)
  if (!ok) {
    selectedProjectId.value = prevPid
    setActiveProjectId(prevPid)
  }
}

function openPwdModal() {
  pwdForm.value = { old_password: '', new_password: '', confirm_password: '' }
  pwdMsg.value = ''
  pwdModalOpen.value = true
}

async function submitChangePassword() {
  pwdMsg.value = ''
  if (!pwdForm.value.old_password || !pwdForm.value.new_password) {
    pwdMsgType.value = 'error'
    pwdMsg.value = '请完整填写原密码与新密码'
    return
  }
  if (pwdForm.value.new_password.length < 6) {
    pwdMsgType.value = 'error'
    pwdMsg.value = '新密码长度不能少于 6 位'
    return
  }
  if (pwdForm.value.new_password !== pwdForm.value.confirm_password) {
    pwdMsgType.value = 'error'
    pwdMsg.value = '两次输入的新密码不一致'
    return
  }
  pwdSubmitting.value = true
  try {
    const res = await apiFetch('/api/auth/change-password', {
      method: 'POST',
      body: JSON.stringify({
        old_password: pwdForm.value.old_password,
        new_password: pwdForm.value.new_password,
      }),
    })
    pwdMsgType.value = 'ok'
    pwdMsg.value = res.message || '密码修改成功，已更新会话凭证'
    pwdForm.value = { old_password: '', new_password: '', confirm_password: '' }
  } catch (e: any) {
    pwdMsgType.value = 'error'
    pwdMsg.value = `改密失败 (${e.status || 'ERR'}): ${e.message}`
  } finally {
    pwdSubmitting.value = false
  }
}

async function createProject() {
  if (!newProjName.value.trim()) return
  try {
    shellError.value = ''
    const p = await apiFetch('/api/projects', {
      method: 'POST',
      body: JSON.stringify({ name: newProjName.value.trim(), description: '新建工作台项目' }),
    })
    newProjName.value = ''
    showNewProj.value = false
    const pRes = await apiFetch('/api/projects')
    projects.value = pRes.items || []
    selectedProjectId.value = p.id
    setActiveProjectId(p.id)
    jumpFlowId.value = undefined
    await loadProjectDevices(p.id)
  } catch (e: any) {
    shellError.value = `创建项目失败 (${e.status || 'ERR'}): ${e.message}`
  }
}

async function doLogin() {
  loginErr.value = ''
  loggingIn.value = true
  try {
    await apiFetch('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify(loginForm.value),
    })
    await bootstrapContext()
  } catch (e: any) {
    loginErr.value = `登录失败 (${e.status}): ${e.message}`
  } finally {
    loggingIn.value = false
  }
}

async function logout() {
  try {
    await apiFetch('/api/auth/logout', { method: 'POST' })
  } catch {
    // ignore
  }
  clearByok()
  setActiveProjectId(null)
  serverRealLlmConfigured.value = false
  shellError.value = ''
  user.value = null
  activeTab.value = 'flow'
}

onMounted(async () => {
  try {
    const health = await apiFetch('/api/health')
    serverShowDemoAccounts.value = Boolean(health?.show_demo_accounts)
  } catch {
    serverShowDemoAccounts.value = false
  }
  try {
    await bootstrapContext()
  } catch {
    // Not logged in yet
  }
})
</script>
