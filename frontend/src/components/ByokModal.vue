<template>
  <div v-if="open" class="fixed inset-0 z-50 bg-slate-900/60 backdrop-blur-sm flex items-center justify-center p-4">
    <div class="bg-white rounded-2xl max-w-lg w-full border border-slate-200 shadow-2xl overflow-hidden">
      <div class="px-5 py-4 bg-slate-900 text-white flex items-center justify-between">
        <div>
          <h3 class="font-semibold text-sm">BYOK 临时大模型密钥配置（纯内存模式）</h3>
          <p class="text-[11px] text-slate-400 mt-0.5">Bring Your Own Key · 支持 DeepSeek / OpenAI / Qwen 兼容接口</p>
        </div>
        <button @click="$emit('close')" class="text-slate-400 hover:text-white text-sm px-2 py-1">✕</button>
      </div>

      <div class="p-5 space-y-4 text-sm">
        <div class="p-3 rounded-xl bg-amber-50 border border-amber-200 text-amber-900 text-xs leading-relaxed">
          <strong>安全声明：</strong>密钥仅保存在当前浏览器 JS 内存中，<strong>不写入 localStorage / sessionStorage / Cookie</strong>，刷新或退出即销毁；请求时仅通过 <code>X-LLM-API-Key</code> 透传至后端，后端绝不落盘、不入库、不写入审计日志。自定义 Base URL 仅允许公网 <code>https://</code> 地址。
        </div>

        <div class="space-y-3">
          <div>
            <label class="block text-xs font-medium text-slate-700 mb-1">API Key（必填，如 sk-...）</label>
            <input
              v-model="draft.apiKey"
              type="password"
              autocomplete="off"
              class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-blue-500"
              placeholder="sk-..."
            />
          </div>

          <div>
            <label class="block text-xs font-medium text-slate-700 mb-1">Base URL（可选，仅支持公网 https://）</label>
            <input
              v-model="draft.baseUrl"
              type="text"
              class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-blue-500"
              placeholder="留空默认使用服务端预设（如 https://api.deepseek.com/v1）"
            />
          </div>

          <div>
            <label class="block text-xs font-medium text-slate-700 mb-1">模型名称 Model（可选）</label>
            <input
              v-model="draft.model"
              type="text"
              class="w-full border border-slate-300 rounded-lg px-3 py-2 text-sm font-mono focus:outline-none focus:ring-2 focus:ring-blue-500"
              placeholder="如 deepseek-chat / gpt-4o-mini / qwen-plus"
            />
          </div>
        </div>

        <div v-if="errMsg" class="p-2.5 bg-red-50 border border-red-200 text-red-700 text-xs rounded-lg">
          {{ errMsg }}
        </div>

        <div class="flex items-center justify-between pt-2 border-t border-slate-100">
          <button
            @click="resetAll"
            class="px-3 py-2 text-xs text-red-600 hover:bg-red-50 rounded-lg font-medium"
          >
            清空内存密钥
          </button>
          <div class="flex gap-2">
            <button @click="$emit('close')" class="px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg text-xs font-medium">
              取消
            </button>
            <button @click="save" class="px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white rounded-lg text-xs font-medium">
              保存到当前内存
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { byokState, clearByok } from '../stores/byok'

const props = defineProps<{ open: boolean }>()
const emit = defineEmits<{ (e: 'close'): void }>()

const draft = reactive({ apiKey: '', baseUrl: '', model: '' })
const errMsg = ref('')

watch(
  () => props.open,
  (val) => {
    if (val) {
      draft.apiKey = byokState.apiKey
      draft.baseUrl = byokState.baseUrl
      draft.model = byokState.model
      errMsg.value = ''
    }
  }
)

function save() {
  errMsg.value = ''
  const key = draft.apiKey.trim()
  const url = draft.baseUrl.trim()
  if (url && !key) {
    errMsg.value = '安全规则：填写自定义 Base URL 时必须同时提供自己的 API Key'
    return
  }
  if (url && !url.toLowerCase().startsWith('https://')) {
    errMsg.value = '自定义 Base URL 必须使用 https:// 协议'
    return
  }
  byokState.apiKey = key
  byokState.baseUrl = url
  byokState.model = draft.model.trim()
  emit('close')
}

function resetAll() {
  clearByok()
  draft.apiKey = ''
  draft.baseUrl = ''
  draft.model = ''
  emit('close')
}
</script>
