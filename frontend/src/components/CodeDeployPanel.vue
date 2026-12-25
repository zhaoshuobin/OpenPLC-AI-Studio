<template>
  <div class="space-y-5">
    <div
      v-if="notice"
      :class="noticeType === 'error' ? 'bg-red-50 border-red-200 text-red-800' : 'bg-emerald-50 border-emerald-200 text-emerald-800'"
      class="p-3 rounded-xl border text-xs whitespace-pre-wrap"
    >
      {{ notice }}
    </div>

    <!-- Step 1: Code Generation & AI/Human Review Gate -->
    <div class="bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="font-semibold text-slate-900 text-sm">1. MicroPython 代码生成、AST 沙箱与 AI 审查门禁</h3>
        <span class="text-[11px] text-slate-500">双门禁：流程图未锁定返 409 · 代码未审批打包返 409</span>
      </div>

      <div class="grid grid-cols-1 md:grid-cols-4 gap-3 text-xs">
        <div>
          <label class="block text-slate-500 mb-1">目标流程图</label>
          <select v-model="selectedFlowId" class="w-full border border-slate-300 rounded-lg px-2.5 py-2">
            <option v-for="f in flows" :key="f.id" :value="f.id">
              #{{ f.id }} {{ f.name }} (v{{ f.version }} · {{ f.status }})
            </option>
          </select>
        </div>
        <div>
          <label class="block text-slate-500 mb-1">模型 Provider</label>
          <select v-model="selectedProvider" @change="onProviderChange" class="w-full border border-slate-300 rounded-lg px-2.5 py-2">
            <option v-for="p in providers" :key="p.provider" :value="p.provider">
              {{ p.display_name }}
            </option>
          </select>
        </div>
        <div>
          <label class="block text-slate-500 mb-1">模型 Model</label>
          <select v-model="selectedModel" class="w-full border border-slate-300 rounded-lg px-2.5 py-2 font-mono">
            <option v-for="m in currentModels" :key="m" :value="m">{{ m }}</option>
          </select>
        </div>
        <div class="flex items-end">
          <button
            @click="generateCode"
            :disabled="generating || loading || deviceId === null"
            class="w-full py-2 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white rounded-lg font-medium transition"
          >
            {{ deviceId === null ? '当前项目无设备' : loading ? '加载中...' : generating ? '生成并 AST 审查中...' : '生成 MicroPython 代码' }}
          </button>
        </div>
      </div>

      <div v-if="isByokActive && byokState.model" class="text-[11px] text-emerald-700 bg-emerald-50 border border-emerald-200 px-3 py-1.5 rounded-lg">
        BYOK 内存模型覆盖已生效：<span class="font-mono font-semibold">{{ byokState.model }}</span>（调用真实模型将优先使用该配置）
      </div>

      <div v-if="currentFlow" class="text-xs text-slate-600 bg-slate-50 p-2.5 rounded-lg border border-slate-200 flex flex-wrap gap-4">
        <span>流程图状态：<b :class="currentFlow.status === 'confirmed' ? 'text-emerald-700' : 'text-amber-700'">{{ currentFlow.status.toUpperCase() }}</b></span>
        <span>版本：v{{ currentFlow.version }}</span>
        <span class="font-mono">snapshot_hash: {{ currentFlow.snapshot_hash || '(草稿未锁定，点击生成将触发 409 门禁拦截)' }}</span>
      </div>

      <!-- Artifact Selector (supports switching between multiple pending/approved/rejected artifacts) -->
      <div v-if="artifacts.length" class="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-slate-100 text-xs">
        <span class="font-medium text-slate-700">选择代码产物进行审查 / 打包 ({{ artifacts.length }} 份)：</span>
        <select v-model="selectedArtifactId" class="border border-slate-300 rounded-lg px-2.5 py-1.5 font-mono text-xs min-w-[280px]">
          <option v-for="a in artifacts" :key="a.id" :value="a.id">
            #{{ a.id }} · Flow#{{ a.flow_id }} v{{ a.flow_version }} · {{ a.review_status }} · {{ a.provider }}/{{ a.model }}
          </option>
        </select>
      </div>

      <!-- Artifact Selector & Multi-file Code + AI Review Panel -->
      <div v-if="activeArtifact" class="grid grid-cols-1 lg:grid-cols-12 gap-4 pt-2">
        <!-- Left: Multi-file Viewer -->
        <div class="lg:col-span-7 space-y-2">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="inline-flex p-1 bg-slate-100 rounded-lg text-xs">
              <button @click="codeTab = 'main.py'" :class="codeTab === 'main.py' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'" class="px-2.5 py-1 rounded font-mono">main.py</button>
              <button @click="codeTab = 'config.json'" :class="codeTab === 'config.json' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'" class="px-2.5 py-1 rounded font-mono">config.json</button>
              <button @click="codeTab = 'io_binding.json'" :class="codeTab === 'io_binding.json' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'" class="px-2.5 py-1 rounded font-mono">io_binding.json</button>
              <button @click="codeTab = 'notes'" :class="codeTab === 'notes' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'" class="px-2.5 py-1 rounded">设计说明</button>
            </div>
            <span class="text-[11px] text-slate-500 font-mono">
              Artifact #{{ activeArtifact.id }} · {{ activeArtifact.provider }}/{{ activeArtifact.model }}
            </span>
          </div>

          <pre v-if="codeTab === 'main.py'" class="p-3.5 bg-slate-900 text-emerald-300 rounded-xl text-xs font-mono overflow-auto max-h-96 leading-relaxed">{{ activeArtifact.main_py }}</pre>
          <pre v-else-if="codeTab === 'config.json'" class="p-3.5 bg-slate-900 text-sky-300 rounded-xl text-xs font-mono overflow-auto max-h-96">{{ JSON.stringify(activeArtifact.config, null, 2) }}</pre>
          <pre v-else-if="codeTab === 'io_binding.json'" class="p-3.5 bg-slate-900 text-amber-200 rounded-xl text-xs font-mono overflow-auto max-h-96">{{ JSON.stringify(activeArtifact.io_binding, null, 2) }}</pre>
          <div v-else class="p-4 bg-slate-50 border border-slate-200 rounded-xl text-xs text-slate-700 leading-relaxed min-h-[200px]">
            {{ activeArtifact.design_notes || '无附加设计说明' }}
          </div>
        </div>

        <!-- Right: AI Security & Logic Review Report + Approval Gate -->
        <div class="lg:col-span-5 space-y-3 text-xs">
          <!-- AI Review Report Card -->
          <div class="p-4 rounded-xl border border-slate-200 bg-slate-50 space-y-2.5">
            <div class="flex items-center justify-between">
              <span class="font-semibold text-slate-900">AI 安全与逻辑评审报告</span>
              <div class="flex items-center gap-2">
                <span
                  v-if="activeArtifact.ai_review_report?.overall_score !== undefined"
                  :class="activeArtifact.ai_review_report.overall_score >= 80 ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'"
                  class="px-2 py-0.5 rounded-full font-mono font-bold"
                >
                  {{ activeArtifact.ai_review_report.overall_score }} / 100
                </span>
                <button @click="rerunReview" :disabled="reviewing" class="px-2 py-0.5 bg-white border border-slate-300 hover:bg-slate-100 rounded text-[11px]">
                  {{ reviewing ? '评审中...' : '重新评审' }}
                </button>
              </div>
            </div>

            <div class="text-[11px] text-slate-500 font-mono">
              模式: {{ activeArtifact.ai_review_report?.reviewer_mode || 'rule_ast_mock' }} · AST 提取引脚: {{ (activeArtifact.validation_report?.ast_extracted_pins || []).join(', ') || '-' }}
            </div>

            <p class="text-slate-700 bg-white p-2.5 rounded-lg border border-slate-200">
              {{ activeArtifact.ai_review_report?.logic_alignment || '已完成 AST 安全与引脚白名单校验' }}
            </p>

            <div v-if="activeArtifact.ai_review_report?.ast_checks?.length" class="space-y-1 max-h-32 overflow-y-auto">
              <div v-for="chk in activeArtifact.ai_review_report.ast_checks" :key="chk.id" class="flex items-start gap-1.5 text-[11px]">
                <span :class="chk.passed ? 'text-emerald-600' : 'text-red-600'" class="font-bold">{{ chk.passed ? '✓' : '✕' }}</span>
                <span class="text-slate-700"><b>{{ chk.title }}</b>：{{ chk.detail }}</span>
              </div>
            </div>

            <div v-if="activeArtifact.ai_review_report?.risks?.length" class="p-2 bg-amber-50 border border-amber-200 rounded-lg space-y-1">
              <div class="font-semibold text-amber-900">风险提示：</div>
              <div v-for="(r, idx) in activeArtifact.ai_review_report.risks" :key="idx" class="text-[11px] text-amber-800">
                • [{{ r.severity }}] {{ r.title }} — {{ r.detail }}
              </div>
            </div>
          </div>

          <!-- Human Approval Gate -->
          <div class="p-4 rounded-xl border border-slate-200 bg-white space-y-2.5">
            <div class="flex items-center justify-between">
              <span class="font-semibold text-slate-900">人工审查确认门禁</span>
              <span
                :class="activeArtifact.review_status === 'approved' ? 'bg-emerald-50 text-emerald-700 border-emerald-200' : activeArtifact.review_status === 'rejected' ? 'bg-red-50 text-red-700 border-red-200' : 'bg-amber-50 text-amber-700 border-amber-200'"
                class="px-2 py-0.5 rounded-full border font-mono font-semibold text-[11px]"
              >
                {{ activeArtifact.review_status }}
              </span>
            </div>

            <div v-if="user.role === 'B' && activeArtifact.review_status === 'pending_review'" class="space-y-2">
              <input
                v-model="reviewComment"
                class="w-full border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs"
                placeholder="输入审查意见（如：引脚白名单与急停联锁复核通过）"
              />
              <div class="grid grid-cols-2 gap-2">
                <button @click="approveArtifact" class="py-2 bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg font-medium">
                  审查通过并解锁打包
                </button>
                <button @click="rejectArtifact" class="py-2 bg-red-50 hover:bg-red-100 text-red-700 border border-red-200 rounded-lg font-medium">
                  驳回产物
                </button>
              </div>
            </div>
            <div v-else-if="user.role === 'A' && activeArtifact.review_status === 'pending_review'" class="text-[11px] text-slate-500">
              当前产物处于 <code>pending_review</code>，需由管理员 (B) 独立审查批准后方可打包（直接点击打包将触发 409 拦截）。
            </div>
            <div v-else-if="activeArtifact.review_comment" class="text-[11px] text-slate-600">
              审查备注：{{ activeArtifact.review_comment }}
            </div>

            <button
              @click="createRelease"
              class="w-full py-2 bg-slate-900 hover:bg-slate-800 text-white rounded-lg font-medium transition"
            >
              生成 6 件套不可变发布包 (含 manifest SHA-256)
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- Step 2: Release Package & Simulated Deploy -->
    <div class="bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="font-semibold text-slate-900 text-sm">2. 发布包管理与模拟设备下发（逐块 CRC32 / RESUME / COMMIT ACK）</h3>
        <div class="flex flex-wrap gap-2">
          <select v-model="selectedReleaseId" class="border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs font-mono">
            <option v-for="r in releases" :key="r.id" :value="r.id">
              #{{ r.id }} {{ r.release_id }} (v{{ r.flow_version }} · {{ r.capability_version }})
            </option>
          </select>
          <button
            v-if="selectedReleaseId"
            @click="simulateDeploy(false)"
            :disabled="deviceId === null || deploying"
            class="px-3 py-1.5 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white rounded-lg text-xs font-medium"
          >
            {{ deploying ? '下发中...' : '模拟正常下发' }}
          </button>
          <button
            v-if="selectedReleaseId"
            @click="simulateDeploy(true)"
            :disabled="deviceId === null || deploying"
            class="px-3 py-1.5 bg-amber-600 hover:bg-amber-700 disabled:opacity-50 text-white rounded-lg text-xs font-medium"
          >
            {{ deploying ? '下发中...' : '模拟中断 RESUME 续传' }}
          </button>
          <button v-if="selectedReleaseId" @click="downloadPkgZip" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg text-xs font-medium">
            下载 ZIP
          </button>
        </div>
      </div>

      <div v-if="activeRelease" class="p-3.5 bg-slate-50 rounded-xl border border-slate-200 text-xs space-y-2">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <span class="font-semibold text-slate-800 font-mono">Manifest · {{ activeRelease.release_id }}</span>
          <span class="font-mono text-[11px] text-slate-500">
            Package SHA-256: {{ activeRelease.manifest?.package_sha256?.slice(0, 24) }}... ({{ activeRelease.manifest?.package_size }} B)
          </span>
        </div>
        <div class="grid grid-cols-2 md:grid-cols-5 gap-2">
          <div v-for="f in activeRelease.manifest?.files || []" :key="f.name" class="bg-white p-2 rounded-lg border border-slate-200 font-mono text-[11px]">
            <div class="font-semibold text-slate-800">{{ f.name }}</div>
            <div class="text-slate-400">{{ f.size }}B · {{ f.sha256.slice(0, 8) }}</div>
          </div>
        </div>
      </div>

      <div class="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div class="p-4 rounded-xl bg-slate-900 text-slate-100 space-y-2">
          <div class="flex justify-between items-center text-xs">
            <span class="font-semibold text-amber-300">下载状态机与分块 CRC32 事件流</span>
            <span v-if="simResult" class="px-2 py-0.5 rounded bg-emerald-600 text-white font-mono text-[11px]">
              {{ simResult.task?.status }} (attempt #{{ simResult.task?.attempt_id }})
            </span>
          </div>
          <div class="font-mono text-[11px] space-y-1 max-h-60 overflow-y-auto">
            <div v-if="!simResult" class="text-slate-400">点击上方按钮启动模拟设备桩验证完整协议闭环...</div>
            <div
              v-for="(line, i) in simResult?.timeline || []"
              :key="i"
              :class="line.includes('INTERRUPT') ? 'text-red-400' : line.includes('COMMIT') ? 'text-emerald-400 font-bold' : 'text-slate-300'"
            >
              {{ line }}
            </div>
          </div>
        </div>

        <div class="p-4 rounded-xl bg-slate-900 text-slate-100 space-y-2">
          <div class="flex flex-wrap justify-between items-center gap-2 text-xs">
            <span class="font-semibold text-sky-300">模拟设备运行日志 (环形缓冲 · 脱敏)</span>
            <div class="flex gap-1">
              <button @click="runAction('start')" :disabled="deviceId === null" class="px-2 py-0.5 bg-emerald-700 hover:bg-emerald-600 disabled:opacity-40 rounded">启动</button>
              <button @click="runAction('stop')" :disabled="deviceId === null" class="px-2 py-0.5 bg-red-700 hover:bg-red-600 disabled:opacity-40 rounded">停止</button>
              <button @click="runAction('status')" :disabled="deviceId === null" class="px-2 py-0.5 bg-slate-700 hover:bg-slate-600 disabled:opacity-40 rounded">状态</button>
              <button @click="runAction('repl')" :disabled="deviceId === null" class="px-2 py-0.5 bg-blue-700 hover:bg-blue-600 disabled:opacity-40 rounded">REPL</button>
            </div>
          </div>
          <div class="font-mono text-[11px] space-y-1 max-h-60 overflow-y-auto">
            <div v-if="runLogs.length === 0" class="text-slate-400">暂无运行日志</div>
            <div v-for="l in runLogs" :key="l.id" class="text-slate-300">
              <span class="text-slate-500">[{{ l.level }}]</span> {{ l.message }}
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted } from 'vue'
import { apiFetch } from '../api'
import { byokState, isByokActive } from '../stores/byok'

const props = defineProps<{ user: any; projectId: number; deviceId: number | null; initialFlowId?: number }>()

const notice = ref('')
const noticeType = ref<'ok' | 'error'>('ok')
const flows = ref<any[]>([])
const selectedFlowId = ref<number | null>(props.initialFlowId || null)
const providers = ref<any[]>([])
const selectedProvider = ref('')
const selectedModel = ref('')
const loading = ref(true)
const generating = ref(false)
const reviewing = ref(false)
const deploying = ref(false)
const codeTab = ref<'main.py' | 'config.json' | 'io_binding.json' | 'notes'>('main.py')
const artifacts = ref<any[]>([])
const selectedArtifactId = ref<number | null>(null)
const reviewComment = ref('')
const releases = ref<any[]>([])
const selectedReleaseId = ref<number | null>(null)
const simResult = ref<any>(null)
const runLogs = ref<any[]>([])

const currentFlow = computed(() => flows.value.find((f) => f.id === selectedFlowId.value))
const activeArtifact = computed(() => artifacts.value.find((a) => a.id === selectedArtifactId.value) || null)
const activeRelease = computed(() => releases.value.find((r) => r.id === selectedReleaseId.value))
const currentModels = computed(() => providers.value.find((p) => p.provider === selectedProvider.value)?.models || [])

function showMsg(msg: string, type: 'ok' | 'error' = 'ok') {
  notice.value = msg
  noticeType.value = type
}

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

function upsertArtifact(art: any) {
  const idx = artifacts.value.findIndex((a) => a.id === art.id)
  if (idx >= 0) artifacts.value[idx] = art
  else artifacts.value.unshift(art)
  selectedArtifactId.value = art.id
}

async function loadData() {
  loading.value = true
  try {
    const [fRes, pRes, aRes, rRes, lRes] = await Promise.all([
      apiFetch(`/api/flows?project_id=${props.projectId}`),
      apiFetch('/api/llm/providers'),
      apiFetch(`/api/code/artifacts?project_id=${props.projectId}`),
      apiFetch(`/api/releases?project_id=${props.projectId}`),
      props.deviceId !== null ? apiFetch(`/api/run-logs?device_id=${props.deviceId}`).catch(() => ({ items: [] })) : Promise.resolve({ items: [] }),
    ])
    flows.value = fRes.items || []
    if (props.initialFlowId) selectedFlowId.value = props.initialFlowId
    else if (flows.value.length && !selectedFlowId.value) selectedFlowId.value = flows.value[0].id

    providers.value = pRes.items || []
    if (providers.value.length && !selectedProvider.value) {
      syncDefaultProvider()
    }
    artifacts.value = aRes.items || []
    if (artifacts.value.length && !selectedArtifactId.value) {
      selectedArtifactId.value = artifacts.value[0].id
    }
    releases.value = rRes.items || []
    if (releases.value.length && !selectedReleaseId.value) selectedReleaseId.value = releases.value[0].id
    runLogs.value = lRes.items || []
  } catch (e: any) {
    showMsg(`加载代码与发布数据失败 (${e.status || 'ERR'}): ${e.message}`, 'error')
  } finally {
    loading.value = false
  }
}

async function generateCode() {
  if (props.deviceId === null) {
    showMsg('当前项目暂无设备，请先在管理员页面注册设备', 'error')
    return
  }
  if (!currentFlow.value) {
    showMsg('请先在「问卷与流程图」页面创建流程图', 'error')
    return
  }
  generating.value = true
  try {
    const effectiveModel = (isByokActive.value && byokState.model.trim()) || selectedModel.value
    const res = await apiFetch('/api/code/generate', {
      method: 'POST',
      attachByok: true,
      body: JSON.stringify({
        project_id: props.projectId,
        flow_id: currentFlow.value.id,
        snapshot_hash: currentFlow.value.snapshot_hash || 'UNCONFIRMED_DRAFT',
        device_id: props.deviceId,
        provider: selectedProvider.value,
        model: effectiveModel,
      }),
    })
    upsertArtifact(res)
    showMsg(`代码生成并 AST 沙箱校验通过！Artifact #${res.id} 当前处于 pending_review，请完成审查确认后打包。`)
  } catch (e: any) {
    showMsg(`HTTP ${e.status} (${e.code})：${e.message}\n[Request-ID: ${e.requestId}]`, 'error')
  } finally {
    generating.value = false
  }
}

async function rerunReview() {
  if (!activeArtifact.value) return
  reviewing.value = true
  try {
    const effectiveModel = (isByokActive.value && byokState.model.trim()) || selectedModel.value
    const res = await apiFetch(`/api/code/artifacts/${activeArtifact.value.id}/review`, {
      method: 'POST',
      attachByok: true,
      body: JSON.stringify({ provider: selectedProvider.value, model: effectiveModel }),
    })
    upsertArtifact(res)
    showMsg(`AI 安全评审已更新：综合得分 ${res.ai_review_report?.overall_score}/100`)
  } catch (e: any) {
    showMsg(`重新评审失败 (${e.status}): ${e.message}`, 'error')
  } finally {
    reviewing.value = false
  }
}

async function approveArtifact() {
  if (!activeArtifact.value) return
  try {
    const res = await apiFetch(`/api/code/artifacts/${activeArtifact.value.id}/approve`, {
      method: 'POST',
      body: JSON.stringify({ comment: reviewComment.value || '审查通过' }),
    })
    upsertArtifact(res)
    reviewComment.value = ''
    showMsg(`代码产物 #${res.id} 已审查批准，现可构建不可变 6 件套发布包！`)
  } catch (e: any) {
    showMsg(`审查批准失败 (${e.status} ${e.code}): ${e.message}`, 'error')
  }
}

async function rejectArtifact() {
  if (!activeArtifact.value) return
  try {
    const res = await apiFetch(`/api/code/artifacts/${activeArtifact.value.id}/reject`, {
      method: 'POST',
      body: JSON.stringify({ comment: reviewComment.value || '人工审查未通过' }),
    })
    upsertArtifact(res)
    reviewComment.value = ''
    showMsg(`代码产物 #${res.id} 已驳回（终态不可打包）`, 'error')
  } catch (e: any) {
    showMsg(`驳回失败 (${e.status}): ${e.message}`, 'error')
  }
}

async function createRelease() {
  if (!activeArtifact.value) return
  try {
    const res = await apiFetch('/api/releases', {
      method: 'POST',
      body: JSON.stringify({ project_id: props.projectId, code_artifact_id: activeArtifact.value.id }),
    })
    showMsg(`不可变 6 件套发布包已创建：${res.release_id}`)
    await loadData()
    selectedReleaseId.value = res.id
  } catch (e: any) {
    showMsg(`HTTP ${e.status} (${e.code})：${e.message}\n[Request-ID: ${e.requestId}]`, 'error')
  }
}

async function simulateDeploy(interrupt: boolean) {
  if (!selectedReleaseId.value || props.deviceId === null || deploying.value) return
  deploying.value = true
  try {
    const res = await apiFetch('/api/device/simulate', {
      method: 'POST',
      body: JSON.stringify({
        project_id: props.projectId,
        release_id: selectedReleaseId.value,
        device_id: props.deviceId,
        simulate_interrupt: interrupt,
      }),
    })
    simResult.value = res
    showMsg(`模拟下发完成：${res.task.status}（逐块 CRC32 + 设备端缓存 SHA-256 + COMMIT ACK）`)
    const lRes = await apiFetch(`/api/run-logs?device_id=${props.deviceId}`)
    runLogs.value = lRes.items || []
  } catch (e: any) {
    showMsg(`模拟下发失败 (${e.status}): ${e.message}`, 'error')
  } finally {
    deploying.value = false
  }
}

async function downloadPkgZip() {
  if (!selectedReleaseId.value) return
  try {
    const blob = await apiFetch<Blob>(`/api/releases/${selectedReleaseId.value}/package`)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${activeRelease.value?.release_id || 'release'}.zip`
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1500)
  } catch (e: any) {
    showMsg(`下载失败: ${e.message}`, 'error')
  }
}

async function runAction(action: string) {
  if (props.deviceId === null) return
  try {
    const res = await apiFetch('/api/runtime-actions', {
      method: 'POST',
      body: JSON.stringify({
        project_id: props.projectId,
        device_id: props.deviceId,
        action,
        payload: action === 'repl' ? 'print("Hello OpenPLC")' : '',
      }),
    })
    showMsg(`设备控制 [${action.toUpperCase()}]: ${res.result}`)
    const lRes = await apiFetch(`/api/run-logs?device_id=${props.deviceId}`)
    runLogs.value = lRes.items || []
  } catch (e: any) {
    showMsg(`执行失败: ${e.message}`, 'error')
  }
}

onMounted(loadData)
</script>
