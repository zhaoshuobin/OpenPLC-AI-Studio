<template>
  <div class="space-y-5">
    <div class="bg-white p-5 rounded-xl border border-slate-200 shadow-sm space-y-4">
      <div class="flex items-center justify-between">
        <div>
          <h3 class="font-semibold text-slate-900 text-sm">
            模型计费与配额概览（{{ summary?.scope === 'global' ? '全局视图 · 管理员 B' : '个人视图 · 工程师 A' }}）
          </h3>
          <p class="text-[11px] text-slate-500">按当前项目隔离统计 Token 消耗、估算费用与个人配额上限</p>
        </div>
        <button @click="loadBilling" class="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg text-xs font-medium">
          刷新统计
        </button>
      </div>

      <div v-if="notice" class="p-3 bg-red-50 border border-red-200 text-red-700 text-xs rounded-xl">
        {{ notice }}
      </div>

      <!-- KPI Cards -->
      <div class="grid grid-cols-2 lg:grid-cols-4 gap-3.5">
        <div class="p-4 bg-slate-50 rounded-xl border border-slate-200/80">
          <div class="text-xs text-slate-500">当前项目调用次数</div>
          <div class="text-2xl font-bold text-slate-900 mt-1 font-mono">{{ summary?.total_calls ?? 0 }}</div>
        </div>
        <div class="p-4 bg-slate-50 rounded-xl border border-slate-200/80">
          <div class="text-xs text-slate-500">当前项目累计 Tokens</div>
          <div class="text-2xl font-bold text-blue-600 mt-1 font-mono">{{ summary?.total_tokens ?? 0 }}</div>
        </div>
        <div class="p-4 bg-slate-50 rounded-xl border border-slate-200/80">
          <div class="text-xs text-slate-500">当前项目估算费用 (USD)</div>
          <div class="text-2xl font-bold text-emerald-600 mt-1 font-mono">${{ (summary?.total_cost_usd ?? 0).toFixed(5) }}</div>
        </div>
        <div class="p-4 bg-slate-50 rounded-xl border border-slate-200/80">
          <div class="text-xs text-slate-500">跨项目个人已用 / 配额上限</div>
          <div class="text-lg font-bold text-slate-800 mt-1.5 font-mono">
            ${{ (summary?.user_total_spent_usd ?? 0).toFixed(4) }} / ${{ (summary?.user_quota_usd ?? 1).toFixed(2) }}
          </div>
        </div>
      </div>

      <!-- ECharts Mode Toggle & Canvas -->
      <div class="flex items-center justify-between">
        <span class="text-xs font-medium text-slate-700">可视化趋势与模型分布</span>
        <div class="inline-flex p-0.5 bg-slate-100 rounded-lg text-xs">
          <button
            @click="switchChartMode('by_model')"
            :class="chartMode === 'by_model' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'"
            class="px-3 py-1 rounded-md font-medium transition"
          >
            按模型分布
          </button>
          <button
            @click="switchChartMode('timeline')"
            :class="chartMode === 'timeline' ? 'bg-white text-slate-900 shadow-sm' : 'text-slate-600'"
            class="px-3 py-1 rounded-md font-medium transition"
          >
            调用时序趋势
          </button>
        </div>
      </div>
      <div ref="chartEl" class="w-full border border-slate-200 rounded-xl bg-white" style="height: 240px;"></div>

      <!-- Call Details Table -->
      <div class="overflow-x-auto max-h-72 overflow-y-auto border border-slate-200 rounded-xl">
        <table class="w-full text-xs text-left">
          <thead class="bg-slate-50 text-slate-600 sticky top-0 border-b border-slate-200">
            <tr>
              <th class="p-2.5">ID</th>
              <th class="p-2.5">用户</th>
              <th class="p-2.5">Provider / Model</th>
              <th class="p-2.5">用途</th>
              <th class="p-2.5">状态</th>
              <th class="p-2.5">Tokens (P/C)</th>
              <th class="p-2.5">费用 (USD)</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-100">
            <tr v-for="c in calls" :key="c.id" class="hover:bg-slate-50">
              <td class="p-2.5 font-mono">#{{ c.id }}</td>
              <td class="p-2.5">{{ c.username }}</td>
              <td class="p-2.5 font-mono">{{ c.provider }} / {{ c.model }}</td>
              <td class="p-2.5">{{ c.purpose }}</td>
              <td class="p-2.5 font-mono" :class="c.status === 'success' ? 'text-emerald-700' : 'text-amber-700'">{{ c.status }}</td>
              <td class="p-2.5 font-mono">{{ c.total_tokens }} ({{ c.prompt_tokens }}/{{ c.completion_tokens }})</td>
              <td class="p-2.5 font-mono text-emerald-700">${{ c.cost_usd.toFixed(6) }}</td>
            </tr>
            <tr v-if="calls.length === 0">
              <td colspan="7" class="p-6 text-center text-slate-400">暂无调用记录，发送 AI 对话或生成代码后将实时统计</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, onMounted, onBeforeUnmount } from 'vue'
import * as echarts from 'echarts'
import { apiFetch } from '../api'

const props = defineProps<{ projectId: number }>()
const notice = ref('')
const summary = ref<any>(null)
const calls = ref<any[]>([])
const chartData = ref<any>(null)
const chartMode = ref<'by_model' | 'timeline'>('by_model')
const chartEl = ref<HTMLElement | null>(null)
let chartInstance: echarts.ECharts | null = null

function handleResize() {
  chartInstance?.resize()
}

function renderChart() {
  if (!chartEl.value || !chartData.value) return
  if (!chartInstance) chartInstance = echarts.init(chartEl.value)
  if (chartMode.value === 'timeline') {
    chartInstance.setOption(
      {
        title: { text: '按时间顺序统计单次调用 Tokens 与费用趋势', left: 'center', top: 8, textStyle: { fontSize: 12, color: '#334155' } },
        tooltip: { trigger: 'axis' },
        legend: { bottom: 4, textStyle: { fontSize: 11 } },
        grid: { left: 54, right: 56, top: 42, bottom: 38 },
        xAxis: { type: 'category', data: chartData.value.timeline?.labels || [] },
        yAxis: [
          { type: 'value', name: 'Tokens' },
          { type: 'value', name: 'USD' },
        ],
        series: [
          {
            name: 'Tokens',
            type: 'line',
            smooth: true,
            data: chartData.value.timeline?.tokens || [],
            itemStyle: { color: '#2563eb' },
          },
          {
            name: 'Cost (USD)',
            type: 'line',
            yAxisIndex: 1,
            smooth: true,
            data: chartData.value.timeline?.cost_usd || [],
            itemStyle: { color: '#059669' },
          },
        ],
      },
      true
    )
  } else {
    chartInstance.setOption(
      {
        title: { text: '按 Provider / Model 汇总 Tokens 消耗', left: 'center', top: 8, textStyle: { fontSize: 12, color: '#334155' } },
        tooltip: { trigger: 'axis' },
        grid: { left: 50, right: 24, top: 42, bottom: 32 },
        xAxis: { type: 'category', data: chartData.value.by_model?.labels || [] },
        yAxis: { type: 'value', name: 'Tokens' },
        series: [
          {
            name: 'Tokens',
            type: 'bar',
            barMaxWidth: 48,
            data: chartData.value.by_model?.tokens || [],
            itemStyle: { color: '#2563eb', borderRadius: [6, 6, 0, 0] },
          },
        ],
      },
      true
    )
  }
}

function switchChartMode(mode: 'by_model' | 'timeline') {
  chartMode.value = mode
  renderChart()
}

async function loadBilling() {
  try {
    notice.value = ''
    const [sRes, cRes, chRes] = await Promise.all([
      apiFetch(`/api/billing/summary?project_id=${props.projectId}`),
      apiFetch(`/api/billing/calls?project_id=${props.projectId}`),
      apiFetch(`/api/billing/chart?project_id=${props.projectId}`),
    ])
    summary.value = sRes
    calls.value = cRes.items || []
    chartData.value = chRes
    renderChart()
  } catch (e: any) {
    notice.value = `加载计费统计失败 (${e.status || 'ERR'}): ${e.message}`
  }
}

onMounted(() => {
  window.addEventListener('resize', handleResize)
  loadBilling()
})
onBeforeUnmount(() => {
  window.removeEventListener('resize', handleResize)
  chartInstance?.dispose()
})
</script>
