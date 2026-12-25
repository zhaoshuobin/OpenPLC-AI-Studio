<template>
  <div class="grid grid-cols-1 lg:grid-cols-12 gap-5">
    <!-- Left Rail: Persistent Multi-Turn Sessions -->
    <div class="lg:col-span-3 bg-white p-4 rounded-xl border border-slate-200 shadow-sm flex flex-col space-y-3" style="min-height: 540px;">
      <div class="flex items-center justify-between">
        <h3 class="font-semibold text-slate-900 text-xs">会话历史 ({{ sessions.length }})</h3>
        <button @click="createNewSession" class="px-2.5 py-1 bg-blue-600 hover:bg-blue-700 text-white rounded-md text-[11px] font-medium">
          + 新建对话
        </button>
      </div>

      <div class="flex-1 space-y-1.5 overflow-y-auto">
        <div v-if="sessions.length === 0" class="text-xs text-slate-400 text-center py-8">
          发送消息将自动创建持久化会话
        </div>
        <div
          v-for="s in sessions"
          :key="s.id"
          @click="selectSession(s.id)"
          :class="activeSessionId === s.id ? 'bg-blue-50 border-blue-300 text-blue-900' : 'bg-slate-50 border-slate-200/80 text-slate-700 hover:bg-slate-100'"
          class="p-2.5 rounded-lg border cursor-pointer flex items-center justify-between gap-2 text-xs transition"
        >
          <div class="truncate font-medium">{{ s.title }}</div>
          <button
            @click.stop="deleteSession(s.id)"
            class="text-slate-400 hover:text-red-600 text-[11px] shrink-0"
            title="删除会话"
          >
            ✕
          </button>
        </div>
      </div>
    </div>

    <!-- Right Main: Multi-Turn Conversation & Hybrid RAG Citations -->
    <div class="lg:col-span-9 bg-white p-5 rounded-xl border border-slate-200 shadow-sm flex flex-col space-y-3" style="min-height: 540px;">
      <div class="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-slate-100">
        <div>
          <h3 class="font-semibold text-slate-900 text-sm">多轮 AI 工程助手</h3>
          <p class="text-[11px] text-slate-500">支持持久化多轮追问（最近 8 轮上下文）+ 混合 RAG 引用召回</p>
        </div>
        <div class="flex items-center gap-2 text-xs">
          <select v-model="selectedProvider" @change="onProviderChange" class="border border-slate-300 rounded-lg px-2.5 py-1.5">
            <option v-for="p in providers" :key="p.provider" :value="p.provider">{{ p.display_name }}</option>
          </select>
          <select v-model="selectedModel" class="border border-slate-300 rounded-lg px-2.5 py-1.5 font-mono">
            <option v-for="m in currentModels" :key="m" :value="m">{{ m }}</option>
          </select>
        </div>
      </div>

      <div v-if="isByokActive && byokState.model" class="text-[11px] text-emerald-700 bg-emerald-50 border border-emerald-200 px-3 py-1.5 rounded-lg">
        BYOK 内存模型覆盖已生效：<span class="font-mono font-semibold">{{ byokState.model }}</span>（发送消息将优先使用该配置）
      </div>

      <div v-if="notice" class="p-2.5 bg-red-50 border border-red-200 text-red-700 text-xs rounded-lg">
        {{ notice }}
      </div>

      <div ref="chatListEl" class="flex-1 bg-slate-50 border border-slate-200/80 rounded-xl p-4 space-y-3.5 overflow-y-auto" style="max-height: 440px;">
        <div v-if="messages.length === 0" class="text-xs text-slate-400 text-center py-16">
          输入硬件接线、安全联锁或工艺控制问题（例如：“反应釜温控急停和 GPIO12 继电器如何设计？”）
        </div>
        <div v-for="(m, idx) in messages" :key="idx" class="space-y-1.5">
          <div
            :class="m.role === 'user' ? 'bg-blue-600 text-white ml-12' : 'bg-white border border-slate-200 text-slate-800 mr-8'"
            class="p-3 rounded-xl text-xs whitespace-pre-wrap leading-relaxed shadow-xs"
          >
            <div class="font-semibold mb-1 opacity-75 flex items-center justify-between">
              <span>{{ m.role === 'user' ? '我' : `Agent (${m.provider || 'mock'} / ${m.model || '-'})` }}</span>
              <span v-if="m.execution_mode" class="font-mono text-[10px]">{{ m.execution_mode }}</span>
            </div>
            {{ m.content }}
          </div>
          <div v-if="m.citations?.length" class="mr-8 bg-blue-50/60 border border-blue-200/80 rounded-lg p-2.5 text-[11px] space-y-1">
            <div class="font-semibold text-blue-900">混合 RAG 引用来源 ({{ m.citations.length }})：</div>
            <div v-for="c in m.citations" :key="c.id" class="text-slate-700">
              • [{{ c.scope }}] <b>{{ c.title }}</b> ({{ c.version }}) — {{ c.snippet }}
            </div>
          </div>
        </div>
      </div>

      <div class="flex gap-2 pt-1">
        <input
          v-model="chatInput"
          @keyup.enter="sendChat"
          class="flex-1 border border-slate-300 rounded-lg px-3.5 py-2.5 text-xs focus:outline-none focus:ring-2 focus:ring-blue-500"
          placeholder="输入工程问题，按 Enter 发送（同一会话自动保留多轮上下文）..."
        />
        <button
          @click="sendChat"
          :disabled="sending"
          class="px-5 py-2.5 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white rounded-lg text-xs font-semibold transition"
        >
          {{ sending ? '思考中...' : '发送' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, nextTick, onMounted } from 'vue'
import { apiFetch } from '../api'
import { byokState, isByokActive } from '../stores/byok'

const props = defineProps<{ projectId: number; deviceId: number | null }>()

const notice = ref('')
const providers = ref<any[]>([])
const selectedProvider = ref('')
const selectedModel = ref('')
const sessions = ref<any[]>([])
const activeSessionId = ref<number | null>(null)
const messages = ref<any[]>([])
const chatInput = ref('')
const sending = ref(false)
const chatListEl = ref<HTMLElement | null>(null)

async function scrollToBottom() {
  await nextTick()
  if (chatListEl.value) {
    chatListEl.value.scrollTop = chatListEl.value.scrollHeight
  }
}

const currentModels = computed(() => providers.value.find((p) => p.provider === selectedProvider.value)?.models || [])

function onProviderChange() {
  const p = providers.value.find((x) => x.provider === selectedProvider.value)
  if (p) selectedModel.value = p.default_model
}

function syncDefaultProvider() {
  const realProv = providers.value.find((p) => p.type === 'openai_compatible')
  const mockProv = providers.value.find((p) => p.type === 'mock') || providers.value[providers.value.length - 1]
  if (realProv && (isByokActive.value || realProv.configured)) {
    selectedProvider.value = realProv.provider
  } else if (mockProv) {
    selectedProvider.value = mockProv.provider
  }
  onProviderChange()
}

watch(isByokActive, () => {
  if (providers.value.length) syncDefaultProvider()
})

async function loadProviders() {
  try {
    const res = await apiFetch('/api/llm/providers')
    providers.value = res.items || []
    if (providers.value.length && !selectedProvider.value) {
      syncDefaultProvider()
    }
  } catch (e: any) {
    notice.value = `加载模型列表失败 (${e.status || 'ERR'}): ${e.message}`
  }
}

async function loadSessions() {
  try {
    const res = await apiFetch(`/api/agent/sessions?project_id=${props.projectId}`)
    sessions.value = res.items || []
    if (sessions.value.length && !activeSessionId.value) {
      await selectSession(sessions.value[0].id)
    }
  } catch (e: any) {
    notice.value = `加载会话列表失败 (${e.status || 'ERR'}): ${e.message}`
  }
}

async function selectSession(sid: number) {
  try {
    notice.value = ''
    activeSessionId.value = sid
    const res = await apiFetch(`/api/agent/sessions/${sid}/messages`)
    messages.value = res.items || []
    await scrollToBottom()
  } catch (e: any) {
    notice.value = `加载会话消息失败 (${e.status || 'ERR'}): ${e.message}`
  }
}

async function createNewSession() {
  try {
    notice.value = ''
    const s = await apiFetch('/api/agent/sessions', {
      method: 'POST',
      body: JSON.stringify({ project_id: props.projectId, device_id: props.deviceId ?? 0, title: '新工程对话' }),
    })
    await loadSessions()
    await selectSession(s.id)
  } catch (e: any) {
    notice.value = `新建会话失败 (${e.status || 'ERR'}): ${e.message}`
  }
}

async function deleteSession(sid: number) {
  try {
    notice.value = ''
    await apiFetch(`/api/agent/sessions/${sid}`, { method: 'DELETE' })
    if (activeSessionId.value === sid) {
      activeSessionId.value = null
      messages.value = []
    }
    await loadSessions()
  } catch (e: any) {
    notice.value = `删除会话失败 (${e.status || 'ERR'}): ${e.message}`
  }
}

async function sendChat() {
  if (!chatInput.value.trim() || sending.value) return
  const text = chatInput.value.trim()
  chatInput.value = ''
  notice.value = ''
  messages.value.push({ role: 'user', content: text })
  await scrollToBottom()
  sending.value = true
  try {
    const effectiveModel = (isByokActive.value && byokState.model.trim()) || selectedModel.value
    const res = await apiFetch('/api/agent/chat', {
      method: 'POST',
      attachByok: true,
      body: JSON.stringify({
        project_id: props.projectId,
        device_id: props.deviceId ?? 0,
        session_id: activeSessionId.value,
        message: text,
        provider: selectedProvider.value,
        model: effectiveModel,
      }),
    })
    activeSessionId.value = res.session_id
    messages.value.push({
      role: 'assistant',
      content: res.reply,
      provider: res.provider,
      model: res.model,
      execution_mode: res.execution_mode,
      citations: res.citations,
    })
    await scrollToBottom()
    await loadSessions()
  } catch (e: any) {
    // Rollback optimistic user bubble and restore draft input on send failure
    messages.value.pop()
    chatInput.value = text
    notice.value = `调用失败 (HTTP ${e.status} ${e.code}): ${e.message}`
  } finally {
    sending.value = false
  }
}

onMounted(async () => {
  await loadProviders()
  await loadSessions()
})
</script>
