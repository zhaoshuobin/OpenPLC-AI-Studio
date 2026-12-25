<template>
  <div class="space-y-5">
    <div
      v-if="notice"
      :class="noticeType === 'error' ? 'bg-red-50 border-red-200 text-red-800' : 'bg-emerald-50 border-emerald-200 text-emerald-800'"
      class="p-3 rounded-xl border text-xs whitespace-pre-wrap"
    >
      {{ notice }}
    </div>

    <!-- Section 1: Questionnaire Template & Dynamic Form -->
    <div class="bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2.5">
          <h3 class="font-semibold text-slate-900 text-sm">1. 硬件需求问卷模板</h3>
          <select v-model="selectedTplId" @change="onSelectTemplate" class="border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs">
            <option v-for="t in templates" :key="t.id" :value="t.id">
              #{{ t.id }} {{ t.name }} (v{{ t.current_version }})
            </option>
          </select>
        </div>
        <div class="inline-flex p-1 bg-slate-100 rounded-lg text-xs">
          <button @click="tplMode = 'fill'" :class="tplMode === 'fill' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'" class="px-3 py-1 rounded-md font-medium">填写问卷</button>
          <button @click="tplMode = 'edit'" :class="tplMode === 'edit' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'" class="px-3 py-1 rounded-md font-medium">可视化编辑</button>
          <button @click="tplMode = 'upload'" :class="tplMode === 'upload' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'" class="px-3 py-1 rounded-md font-medium">上传 JSON/YAML</button>
        </div>
      </div>

      <!-- Fill Mode -->
      <div v-if="tplMode === 'fill' && currentSchema" class="space-y-3">
        <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
          <div v-for="q in currentSchema.questions" :key="q.id" class="p-3 bg-slate-50 rounded-lg border border-slate-200/80">
            <label class="block text-xs font-medium text-slate-700 mb-1.5">
              {{ q.label }} <span class="text-slate-400 font-mono">({{ q.type }})</span>
            </label>
            <div v-if="q.type === 'radio'" class="space-y-1">
              <label v-for="opt in q.options" :key="opt" class="flex items-center gap-2 text-xs text-slate-700">
                <input type="radio" :name="q.id" :value="opt" v-model="answers[q.id]" /> {{ opt }}
              </label>
            </div>
            <div v-else-if="q.type === 'checkbox'" class="flex flex-wrap gap-3">
              <label v-for="opt in q.options" :key="opt" class="flex items-center gap-1.5 text-xs text-slate-700">
                <input type="checkbox" :value="opt" v-model="answers[q.id]" /> {{ opt }}
              </label>
            </div>
            <input v-else-if="q.type === 'number'" type="number" v-model.number="answers[q.id]" class="w-full border border-slate-300 rounded-md px-2.5 py-1.5 text-xs bg-white font-mono" />
            <input v-else type="text" v-model="answers[q.id]" class="w-full border border-slate-300 rounded-md px-2.5 py-1.5 text-xs bg-white" />
          </div>
        </div>
        <div class="flex flex-wrap items-center gap-2.5 pt-1">
          <input v-model="newFlowName" class="border border-slate-300 rounded-lg px-3 py-2 text-xs w-64" placeholder="输入流程图名称" />
          <button
            @click="submitAndGenerateFlow"
            :disabled="deviceId === null"
            class="px-4 py-2 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white text-xs rounded-lg font-medium"
          >
            {{ deviceId === null ? '当前项目无设备（请先注册设备）' : '提交问卷并动态生成流程图草案' }}
          </button>
        </div>
      </div>

      <!-- Visual Editor -->
      <div v-if="tplMode === 'edit' && editSchema" class="space-y-3">
        <div
          v-if="!canEditCurrentTemplate"
          class="p-2.5 bg-amber-50 border border-amber-200 text-amber-800 rounded-lg text-xs"
        >
          只读提示：当前问卷模板由管理员或其他用户创建，当前角色仅可查看结构，不可保存覆盖（可切换至「上传 JSON/YAML」创建属于自己的新模板）。
        </div>
        <div class="flex items-center gap-2">
          <input v-model="editSchema.title" :disabled="!canEditCurrentTemplate" class="flex-1 border border-slate-300 rounded-lg px-3 py-1.5 text-xs font-medium disabled:bg-slate-100" placeholder="问卷标题" />
          <button @click="addQuestion" :disabled="!canEditCurrentTemplate" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 disabled:opacity-50 text-slate-800 rounded-lg text-xs">+ 新增题目</button>
          <button @click="saveEditedTemplate" :disabled="!canEditCurrentTemplate" class="px-3.5 py-1.5 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white rounded-lg text-xs font-medium">保存为新版本</button>
        </div>
        <div class="space-y-2 max-h-64 overflow-y-auto">
          <div v-for="(q, idx) in editSchema.questions" :key="idx" class="p-2.5 border border-slate-200 rounded-lg bg-slate-50 grid grid-cols-12 gap-2 items-center text-xs">
            <input v-model="q.id" class="col-span-2 border border-slate-300 rounded px-2 py-1 bg-white font-mono" placeholder="id" />
            <input v-model="q.label" class="col-span-4 border border-slate-300 rounded px-2 py-1 bg-white" placeholder="题目标签" />
            <select v-model="q.type" class="col-span-2 border border-slate-300 rounded px-2 py-1 bg-white">
              <option value="radio">单选(radio)</option>
              <option value="checkbox">多选(checkbox)</option>
              <option value="text">文本(text)</option>
              <option value="number">数字(number)</option>
            </select>
            <input
              v-if="q.type === 'radio' || q.type === 'checkbox'"
              :value="(q.options || []).join(',')"
              @input="q.options = ($event.target as HTMLInputElement).value.split(',').map((s: string) => s.trim()).filter(Boolean)"
              class="col-span-2 border border-slate-300 rounded px-2 py-1 bg-white"
              placeholder="选项逗号分隔"
            />
            <span v-else class="col-span-2 text-slate-400">无需选项</span>
            <div class="col-span-2 flex gap-1 justify-end">
              <button @click="moveQuestion(idx, -1)" class="px-1.5 py-1 bg-white border border-slate-200 rounded">↑</button>
              <button @click="moveQuestion(idx, 1)" class="px-1.5 py-1 bg-white border border-slate-200 rounded">↓</button>
              <button @click="editSchema.questions.splice(idx, 1)" class="px-1.5 py-1 bg-red-50 text-red-600 border border-red-200 rounded">删</button>
            </div>
          </div>
        </div>
      </div>

      <!-- Upload JSON/YAML -->
      <div v-if="tplMode === 'upload'" class="space-y-2.5">
        <div class="flex flex-wrap gap-2 items-center">
          <select v-model="uploadFormat" class="border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs">
            <option value="yaml">YAML</option>
            <option value="json">JSON</option>
          </select>
          <button @click="fillBadTemplate" class="px-3 py-1.5 bg-amber-50 text-amber-800 border border-amber-200 rounded-lg text-xs font-medium">
            填入错误模板 (验证 422)
          </button>
          <button @click="fillGoodYamlTemplate" class="px-3 py-1.5 bg-slate-100 text-slate-800 rounded-lg text-xs font-medium">
            填入标准 5 题 YAML
          </button>
        </div>
        <textarea v-model="uploadRaw" rows="7" class="w-full border border-slate-300 rounded-lg p-2.5 text-xs font-mono" placeholder="粘贴 JSON 或 YAML 问卷模板..."></textarea>
        <button @click="uploadTemplate" class="px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white rounded-lg text-xs font-medium">上传并校验 Schema</button>
      </div>
    </div>

    <!-- Section 2: Flowchart Editor + Confirmation Gate -->
    <div class="bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-3.5">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex flex-wrap items-center gap-2.5">
          <h3 class="font-semibold text-slate-900 text-sm">2. 可视化控制流程图与确认门禁</h3>
          <select v-model="selectedFlowId" @change="loadFlowDetail" class="border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs">
            <option v-for="f in flows" :key="f.id" :value="f.id">
              #{{ f.id }} {{ f.name }} (v{{ f.version }} · {{ f.status }})
            </option>
          </select>
          <span
            v-if="activeFlow"
            :class="activeFlow.status === 'confirmed' ? 'bg-emerald-50 text-emerald-700 border-emerald-200' : 'bg-amber-50 text-amber-700 border-amber-200'"
            class="px-2.5 py-0.5 rounded-full text-[11px] font-semibold border"
          >
            {{ activeFlow.status === 'confirmed' ? '已确认锁定 (CONFIRMED)' : '草稿可编辑 (DRAFT)' }}
          </span>
        </div>

        <div v-if="activeFlow" class="flex flex-wrap gap-2">
          <button @click="addNode" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg text-xs font-medium">+ 添加节点</button>
          <button @click="saveLayout" class="px-3 py-1.5 bg-slate-900 hover:bg-slate-800 text-white rounded-lg text-xs font-medium">
            保存布局{{ activeFlow.status === 'confirmed' ? ' (回退 draft)' : '' }}
          </button>
          <button
            @click="confirmFlow"
            :disabled="activeFlow.status === 'confirmed'"
            class="px-3.5 py-1.5 bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white rounded-lg text-xs font-semibold"
          >
            确认并锁定流程图
          </button>
          <button @click="$emit('go-code', activeFlow)" class="px-3.5 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded-lg text-xs font-medium">
            前往代码审查与下发 →
          </button>
        </div>
      </div>

      <!-- Snapshot Lock Banner -->
      <div v-if="activeFlow && activeFlow.status === 'confirmed'" class="p-3 bg-emerald-50 border border-emerald-200 rounded-lg text-xs text-emerald-900 flex flex-wrap gap-4">
        <span><strong>确认人：</strong>{{ activeFlow.confirmed_by }}</span>
        <span><strong>版本：</strong>v{{ activeFlow.version }}</span>
        <span><strong>确认时间：</strong>{{ (activeFlow.confirmed_at || '').slice(0, 19) }}</span>
        <span class="font-mono"><strong>snapshot_hash：</strong>{{ activeFlow.snapshot_hash }}</span>
      </div>

      <div v-if="activeFlow" class="grid grid-cols-1 lg:grid-cols-12 gap-4">
        <!-- Vue Flow Canvas (tip bar outside canvas to avoid pointer obstruction) -->
        <div class="lg:col-span-8 space-y-1.5">
          <div class="bg-slate-100 px-3 py-1.5 rounded-lg border border-slate-200 text-[11px] text-slate-600">
            操作提示：直接拖拽节点调整坐标 · 按住 <b>Shift + 框选</b> 多节点批量圈改 · 拖拽节点手柄新增连线
          </div>
          <div class="border border-slate-200 rounded-xl overflow-hidden bg-slate-50" style="height: 460px;">
            <VueFlow
              v-model:nodes="vfNodes"
              v-model:edges="vfEdges"
              :selection-key-code="'Shift'"
              :multi-selection-key-code="'Shift'"
              @node-click="onNodeClick"
              @node-drag-stop="onNodeDragStop"
              @nodes-change="onNodesChange"
              @edge-click="onEdgeClick"
              @connect="onConnect"
              fit-view-on-init
            >
              <Background pattern-color="#cbd5e1" :gap="18" />
              <Controls />
            </VueFlow>
          </div>
        </div>

        <!-- Right Inspector -->
        <div class="lg:col-span-4 space-y-3">
          <div class="inline-flex p-1 bg-slate-100 rounded-lg text-xs w-full">
            <button @click="rightTab = 'inspector'" :class="rightTab === 'inspector' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'" class="flex-1 py-1 rounded-md font-medium">属性编辑</button>
            <button @click="rightTab = 'bulk'" :class="rightTab === 'bulk' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'" class="flex-1 py-1 rounded-md font-medium">批量圈改 ({{ selectedNodeIds.length }})</button>
            <button @click="rightTab = 'mermaid'; renderMermaid()" :class="rightTab === 'mermaid' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'" class="flex-1 py-1 rounded-md font-medium">Mermaid</button>
          </div>

          <!-- Single Node / Edge Inspector -->
          <div v-if="rightTab === 'inspector'" class="space-y-3 text-xs">
            <div v-if="selectedNode" class="p-3.5 border border-slate-200 rounded-xl bg-slate-50 space-y-2.5">
              <div class="flex justify-between items-center">
                <span class="font-semibold text-slate-900 font-mono">节点: {{ selectedNode.id }}</span>
                <button @click="deleteSelectedNode" class="text-red-600 hover:underline">删除节点</button>
              </div>
              <div>
                <label class="text-slate-500">名称 (label)</label>
                <input v-model="selectedNode.label" class="w-full border border-slate-300 rounded px-2 py-1 bg-white mt-0.5" />
              </div>
              <div class="grid grid-cols-2 gap-2">
                <div>
                  <label class="text-slate-500">板卡</label>
                  <input v-model="selectedNode.data.board" class="w-full border border-slate-300 rounded px-2 py-1 bg-white mt-0.5 font-mono" />
                </div>
                <div>
                  <label class="text-slate-500">引脚</label>
                  <input v-model="selectedNode.data.pin" class="w-full border border-slate-300 rounded px-2 py-1 bg-white mt-0.5 font-mono" />
                </div>
                <div>
                  <label class="text-slate-500">外设</label>
                  <input v-model="selectedNode.data.peripheral" class="w-full border border-slate-300 rounded px-2 py-1 bg-white mt-0.5" />
                </div>
                <div>
                  <label class="text-slate-500">采样周期 (ms)</label>
                  <input type="number" v-model.number="selectedNode.data.sampling_ms" class="w-full border border-slate-300 rounded px-2 py-1 bg-white mt-0.5 font-mono" />
                </div>
              </div>
              <div>
                <label class="text-slate-500">异常保护策略</label>
                <input v-model="selectedNode.data.exception_policy" class="w-full border border-slate-300 rounded px-2 py-1 bg-white mt-0.5" />
              </div>
              <div class="text-[11px] text-slate-400 font-mono">
                坐标: ({{ Math.round(selectedNode.position.x) }}, {{ Math.round(selectedNode.position.y) }})
              </div>
            </div>

            <div v-else-if="selectedEdge" class="p-3.5 border border-slate-200 rounded-xl bg-slate-50 space-y-2.5">
              <div class="flex justify-between items-center">
                <span class="font-semibold text-slate-900 font-mono">{{ selectedEdge.source }} → {{ selectedEdge.target }}</span>
                <button @click="deleteSelectedEdge" class="text-red-600 hover:underline">删除连线</button>
              </div>
              <div>
                <label class="text-slate-500">条件标签</label>
                <input v-model="selectedEdge.label" class="w-full border border-slate-300 rounded px-2 py-1 bg-white mt-0.5" />
              </div>
            </div>

            <div v-else class="text-slate-400 py-12 text-center border border-dashed border-slate-200 rounded-xl">
              点击画布中的节点或连线进行内联编辑
            </div>
          </div>

          <!-- Bulk Edit -->
          <div v-if="rightTab === 'bulk'" class="p-3.5 border border-slate-200 rounded-xl bg-slate-50 space-y-2.5 text-xs">
            <div class="font-semibold text-slate-800">批量圈改选中节点</div>
            <div class="flex flex-wrap gap-1.5 max-h-28 overflow-y-auto">
              <label v-for="n in vfNodes" :key="n.id" class="px-2 py-1 bg-white border border-slate-200 rounded-md flex items-center gap-1">
                <input type="checkbox" :value="n.id" v-model="selectedNodeIds" /> {{ n.label }}
              </label>
            </div>
            <div class="grid grid-cols-2 gap-2">
              <input v-model="bulkForm.board" class="border border-slate-300 rounded px-2 py-1.5 bg-white font-mono" placeholder="统一板卡" />
              <input v-model.number="bulkForm.sampling_ms" type="number" class="border border-slate-300 rounded px-2 py-1.5 bg-white font-mono" placeholder="采样周期(ms)" />
            </div>
            <input v-model="bulkForm.exception_policy" class="w-full border border-slate-300 rounded px-2 py-1.5 bg-white" placeholder="统一异常保护策略" />
            <button @click="submitBulkEdit" class="w-full py-2 bg-blue-600 hover:bg-blue-700 text-white rounded-lg font-medium">
              应用批量圈改 (bulk-edit)
            </button>
          </div>

          <!-- Mermaid Preview -->
          <div v-if="rightTab === 'mermaid'" class="space-y-2 text-xs">
            <div ref="mermaidBox" class="p-3 bg-white border border-slate-200 rounded-xl overflow-auto max-h-64"></div>
            <pre class="p-2.5 bg-slate-900 text-slate-200 rounded-xl font-mono text-[11px] overflow-auto max-h-40">{{ activeFlow.mermaid }}</pre>
          </div>
        </div>
      </div>

      <div v-else class="text-xs text-slate-400 py-10 text-center border border-dashed border-slate-200 rounded-xl">
        当前项目暂无流程图，请在上方填写问卷并生成草案
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, nextTick, onMounted } from 'vue'
import { VueFlow, useVueFlow } from '@vue-flow/core'
import { Background } from '@vue-flow/background'
import { Controls } from '@vue-flow/controls'
import mermaid from 'mermaid'
import { apiFetch } from '../api'

mermaid.initialize({ startOnLoad: false, theme: 'default', securityLevel: 'strict' })

const props = defineProps<{ user: any; projectId: number; deviceId: number | null }>()
defineEmits<{ (e: 'go-code', flow: any): void }>()

const { getSelectedNodes } = useVueFlow()

const notice = ref('')
const noticeType = ref<'ok' | 'error'>('ok')

const templates = ref<any[]>([])
const selectedTplId = ref<number | null>(null)
const tplMode = ref<'fill' | 'edit' | 'upload'>('fill')
const answers = ref<Record<string, any>>({})
const newFlowName = ref('产线温控 PLC 控制流程图')
const editSchema = ref<any>(null)
const uploadFormat = ref<'yaml' | 'json'>('yaml')
const uploadRaw = ref('')

const flows = ref<any[]>([])
const selectedFlowId = ref<number | null>(null)
const activeFlow = ref<any>(null)
const vfNodes = ref<any[]>([])
const vfEdges = ref<any[]>([])
const selectedNode = ref<any>(null)
const selectedEdge = ref<any>(null)
const selectedNodeIds = ref<string[]>([])
const rightTab = ref<'inspector' | 'bulk' | 'mermaid'>('inspector')
const bulkForm = ref<{ board: string; sampling_ms: number | null; exception_policy: string }>({
  board: '',
  sampling_ms: null,
  exception_policy: '',
})
const mermaidBox = ref<HTMLElement | null>(null)

const currentTpl = computed(() => templates.value.find((t) => t.id === selectedTplId.value))
const currentSchema = computed(() => currentTpl.value?.schema || null)
const canEditCurrentTemplate = computed(
  () => props.user?.role === 'B' || (currentTpl.value && currentTpl.value.created_by === props.user?.id)
)

function showMsg(msg: string, type: 'ok' | 'error' = 'ok') {
  notice.value = msg
  noticeType.value = type
}

function initAnswersFromSchema(schema: any) {
  const next: Record<string, any> = {}
  for (const q of schema?.questions || []) {
    if (q.type === 'checkbox') {
      if (Array.isArray(q.default)) next[q.id] = [...q.default]
      else if (q.default !== undefined && q.default !== null && q.default !== '') next[q.id] = [String(q.default)]
      else next[q.id] = []
    } else if (q.default !== undefined) {
      next[q.id] = q.default
    } else if (q.type === 'number') {
      next[q.id] = 1000
    } else {
      next[q.id] = ''
    }
  }
  answers.value = next
  editSchema.value = JSON.parse(JSON.stringify(schema))
}

function onSelectTemplate() {
  if (currentSchema.value) initAnswersFromSchema(currentSchema.value)
}

async function loadTemplates() {
  try {
    const res = await apiFetch(`/api/questionnaires/templates?project_id=${props.projectId}`)
    templates.value = res.items || []
    if (templates.value.length && !selectedTplId.value) {
      selectedTplId.value = templates.value[0].id
    }
    onSelectTemplate()
  } catch (e: any) {
    showMsg(`加载问卷模板失败 (${e.status || 'ERR'}): ${e.message}`, 'error')
  }
}

function addQuestion() {
  if (!editSchema.value) return
  const idx = editSchema.value.questions.length + 1
  editSchema.value.questions.push({ id: `q_custom_${idx}`, label: `新增参数 ${idx}`, type: 'text', required: false, default: '' })
}

function moveQuestion(idx: number, delta: number) {
  const list = editSchema.value?.questions || []
  const tgt = idx + delta
  if (tgt < 0 || tgt >= list.length) return
  const [item] = list.splice(idx, 1)
  list.splice(tgt, 0, item)
}

async function saveEditedTemplate() {
  if (!selectedTplId.value || !editSchema.value) return
  try {
    const res = await apiFetch(`/api/questionnaires/templates/${selectedTplId.value}`, {
      method: 'PATCH',
      body: JSON.stringify({ template_schema: editSchema.value }),
    })
    showMsg(`模板已保存为新版本 v${res.current_version}`)
    await loadTemplates()
  } catch (e: any) {
    showMsg(`保存失败 (${e.status}): ${e.message}`, 'error')
  }
}

function fillBadTemplate() {
  uploadFormat.value = 'yaml'
  uploadRaw.value = `title: "错误示例模板"\nquestions:\n  - id: q1\n    label: "非法题型"\n    type: unknown_type\n`
}

function fillGoodYamlTemplate() {
  uploadFormat.value = 'yaml'
  uploadRaw.value = `title: "工业排风与温控采集问卷"\nquestions:\n  - id: board_type\n    label: "目标板卡"\n    type: radio\n    options: ["AI-PLC-S3-V2", "AI-PLC-C3-Mini"]\n    default: "AI-PLC-S3-V2"\n  - id: peripherals\n    label: "接入外设"\n    type: checkbox\n    options: ["NTC温度传感器(ADC)", "加热继电器(DO)", "散热风扇(PWM)", "急停按钮(DI)"]\n    default: ["NTC温度传感器(ADC)", "加热继电器(DO)", "散热风扇(PWM)", "急停按钮(DI)"]\n  - id: pin_mapping\n    label: "引脚映射"\n    type: text\n    default: "ADC=GPIO2, HEATER=GPIO13, ESTOP=GPIO5, FAN=GPIO17"\n  - id: sampling_ms\n    label: "采样周期(ms)"\n    type: number\n    default: 500\n  - id: control_target\n    label: "控制目标"\n    type: text\n    default: "低于 35°C 启动加热，高于 65°C 启动风扇散热"\n`
}

async function uploadTemplate() {
  try {
    const res = await apiFetch('/api/questionnaires/templates', {
      method: 'POST',
      body: JSON.stringify({ project_id: props.projectId, format: uploadFormat.value, raw_content: uploadRaw.value }),
    })
    showMsg(`模板上传并 Schema 校验通过：#${res.id} ${res.name} (v${res.current_version})`)
    await loadTemplates()
    selectedTplId.value = res.id
    onSelectTemplate()
    tplMode.value = 'fill'
  } catch (e: any) {
    showMsg(`Schema 校验失败 (${e.status} ${e.code}): ${e.message}`, 'error')
  }
}

async function submitAndGenerateFlow() {
  if (!selectedTplId.value) return
  if (props.deviceId === null) {
    showMsg('当前项目尚未注册设备，请先在管理员页面注册设备后再生成流程图', 'error')
    return
  }
  try {
    const ans = await apiFetch(`/api/questionnaires/${selectedTplId.value}/answers`, {
      method: 'POST',
      body: JSON.stringify({ project_id: props.projectId, answers: answers.value }),
    })
    const flow = await apiFetch('/api/flows', {
      method: 'POST',
      body: JSON.stringify({
        project_id: props.projectId,
        device_id: props.deviceId,
        answer_id: ans.id,
        name: newFlowName.value.trim() || 'PLC 控制流程图',
      }),
    })
    showMsg(`已动态生成流程图草案 #${flow.id} (${flow.name})`)
    await loadFlows(flow.id)
  } catch (e: any) {
    showMsg(`生成流程图失败 (${e.status}): ${e.message}`, 'error')
  }
}

function hydrateVueFlow(flow: any) {
  activeFlow.value = flow
  vfNodes.value = (flow.nodes || []).map((n: any) => ({
    id: n.id,
    type: n.type === 'input' ? 'input' : n.type === 'output' ? 'output' : 'default',
    label: n.label,
    position: { x: n.position?.x ?? 100, y: n.position?.y ?? 100 },
    data: { ...(n.data || {}), origType: n.type },
  }))
  vfEdges.value = (flow.edges || []).map((e: any) => ({
    id: e.id || `${e.source}-${e.target}`,
    source: e.source,
    target: e.target,
    label: e.label || '',
    animated: true,
  }))
  selectedNode.value = null
  selectedEdge.value = null
}

async function loadFlows(pickId?: number) {
  try {
    const res = await apiFetch(`/api/flows?project_id=${props.projectId}`)
    flows.value = res.items || []
    if (pickId) selectedFlowId.value = pickId
    else if (flows.value.length && !selectedFlowId.value) selectedFlowId.value = flows.value[0].id
    if (selectedFlowId.value) await loadFlowDetail()
    else activeFlow.value = null
  } catch (e: any) {
    showMsg(`加载流程图列表失败 (${e.status || 'ERR'}): ${e.message}`, 'error')
  }
}

async function loadFlowDetail() {
  if (!selectedFlowId.value) return
  try {
    const f = await apiFetch(`/api/flows/${selectedFlowId.value}`)
    hydrateVueFlow(f)
    if (rightTab.value === 'mermaid') await renderMermaid()
  } catch (e: any) {
    showMsg(`加载流程图详情失败 (${e.status || 'ERR'}): ${e.message}`, 'error')
  }
}

function onNodesChange(changes: any[]) {
  if (changes.some((c) => c.type === 'select')) {
    nextTick(() => {
      const selected = getSelectedNodes.value.map((n: any) => n.id)
      selectedNodeIds.value = selected
    })
  }
}

function onNodeClick(evt: any) {
  selectedEdge.value = null
  selectedNode.value = vfNodes.value.find((n) => n.id === evt.node.id) || null
}

function onNodeDragStop(evt: any) {
  const target = vfNodes.value.find((n) => n.id === evt.node.id)
  if (target) {
    target.position = { x: Math.round(evt.node.position.x), y: Math.round(evt.node.position.y) }
  }
}

function onEdgeClick(evt: any) {
  selectedNode.value = null
  selectedEdge.value = vfEdges.value.find((e) => e.id === evt.edge.id) || null
}

function onConnect(params: any) {
  vfEdges.value.push({
    id: `e_${Date.now()}`,
    source: params.source,
    target: params.target,
    label: '条件分支',
    animated: true,
  })
}

function addNode() {
  let maxSuffix = 0
  const existingIds = new Set(vfNodes.value.map((n) => n.id))
  for (const n of vfNodes.value) {
    const m = /^n_custom_(\d+)$/.exec(String(n.id || ''))
    if (m) maxSuffix = Math.max(maxSuffix, Number(m[1]))
  }
  let seq = maxSuffix + 1
  let id = `n_custom_${seq}`
  while (existingIds.has(id)) {
    seq += 1
    id = `n_custom_${seq}`
  }
  vfNodes.value.push({
    id,
    type: 'default',
    label: `新增控制节点 ${seq}`,
    position: { x: 180, y: 120 + vfNodes.value.length * 35 },
    data: { board: 'AI-PLC-S3-V2', pin: 'GPIO12', peripheral: 'DO', sampling_ms: 1000, exception_policy: '安全复位' },
  })
}

function deleteSelectedNode() {
  if (!selectedNode.value) return
  const id = selectedNode.value.id
  vfNodes.value = vfNodes.value.filter((n) => n.id !== id)
  vfEdges.value = vfEdges.value.filter((e) => e.source !== id && e.target !== id)
  selectedNode.value = null
}

function deleteSelectedEdge() {
  if (!selectedEdge.value) return
  vfEdges.value = vfEdges.value.filter((e) => e.id !== selectedEdge.value.id)
  selectedEdge.value = null
}

async function saveLayout() {
  if (!activeFlow.value) return
  const payloadNodes = vfNodes.value.map((n) => {
    const { origType, ...cleanData } = n.data || {}
    return {
      id: n.id,
      type: origType || n.type || 'default',
      label: n.label,
      position: { x: Math.round(n.position.x), y: Math.round(n.position.y) },
      data: cleanData,
    }
  })
  const payloadEdges = vfEdges.value.map((e) => ({
    id: e.id,
    source: e.source,
    target: e.target,
    label: e.label || '',
  }))
  try {
    const res = await apiFetch(`/api/flows/${activeFlow.value.id}/layout`, {
      method: 'PUT',
      body: JSON.stringify({ nodes: payloadNodes, edges: payloadEdges }),
    })
    hydrateVueFlow(res)
    await loadFlows(res.id)
    if (rightTab.value === 'mermaid') await renderMermaid()
    showMsg(res.reverted_to_draft ? `布局已保存为 v${res.version}，已自动回退 DRAFT（需重新确认才可生成代码）` : `布局与坐标已持久化 (v${res.version})`)
  } catch (e: any) {
    showMsg(`保存布局失败 (${e.status}): ${e.message}`, 'error')
  }
}

async function submitBulkEdit() {
  if (!activeFlow.value || selectedNodeIds.value.length === 0) {
    showMsg('请先勾选或 Shift 框选至少一个节点', 'error')
    return
  }
  const updates: Record<string, any> = {}
  if (bulkForm.value.board.trim()) updates.board = bulkForm.value.board.trim()
  if (bulkForm.value.sampling_ms) updates.sampling_ms = bulkForm.value.sampling_ms
  if (bulkForm.value.exception_policy.trim()) updates.exception_policy = bulkForm.value.exception_policy.trim()
  try {
    const res = await apiFetch(`/api/flows/${activeFlow.value.id}/bulk-edit`, {
      method: 'POST',
      body: JSON.stringify({ node_ids: selectedNodeIds.value, updates }),
    })
    hydrateVueFlow(res)
    await loadFlows(res.id)
    if (rightTab.value === 'mermaid') await renderMermaid()
    showMsg(`批量圈改成功：更新 ${res.updated_count} 个节点 (v${res.version})`)
  } catch (e: any) {
    showMsg(`批量圈改失败: ${e.message}`, 'error')
  }
}

async function confirmFlow() {
  if (!activeFlow.value) return
  try {
    const res = await apiFetch(`/api/flows/${activeFlow.value.id}/confirm`, { method: 'POST' })
    hydrateVueFlow(res.flow)
    await loadFlows(res.flow.id)
    if (rightTab.value === 'mermaid') await renderMermaid()
    showMsg(`流程图已确认锁定！snapshot_hash = ${res.snapshot.snapshot_hash}`)
  } catch (e: any) {
    showMsg(`确认锁定失败 (${e.status}): ${e.message}`, 'error')
  }
}

async function renderMermaid() {
  await nextTick()
  if (!mermaidBox.value || !activeFlow.value?.mermaid) return
  try {
    const { svg } = await mermaid.render(`mmd_${Date.now()}`, activeFlow.value.mermaid)
    mermaidBox.value.innerHTML = svg
  } catch (err: any) {
    mermaidBox.value.innerText = String(err)
  }
}

onMounted(async () => {
  await loadTemplates()
  await loadFlows()
})
</script>
