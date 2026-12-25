<template>
  <div class="space-y-5">
    <div
      v-if="notice"
      :class="noticeType === 'error' ? 'bg-red-50 border-red-200 text-red-800' : 'bg-emerald-50 border-emerald-200 text-emerald-800'"
      class="p-3 rounded-xl border text-xs"
    >
      {{ notice }}
    </div>

    <!-- 1. User & Project Membership Management -->
    <div class="bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-3.5">
      <div class="flex flex-wrap justify-between items-center gap-2">
        <h3 class="font-semibold text-slate-900 text-sm">1. 用户与项目成员管理（仅管理员 B）</h3>
        <div class="flex flex-wrap gap-2 text-xs">
          <input v-model="newUser.username" class="border border-slate-300 rounded-lg px-2.5 py-1.5" placeholder="新用户名 (如 eng_b)" />
          <input v-model="newUser.password" type="password" autocomplete="new-password" class="border border-slate-300 rounded-lg px-2.5 py-1.5" placeholder="初始密码" />
          <button @click="createUser" class="px-3.5 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded-lg font-medium">+ 新增工程师 A</button>
        </div>
      </div>

      <div class="overflow-x-auto border border-slate-200 rounded-xl">
        <table class="w-full text-xs text-left">
          <thead class="bg-slate-50 text-slate-600 border-b border-slate-200">
            <tr>
              <th class="p-2.5">ID</th>
              <th class="p-2.5">用户名</th>
              <th class="p-2.5">角色</th>
              <th class="p-2.5">项目成员</th>
              <th class="p-2.5">状态</th>
              <th class="p-2.5">上传/下载/生成</th>
              <th class="p-2.5">配额 (USD)</th>
              <th class="p-2.5">操作</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            <tr v-for="u in users" :key="u.id">
              <td class="p-2.5 font-mono">#{{ u.id }}</td>
              <td class="p-2.5 font-semibold text-slate-900">{{ u.username }}</td>
              <td class="p-2.5">
                <span :class="u.role === 'B' ? 'bg-slate-900 text-white' : 'bg-blue-50 text-blue-700'" class="px-2 py-0.5 rounded font-semibold">{{ u.role }}</span>
              </td>
              <td class="p-2.5">
                <span
                  :class="u.role === 'B' || memberUserIds.has(u.id) ? 'bg-emerald-50 text-emerald-700 border-emerald-200' : 'bg-slate-100 text-slate-500 border-slate-200'"
                  class="px-2 py-0.5 rounded-full border text-[11px] font-medium"
                >
                  {{ u.role === 'B' ? '全局管理员' : memberUserIds.has(u.id) ? '本项目成员' : '非成员' }}
                </span>
              </td>
              <td class="p-2.5">
                <span :class="u.active ? 'text-emerald-700' : 'text-red-600 font-semibold'">{{ u.active ? '正常' : '已逻辑禁用' }}</span>
              </td>
              <td class="p-2.5 font-mono">{{ u.can_upload ? '✓' : '✕' }} / {{ u.can_download ? '✓' : '✕' }} / {{ u.can_generate ? '✓' : '✕' }}</td>
              <td class="p-2.5">
                <div class="flex items-center gap-1">
                  <input
                    v-model.number="quotaDrafts[u.id]"
                    type="number"
                    min="0"
                    step="0.5"
                    class="w-16 border border-slate-300 rounded px-1.5 py-0.5 font-mono text-xs"
                  />
                  <button @click="updateQuota(u)" class="px-1.5 py-0.5 bg-slate-100 hover:bg-slate-200 rounded text-[11px] text-slate-700">
                    更新
                  </button>
                </div>
              </td>
              <td class="p-2.5 space-x-1 space-y-1">
                <button v-if="u.role === 'A' && !memberUserIds.has(u.id)" @click="addToCurrentProject(u)" class="px-2 py-1 bg-slate-100 hover:bg-slate-200 rounded text-slate-700">授权当前项目</button>
                <button v-if="u.role === 'A' && memberUserIds.has(u.id)" @click="removeFromCurrentProject(u)" class="px-2 py-1 bg-amber-50 hover:bg-amber-100 border border-amber-200 rounded text-amber-800">移出当前项目</button>
                <button v-if="u.role === 'A' && u.active" @click="toggleUpload(u)" class="px-2 py-1 bg-slate-100 hover:bg-slate-200 rounded text-slate-700">切换上传权</button>
                <button v-if="u.role === 'A' && u.active" @click="toggleGenerate(u)" class="px-2 py-1 bg-slate-100 hover:bg-slate-200 rounded text-slate-700">切换生成权</button>
                <button v-if="u.role === 'A' && u.active" @click="disableUser(u)" class="px-2 py-1 bg-red-600 hover:bg-red-700 text-white rounded">逻辑禁用(RAG归B)</button>
                <button v-if="u.role === 'A' && !u.active" @click="enableUser(u)" class="px-2 py-1 bg-emerald-600 text-white rounded">恢复启用</button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- 2. Device Registration & Capability Cache -->
    <div class="bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-3">
      <div class="flex flex-wrap justify-between items-center gap-2">
        <h3 class="font-semibold text-slate-900 text-sm">2. 设备注册与能力快照缓存（以固件返回为准）</h3>
        <div class="flex flex-wrap gap-2 text-xs">
          <input v-model="newDevUid" class="border border-slate-300 rounded-lg px-2.5 py-1.5 font-mono" placeholder="设备 UID (如 ESP32-PLC-002)" />
          <button @click="registerDevice" class="px-3 py-1.5 bg-slate-900 hover:bg-slate-800 text-white rounded-lg font-medium">+ 注册设备</button>
          <button
            @click="reportMockCapability"
            :disabled="deviceId === null"
            class="px-3 py-1.5 bg-blue-600 hover:bg-blue-700 disabled:opacity-50 text-white rounded-lg font-medium"
          >
            {{ deviceId === null ? '请先注册设备' : '上报模拟能力快照' }}
          </button>
        </div>
      </div>
      <pre v-if="capability" class="p-3.5 bg-slate-50 border border-slate-200 rounded-xl text-[11px] font-mono overflow-auto max-h-52">{{ JSON.stringify(capability, null, 2) }}</pre>
      <div v-else class="text-xs text-slate-400 py-4 text-center border border-dashed rounded-xl">当前设备暂无能力快照，点击上方按钮上报</div>
    </div>

    <!-- 3. Global Audit Logs -->
    <div class="bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-3">
      <div class="flex justify-between items-center">
        <h3 class="font-semibold text-slate-900 text-sm">3. 全局审计日志（最近 {{ auditLogs.length }} 条 · 自动脱敏）</h3>
        <button @click="loadAll" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 rounded-lg text-xs">刷新</button>
      </div>
      <div class="overflow-x-auto max-h-72 overflow-y-auto border border-slate-200 rounded-xl">
        <table class="w-full text-xs text-left">
          <thead class="bg-slate-50 text-slate-600 sticky top-0 border-b border-slate-200">
            <tr>
              <th class="p-2.5">时间</th>
              <th class="p-2.5">用户 (角色)</th>
              <th class="p-2.5">动作</th>
              <th class="p-2.5">资源</th>
              <th class="p-2.5">状态码</th>
              <th class="p-2.5">详情</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            <tr v-for="log in auditLogs" :key="log.id" class="hover:bg-slate-50">
              <td class="p-2.5 font-mono text-[11px] whitespace-nowrap">{{ (log.created_at || '').slice(0, 19) }}</td>
              <td class="p-2.5">{{ log.username }} ({{ log.role }})</td>
              <td class="p-2.5 font-mono text-blue-700">{{ log.action }}</td>
              <td class="p-2.5 font-mono">{{ log.resource_type }}:{{ log.resource_id }}</td>
              <td class="p-2.5 font-mono" :class="log.status_code >= 400 ? 'text-red-600 font-bold' : 'text-emerald-700'">{{ log.status_code }}</td>
              <td class="p-2.5 font-mono text-[11px] max-w-xs truncate">{{ JSON.stringify(log.detail) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { apiFetch } from '../api'

const props = defineProps<{ projectId: number; deviceId: number | null }>()
const emit = defineEmits<{ (e: 'devices-changed'): void }>()

const notice = ref('')
const noticeType = ref<'ok' | 'error'>('ok')
const users = ref<any[]>([])
const memberUserIds = ref<Set<number>>(new Set())
const quotaDrafts = ref<Record<number, number>>({})
const auditLogs = ref<any[]>([])
const capability = ref<any>(null)
const newUser = ref({ username: '', password: '' })
const newDevUid = ref('')

function showMsg(msg: string, type: 'ok' | 'error' = 'ok') {
  notice.value = msg
  noticeType.value = type
}

async function loadAll() {
  try {
    const [uRes, mRes, aRes, cRes] = await Promise.all([
      apiFetch('/api/users'),
      apiFetch(`/api/projects/${props.projectId}/members`).catch(() => ({ items: [] })),
      apiFetch('/api/audit-logs?limit=100'),
      props.deviceId !== null ? apiFetch(`/api/devices/${props.deviceId}/capabilities`).catch(() => null) : Promise.resolve(null),
    ])
    users.value = uRes.items || []
    memberUserIds.value = new Set((mRes.items || []).map((m: any) => Number(m.user_id)))
    const nextDrafts: Record<number, number> = {}
    for (const u of users.value) nextDrafts[u.id] = Number(u.quota_usd ?? 0)
    quotaDrafts.value = nextDrafts
    auditLogs.value = aRes.items || []
    capability.value = cRes
  } catch (e: any) {
    showMsg(`加载失败 (${e.status}): ${e.message}`, 'error')
  }
}

async function createUser() {
  if (!newUser.value.username || !newUser.value.password) return
  try {
    await apiFetch('/api/users', {
      method: 'POST',
      body: JSON.stringify({ username: newUser.value.username, password: newUser.value.password, role: 'A' }),
    })
    showMsg(`已创建工程师账号: ${newUser.value.username}`)
    newUser.value = { username: '', password: '' }
    await loadAll()
  } catch (e: any) {
    showMsg(`创建失败: ${e.message}`, 'error')
  }
}

async function addToCurrentProject(u: any) {
  try {
    await apiFetch(`/api/projects/${props.projectId}/members`, {
      method: 'POST',
      body: JSON.stringify({ user_id: u.id, role_in_project: 'member' }),
    })
    showMsg(`已授权 ${u.username} 访问当前项目 #${props.projectId}`)
    await loadAll()
  } catch (e: any) {
    showMsg(`授权失败: ${e.message}`, 'error')
  }
}

async function removeFromCurrentProject(u: any) {
  try {
    await apiFetch(`/api/projects/${props.projectId}/members/${u.id}`, {
      method: 'DELETE',
    })
    showMsg(`已将 ${u.username} 移出当前项目 #${props.projectId}`)
    await loadAll()
  } catch (e: any) {
    showMsg(`移出失败 (${e.status || 'ERR'}): ${e.message}`, 'error')
  }
}

async function toggleUpload(u: any) {
  try {
    await apiFetch(`/api/users/${u.id}/permissions`, {
      method: 'PATCH',
      body: JSON.stringify({ can_upload: !u.can_upload }),
    })
    showMsg(`已更新 ${u.username} 文档上传权限`)
    await loadAll()
  } catch (e: any) {
    showMsg(`更新权限失败 (${e.status || 'ERR'}): ${e.message}`, 'error')
  }
}

async function updateQuota(u: any) {
  const nextQuota = Number(quotaDrafts.value[u.id])
  if (!Number.isFinite(nextQuota) || nextQuota < 0) {
    showMsg('配额必须为 >= 0 的有效数字', 'error')
    return
  }
  try {
    await apiFetch(`/api/users/${u.id}/permissions`, {
      method: 'PATCH',
      body: JSON.stringify({ quota_usd: nextQuota }),
    })
    showMsg(`已更新 ${u.username} 配额为 $${nextQuota}`)
    await loadAll()
  } catch (e: any) {
    showMsg(`更新配额失败 (${e.status || 'ERR'}): ${e.message}`, 'error')
  }
}

async function toggleGenerate(u: any) {
  try {
    await apiFetch(`/api/users/${u.id}/permissions`, {
      method: 'PATCH',
      body: JSON.stringify({ can_generate: !u.can_generate }),
    })
    showMsg(`已更新 ${u.username} 代码生成权限`)
    await loadAll()
  } catch (e: any) {
    showMsg(`更新权限失败 (${e.status || 'ERR'}): ${e.message}`, 'error')
  }
}

async function disableUser(u: any) {
  try {
    const res = await apiFetch(`/api/users/${u.id}`, { method: 'DELETE' })
    showMsg(res.message)
    await loadAll()
  } catch (e: any) {
    showMsg(`禁用失败 (${e.status || 'ERR'}): ${e.message}`, 'error')
  }
}

async function enableUser(u: any) {
  try {
    await apiFetch(`/api/users/${u.id}/permissions`, {
      method: 'PATCH',
      body: JSON.stringify({ active: true }),
    })
    showMsg(`已恢复账号 ${u.username}`)
    await loadAll()
  } catch (e: any) {
    showMsg(`恢复失败 (${e.status || 'ERR'}): ${e.message}`, 'error')
  }
}

async function registerDevice() {
  if (!newDevUid.value.trim()) return
  try {
    const dev = await apiFetch('/api/devices', {
      method: 'POST',
      body: JSON.stringify({
        project_id: props.projectId,
        device_uid: newDevUid.value.trim(),
        name: `控制器 ${newDevUid.value.trim()}`,
      }),
    })
    newDevUid.value = ''
    showMsg(`设备已注册：#${dev.id} ${dev.device_uid}`)
    emit('devices-changed')
  } catch (e: any) {
    showMsg(`注册失败 (${e.status}): ${e.message}`, 'error')
  }
}

async function reportMockCapability() {
  if (props.deviceId === null) {
    showMsg('当前项目尚无设备，请先注册设备', 'error')
    return
  }
  try {
    const res = await apiFetch(`/api/devices/${props.deviceId}/capabilities`, {
      method: 'POST',
      body: JSON.stringify({
        chip: 'ESP32-S3',
        board: 'AI-PLC-S3-V2',
        firmware_version: 'v2.1.0',
        capability_version: 'cap-2.1.0',
      }),
    })
    capability.value = res
    showMsg(`能力快照上报成功: ${res.capability_version}`)
    await loadAll()
  } catch (e: any) {
    showMsg(`上报失败 (${e.status}): ${e.message}`, 'error')
  }
}

onMounted(loadAll)
</script>
