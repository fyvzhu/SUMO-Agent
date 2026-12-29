<script setup>
import { computed, ref } from 'vue'
import { request } from '../api.js'
const props = defineProps({ data: Object, user: String, session: String })
const dialog = ref(null)
const strategy = ref(props.data.best_by_metric?.[props.data.primary]?.[0] ?? props.data.strategies[0])
const mode = ref('standard')
const error = ref('')
const busy = ref(false)
const query = computed(() => new URLSearchParams({user_id: props.user, session_id: props.session}))
const artifact = kind => `/api/networks/${encodeURIComponent(props.data.id)}/artifacts/${kind}?${query.value}`
const label = key => props.data.labels[key]
const duration = seconds => seconds >= 60
  ? Math.floor(seconds / 60) + ' 分 ' + (seconds % 60).toFixed(2) + ' 秒'
  : seconds.toFixed(3) + ' 秒'
const fmt = val => val == null ? '—' : val.toFixed(2)
async function open(action) {
  error.value = ''
  busy.value = true
  try {
    await request('/api/experiments/'+encodeURIComponent(props.data.id)+'?'+query.value,{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action, strategy: strategy.value, mode: mode.value})
    })
    dialog.value.close()
  } catch(e) { error.value=e.message }
  finally { busy.value=false }
}
</script>

<template>
  <section class="signal-result" :id="'experiment-'+data.id">
    <p v-if="!data.timing">该历史实验使用旧指标口径，请查看原始报告。</p>
    <template v-else>
    <h3>信号控制实验 · {{ data.lights }} 个控制器</h3>
    <p>{{ data.begin }}–{{ data.end }} 秒 · 每种策略 {{ data.seeds.length }} 次 · 种子 {{ data.seeds.join(', ') }} · 主指标 {{ data.primary === 'completion' ? '完成率' : data.primary.toUpperCase() }} · 基准 {{ label(data.baseline) }}</p>
    <p v-if="data.ranking" class="ranking">{{ data.ranking }}</p>
    <details class="timing">
      <summary>远程调用耗时 {{ duration(data.timing.total_seconds) }}</summary>
      <p>上传提交 {{ duration(data.timing.submit_seconds) }} · 等待评测（含排队和轮询）{{ duration(data.timing.wait_seconds) }} · 下载 {{ duration(data.timing.download_seconds) }}</p>
      <p v-for="(seconds, key) in data.timing.algorithm_seconds" :key="key">{{ label(key) }} 服务端运行 {{ duration(seconds) }}</p>
    </details>
    <div class="scroll-table"><table>
      <thead><tr><th>排名</th><th>策略</th><th>到达车辆</th><th>ATT (秒)</th><th>AWT (秒)</th><th>AQL (辆/交叉口)</th><th>完成率 (辆/秒)</th><th>主指标变化</th></tr></thead>
      <tbody><tr v-for="r in data.summary" :key="r.strategy" :class="{winner: r.rank === 1}">
        <td>{{ r.rank ?? '—' }}</td><td>{{ label(r.strategy) }}</td><td>{{ r.completed_vehicles ?? '—' }}</td><td>{{ fmt(r.att) }}</td><td>{{ fmt(r.awt) }}</td>
        <td>{{ fmt(r.aql) }}</td><td>{{ r.completion.toFixed(4) }}</td>
        <td>{{ r[data.primary+'_delta'] == null ? '—' : data.primary === 'completion' ? r.completion_delta.toFixed(4) + ' 辆/秒' : fmt(r[data.primary+'_delta']) + '%' }}</td>
      </tr></tbody>
    </table></div>
    <a :href="artifact('chart')" target="_blank" rel="noopener"><img :src="artifact('chart')" alt="各策略交通指标对比，点击放大"></a>
    <p v-if="data.analysis?.status === 'partial'">部分分析未通过核验，已保留核验通过的内容和实验数据。</p>
    <p v-if="data.analysis?.status === 'unavailable'">模型分析未生成，报告仅包含实验数据。</p>
    </template>
    <div class="actions">
      <button v-if="data.timing" class="secondary-button" @click="error=''; dialog.showModal()">SUMO 仿真</button>
      <a class="secondary-button" :href="artifact('report_md')" download>下载 Markdown</a>
      <a class="secondary-button" :href="artifact('report_pdf')" target="_blank" rel="noopener">{{ data.analysis?.status === 'unavailable' ? '查看数据报告' : '查看分析报告' }}</a>
      <button class="secondary-button" :disabled="busy" @click="open('folder')">打开输出目录</button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <dialog v-if="data.timing" ref="dialog">
      <h3>仿真回放 · 种子 {{ data.replay_seed }}</h3>
      <label>控制策略<select v-model="strategy"><option v-for="key in data.strategies" :key="key" :value="key">{{ label(key) }}</option></select></label>
      <label>显示模式<select v-model="mode"><option value="standard">标准模式</option><option value="real_world">真实世界模式</option></select></label>
      <p v-if="error" role="alert">{{ error }}</p>
      <div class="actions">
        <button class="secondary-button" @click="dialog.close()">取消</button>
        <button class="primary-button" :disabled="busy" @click="open('play')">开始仿真</button>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.signal-result{max-width:100%;margin-top:14px;border-top:1px solid #d6e2ed}
.ranking,.winner{color:#00645b;font-weight:600}
.winner{background:#ebf8f5}
.timing{margin:12px 0;color:#35516b;font-size:14px;font-variant-numeric:tabular-nums}
.timing summary{cursor:pointer;font-weight:600}
.scroll-table{overflow:auto}
table{width:100%;border-collapse:collapse;font-size:13px;white-space:nowrap}
td,th{padding:8px;text-align:right;border-bottom:1px solid #dae2ec;font-variant-numeric:tabular-nums}
td:first-child,th:first-child{text-align:left}
img{width:100%;margin-top:12px;border-radius:12px;cursor:zoom-in}
.actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
a{text-decoration:none}
dialog{border:0;border-radius:16px;padding:24px;width:min(370px,90vw);color:#203854}
dialog::backdrop{background:#0e253958}
label{display:flex;align-items:center;justify-content:space-between;margin:20px 0}
select{padding:8px;width:60%;border:1px solid #bdcad7;border-radius:6px}
</style>
