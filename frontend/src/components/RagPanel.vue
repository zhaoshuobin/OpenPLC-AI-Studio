<template>
  <div class="space-y-5">
    <!-- Top Segmented Bar -->
    <div class="flex flex-wrap items-center justify-between gap-3 bg-white p-4 rounded-xl border border-slate-200 shadow-sm">
      <div class="inline-flex p-1 bg-slate-100 rounded-lg">
        <button
          @click="scope = 'public'; uploadForm.scope = 'public'; loadDocs()"
          :class="scope === 'public' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600 hover:text-slate-900'"
          class="px-4 py-1.5 rounded-md text-xs font-semibold transition"
        >
          公共硬件知识库 (Public)
        </button>
        <button
          @click="scope = 'private'; uploadForm.scope = 'private'; loadDocs()"
          :class="scope === 'private' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600 hover:text-slate-900'"
          class="px-4 py-1.5 rounded-md text-xs font-semibold transition"
        >
          客户私有工艺库 (Private)
        </button>
      </div>

      <div class="flex items-center gap-2">
        <button
          v-if="user.role === 'B'"
          @click="exportZip"
          class="px-3.5 py-2 bg-slate-900 hover:bg-slate-800 text-white text-xs rounded-lg font-medium transition"
        >
          导出私有 RAG ZIP (含 manifest.json)
        </button>
        <button
          v-if="user.role === 'A'"
          @click="testForbidden403"
          class="px-3.5 py-2 bg-amber-50 hover:bg-amber-100 text-amber-800 border border-amber-200 text-xs rounded-lg font-medium transition"
        >
          验证越权拦截 (触发 403)
        </button>
      </div>
    </div>

    <!-- Notice Banner -->
    <div
      v-if="notice"
      :class="noticeType === 'error' ? 'bg-red-50 border-red-200 text-red-800' : 'bg-emerald-50 border-emerald-200 text-emerald-800'"
      class="p-3 rounded-xl border text-xs whitespace-pre-wrap"
    >
      {{ notice }}
    </div>

    <div class="grid grid-cols-1 lg:grid-cols-12 gap-5">
      <!-- Left Upload Card -->
      <div class="lg:col-span-4 bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-3.5 h-fit">
        <h3 class="font-semibold text-slate-900 text-sm">上传知识文档 (.md / .txt / .json)</h3>
        <div class="grid grid-cols-2 gap-2.5 text-xs">
          <div>
            <label class="block text-slate-500 mb-1">库分类</label>
            <select v-model="uploadForm.scope" class="w-full border border-slate-300 rounded-lg px-2.5 py-1.5">
              <option value="public">公共硬件库</option>
              <option value="private">私有工艺库</option>
            </select>
          </div>
          <div>
            <label class="block text-slate-500 mb-1">版本号</label>
            <input v-model="uploadForm.version" class="w-full border border-slate-300 rounded-lg px-2.5 py-1.5 font-mono" placeholder="v2.2.0" />
          </div>
          <div>
            <label class="block text-slate-500 mb-1">板卡型号</label>
            <input v-model="uploadForm.board" class="w-full border border-slate-300 rounded-lg px-2.5 py-1.5 font-mono" />
          </div>
          <div>
            <label class="block text-slate-500 mb-1">固件版本</label>
            <input v-model="uploadForm.firmware" class="w-full border border-slate-300 rounded-lg px-2.5 py-1.5 font-mono" />
          </div>
        </div>
        <div class="text-xs">
          <label class="block text-slate-500 mb-1">文档标题</label>
          <input v-model="uploadForm.title" class="w-full border border-slate-300 rounded-lg px-2.5 py-1.5" placeholder="例如：AI-PLC-S3-V2 硬件接线规范" />
        </div>
        <div class="text-xs">
          <label class="block text-slate-500 mb-1">额外行业标签（逗号分隔，留空自动提取）</label>
          <input v-model="uploadForm.industry_tags" class="w-full border border-slate-300 rounded-lg px-2.5 py-1.5" placeholder="温控工艺, 安全联锁" />
        </div>
        <div class="text-xs">
          <label class="block text-slate-500 mb-1">上传文件（或直接在下方填写文本）</label>
          <input ref="fileInputEl" type="file" accept=".md,.txt,.json" @change="onFileChange" class="w-full text-xs text-slate-600" />
        </div>
        <div class="text-xs">
          <label class="block text-slate-500 mb-1">文档正文</label>
          <textarea v-model="uploadForm.content" rows="4" class="w-full border border-slate-300 rounded-lg px-2.5 py-2 font-mono text-xs" placeholder="输入硬件规格或工艺说明，上传后自动分块建向量与 BM25 索引..."></textarea>
        </div>
        <button
          @click="uploadDoc"
          :disabled="uploading"
          class="w-full py-2 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white rounded-lg text-xs font-semibold transition"
        >
          {{ uploading ? '正在上传并建索引...' : '上传并建立混合索引' }}
        </button>
      </div>

      <!-- Right Hybrid Search & Document List -->
      <div class="lg:col-span-8 bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-4">
        <div class="flex flex-wrap gap-2">
          <select v-model="searchScope" class="border border-slate-300 rounded-lg px-2.5 py-2 text-xs bg-white">
            <option value="current">当前库 ({{ scope === 'public' ? '公共' : '私有' }})</option>
            <option value="all">全部库</option>
            <option value="public">仅公共库</option>
            <option value="private">仅私有库</option>
          </select>
          <input
            v-model="searchQ"
            @keyup.enter="runSearch"
            class="flex-1 min-w-[180px] border border-slate-300 rounded-lg px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-blue-500"
            placeholder="混合检索（BM25 + 256维向量 RRF）：如 急停继电器、超温保护..."
          />
          <input v-model="filterBoard" class="w-32 border border-slate-300 rounded-lg px-2.5 py-2 text-xs font-mono" placeholder="板卡过滤" />
          <input v-model="filterFirmware" class="w-28 border border-slate-300 rounded-lg px-2.5 py-2 text-xs font-mono" placeholder="固件过滤" />
          <button @click="runSearch" class="px-4 py-2 bg-blue-600 hover:bg-blue-700 text-white text-xs font-medium rounded-lg">
            混合检索
          </button>
          <button @click="resetSearch" class="px-3 py-2 bg-slate-100 hover:bg-slate-200 text-slate-700 text-xs rounded-lg">
            重置
          </button>
        </div>

        <!-- Hybrid Search Results -->
        <div v-if="searchHits !== null" class="p-3.5 bg-blue-50/60 rounded-xl border border-blue-200 space-y-2.5">
          <div class="flex items-center justify-between text-xs font-semibold text-blue-900">
            <span>
              混合检索命中 {{ searchHits.length }} 条
              <span class="font-normal text-blue-700">
                ({{ user.role === 'A' ? '固定前缀防拼凑 · 粗粒度相关性档位' : '管理员视图 · 展示 RRF/BM25/向量得分' }})
              </span>
            </span>
            <button @click="searchHits = null" class="text-blue-600 hover:underline">收起</button>
          </div>

          <div v-if="searchHits.length === 0" class="text-xs text-slate-500 py-3 text-center">无匹配知识文档</div>

          <div v-for="h in searchHits" :key="h.id" class="bg-white p-3 rounded-lg border border-blue-100 space-y-1.5">
            <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
              <div class="font-semibold text-slate-900">
                <span class="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600 font-mono mr-1.5">{{ h.scope }}</span>
                {{ h.title }}
                <span class="text-blue-600 font-mono ml-1">{{ h.version }}</span>
              </div>
              <div class="flex items-center gap-2 font-mono text-[11px]">
                <span class="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700">{{ h.retrieval_mode }}</span>
                <span v-if="user.role === 'B' && h.score !== undefined" class="text-slate-600">
                  RRF={{ h.score }} (BM25={{ h.bm25_score }}, Vec={{ h.vector_score }})
                </span>
                <span v-else class="px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700">
                  相关度: {{ h.relevance }}
                </span>
              </div>
            </div>
            <p class="text-xs text-slate-600 bg-slate-50 p-2 rounded border border-slate-100 leading-relaxed">{{ h.snippet }}</p>
          </div>
        </div>

        <!-- Document List -->
        <div class="space-y-3">
          <div class="flex items-center justify-between">
            <h3 class="font-semibold text-slate-800 text-sm">
              {{ scope === 'public' ? '公共硬件库' : '私有工艺库' }}文档列表（{{ docs.length }} 篇）
            </h3>
            <span v-if="user.role === 'A'" class="text-[11px] text-slate-400">
              普通用户仅展示固定前缀片段，原文下载与修改由后端 403 强控
            </span>
          </div>

          <div v-if="docs.length === 0" class="text-xs text-slate-400 py-10 text-center border border-dashed rounded-xl">
            当前项目下暂无文档
          </div>

          <div v-for="d in docs" :key="d.id" class="border border-slate-200 rounded-xl p-3.5 space-y-2 hover:border-blue-300 transition">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-semibold text-slate-900 text-sm">#{{ d.id }} {{ d.title }}</span>
                <span class="px-2 py-0.5 bg-blue-50 text-blue-700 text-[11px] rounded font-mono">{{ d.version }}</span>
                <span class="text-xs text-slate-500 font-mono">{{ d.board || '-' }} / {{ d.firmware || '-' }}</span>
              </div>
              <div class="flex items-center gap-1.5">
                <button @click="viewVersions(d.id)" class="text-xs px-2.5 py-1 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-md">
                  版本记录
                </button>
                <button
                  v-if="user.role === 'B'"
                  @click="downloadOriginal(d)"
                  class="text-xs px-2.5 py-1 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-md"
                >
                  下载原文
                </button>
                <button
                  v-if="user.role === 'B'"
                  @click="openEdit(d)"
                  class="text-xs px-2.5 py-1 bg-blue-600 hover:bg-blue-700 text-white rounded-md"
                >
                  修改(新版)
                </button>
              </div>
            </div>

            <div class="flex flex-wrap items-center gap-1.5">
              <span v-for="t in d.industry_tags" :key="t" class="px-2 py-0.5 bg-slate-100 text-slate-600 text-[11px] rounded-full">
                #{{ t }}
              </span>
              <span class="text-[11px] text-slate-400 font-mono ml-auto">SHA256: {{ d.checksum.slice(0, 12) }}...</span>
            </div>

            <p class="text-xs text-slate-600 bg-slate-50 p-2.5 rounded-lg border border-slate-100 leading-relaxed">
              {{ d.snippet }}
            </p>
          </div>
        </div>
      </div>
    </div>

    <!-- Version History Modal -->
    <div v-if="versionModal" class="fixed inset-0 bg-slate-900/50 flex items-center justify-center z-50 p-4">
      <div class="bg-white rounded-2xl max-w-lg w-full p-5 space-y-3 shadow-xl border border-slate-200">
        <div class="flex justify-between items-center">
          <h4 class="font-semibold text-sm text-slate-900">版本历史 · {{ versionModal.title }}</h4>
          <button @click="versionModal = null" class="text-slate-400 hover:text-slate-700">✕</button>
        </div>
        <div class="space-y-2 max-h-80 overflow-y-auto">
          <div v-for="v in versionModal.items" :key="v.id" class="p-3 border border-slate-200 rounded-lg text-xs space-y-1">
            <div class="flex justify-between font-semibold">
              <span class="text-blue-700 font-mono">{{ v.version }}</span>
              <span class="text-slate-400 font-mono">{{ (v.created_at || '').slice(0, 19) }}</span>
            </div>
            <div class="text-slate-600">板卡: {{ v.board }} | 固件: {{ v.firmware }} | SHA256: <span class="font-mono">{{ v.checksum.slice(0, 12) }}</span></div>
          </div>
        </div>
      </div>
    </div>

    <!-- Admin B Edit Modal -->
    <div v-if="editModal" class="fixed inset-0 bg-slate-900/50 flex items-center justify-center z-50 p-4">
      <div class="bg-white rounded-2xl max-w-lg w-full p-5 space-y-3 shadow-xl border border-slate-200">
        <div class="flex justify-between items-center">
          <h4 class="font-semibold text-sm text-slate-900">修改文档（生成新版本并重建混合索引）</h4>
          <button @click="editModal = null" class="text-slate-400 hover:text-slate-700">✕</button>
        </div>
        <input v-model="editModal.title" class="w-full border border-slate-300 rounded-lg px-3 py-1.5 text-xs" placeholder="标题" />
        <div class="grid grid-cols-3 gap-2">
          <input v-model="editModal.version" class="border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs font-mono" placeholder="新版本号(留空递增)" />
          <input v-model="editModal.board" class="border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs font-mono" placeholder="板卡" />
          <input v-model="editModal.firmware" class="border border-slate-300 rounded-lg px-2.5 py-1.5 text-xs font-mono" placeholder="固件" />
        </div>
        <input v-model="editModal.tagsStr" class="w-full border border-slate-300 rounded-lg px-3 py-1.5 text-xs" placeholder="标签（逗号分隔）" />
        <textarea v-model="editModal.content" rows="6" class="w-full border border-slate-300 rounded-lg px-3 py-2 text-xs font-mono"></textarea>
        <div class="flex justify-end gap-2">
          <button @click="editModal = null" class="px-4 py-1.5 bg-slate-100 rounded-lg text-xs">取消</button>
          <button @click="submitEdit" class="px-4 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded-lg text-xs font-medium">保存新版本</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { apiFetch } from '../api'

const props = defineProps<{ user: any; projectId: number }>()
const scope = ref<'public' | 'private'>('public')
const searchScope = ref<'current' | 'all' | 'public' | 'private'>('current')
const docs = ref<any[]>([])
const searchQ = ref('')
const filterBoard = ref('')
const filterFirmware = ref('')
const searchHits = ref<any[] | null>(null)
const notice = ref('')
const noticeType = ref<'ok' | 'error'>('ok')
const uploading = ref(false)
const selectedFile = ref<File | null>(null)
const fileInputEl = ref<HTMLInputElement | null>(null)
const versionModal = ref<any>(null)
const editModal = ref<any>(null)

const uploadForm = ref({
  scope: 'public',
  title: '',
  version: 'v2.2.0',
  board: 'AI-PLC-S3-V2',
  firmware: 'v2.1.0',
  industry_tags: '',
  content: '',
})

function showMsg(msg: string, type: 'ok' | 'error' = 'ok') {
  notice.value = msg
  noticeType.value = type
}

async function loadDocs() {
  try {
    const res = await apiFetch(`/api/rag/docs?scope=${scope.value}&project_id=${props.projectId}`)
    docs.value = res.items || []
  } catch (e: any) {
    showMsg(`加载失败: ${e.message}`, 'error')
  }
}

function onFileChange(e: Event) {
  const input = e.target as HTMLInputElement
  selectedFile.value = input.files?.[0] || null
}

async function uploadDoc() {
  uploading.value = true
  try {
    const fd = new FormData()
    fd.append('scope', uploadForm.value.scope)
    fd.append('title', uploadForm.value.title)
    fd.append('version', uploadForm.value.version)
    fd.append('board', uploadForm.value.board)
    fd.append('firmware', uploadForm.value.firmware)
    fd.append('project_id', String(props.projectId))
    fd.append('industry_tags', uploadForm.value.industry_tags)
    if (selectedFile.value) {
      fd.append('file', selectedFile.value)
    } else {
      fd.append('content', uploadForm.value.content)
    }
    const res = await apiFetch('/api/rag/upload', { method: 'POST', body: fd })
    showMsg(`上传成功：#${res.id} ${res.title} (${res.version})，自动标签：${res.industry_tags.join(', ')}`)
    scope.value = uploadForm.value.scope as any
    uploadForm.value.title = ''
    uploadForm.value.content = ''
    selectedFile.value = null
    if (fileInputEl.value) fileInputEl.value.value = ''
    await loadDocs()
  } catch (e: any) {
    showMsg(`上传失败 (${e.status}): ${e.message}`, 'error')
  } finally {
    uploading.value = false
  }
}

async function runSearch() {
  try {
    const params = new URLSearchParams({ q: searchQ.value, project_id: String(props.projectId) })
    const effectiveScope = searchScope.value === 'current' ? scope.value : searchScope.value
    if (effectiveScope === 'public' || effectiveScope === 'private') {
      params.set('scope', effectiveScope)
    }
    if (filterBoard.value.trim()) params.set('board', filterBoard.value.trim())
    if (filterFirmware.value.trim()) params.set('firmware', filterFirmware.value.trim())
    const res = await apiFetch(`/api/rag/search?${params.toString()}`)
    searchHits.value = res.items || []
  } catch (e: any) {
    showMsg(`检索失败: ${e.message}`, 'error')
  }
}

function resetSearch() {
  searchQ.value = ''
  filterBoard.value = ''
  filterFirmware.value = ''
  searchHits.value = null
  loadDocs()
}

async function viewVersions(docId: number) {
  try {
    versionModal.value = await apiFetch(`/api/rag/docs/${docId}/versions`)
  } catch (e: any) {
    showMsg(`获取版本失败: ${e.message}`, 'error')
  }
}

function openEdit(d: any) {
  editModal.value = {
    id: d.id,
    title: d.title,
    version: '',
    board: d.board,
    firmware: d.firmware,
    tagsStr: (d.industry_tags || []).join(', '),
    content: d.full_content || '',
  }
}

async function submitEdit() {
  if (!editModal.value) return
  try {
    const tags = editModal.value.tagsStr.split(',').map((s: string) => s.trim()).filter(Boolean)
    const res = await apiFetch(`/api/rag/docs/${editModal.value.id}`, {
      method: 'PATCH',
      body: JSON.stringify({
        title: editModal.value.title,
        version: editModal.value.version || undefined,
        board: editModal.value.board,
        firmware: editModal.value.firmware,
        industry_tags: tags,
        content: editModal.value.content,
      }),
    })
    showMsg(res.message || '新版本已保存并重建索引')
    editModal.value = null
    await loadDocs()
  } catch (e: any) {
    showMsg(`修改失败 (${e.status}): ${e.message}`, 'error')
  }
}

async function downloadOriginal(d: any) {
  try {
    const blob = await apiFetch<Blob>(`/api/rag/docs/${d.id}/download`)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${d.id}_${d.version}_${d.filename}`
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1500)
  } catch (e: any) {
    showMsg(`下载原文失败 (${e.status}): ${e.message}`, 'error')
  }
}

async function exportZip() {
  try {
    const blob = await apiFetch<Blob>(`/api/rag/export.zip?scope=private&project_id=${props.projectId}`)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = 'rag_private_export.zip'
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1500)
    showMsg('已导出私有知识库 ZIP（含 manifest.json 与 SHA-256 校验和）')
  } catch (e: any) {
    showMsg(`导出失败 (${e.status}): ${e.message}`, 'error')
  }
}

async function testForbidden403() {
  const logs: string[] = []
  const targetId = docs.value[0]?.id || 1
  for (const [label, fn] of [
    ['GET /api/rag/export.zip', () => apiFetch(`/api/rag/export.zip?scope=private&project_id=${props.projectId}`)],
    [`GET /api/rag/docs/${targetId}/download`, () => apiFetch(`/api/rag/docs/${targetId}/download`)],
    [`PATCH /api/rag/docs/${targetId}`, () => apiFetch(`/api/rag/docs/${targetId}`, { method: 'PATCH', body: JSON.stringify({ title: 'tamper' }) })],
  ] as const) {
    try {
      await fn()
    } catch (e: any) {
      logs.push(`${label} => HTTP ${e.status} (${e.code}): ${e.message} [Request-ID: ${e.requestId}]`)
    }
  }
  showMsg('后端强权限拦截实测：\n' + logs.join('\n'), 'error')
}

onMounted(loadDocs)
</script>
