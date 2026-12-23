<script setup>
import { computed, ref } from 'vue'
import { request } from '../api.js'
const props = defineProps({ data: Object, user: String, session: String })
const dialog = ref(null)
const strategy = ref(props.data.strategies[0])
const mode = ref('standard')
const error = ref('')
const busy = ref(false)
const query = computed(() => new URLSearchParams({user_id: props.user, session_id: props.session}))
const artifact = kind => `/api/networks/${encodeURIComponent(props.data.id)}/artifacts/${kind}?${query.value}`
const label = key => key.split('_').map(w => w[0].toUpperCase()+w.slice(1)).join('-')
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
    <h3>信号控制实验 · {{ data.lights }} 个控制器</h3>
    <p>{{ data.begin }}–{{ data.end }} 秒 · 每种策略 {{ data.seeds.length }} 次 · 主指标 {{ data.primary === 'completion' ? '完成率' : data.primary.toUpperCase() }} · 基准 {{ label(data.baseline) }}</p>
    <div class="scroll-table"><table>
      <thead><tr><th>策略</th><th>ATT (秒)</th><th>AWT (秒)</th><th>AQL (辆/车道)</th><th>完成率</th><th>主指标变化</th></tr></thead>
      <tbody><tr v-for="r in data.summary" :key="r.strategy">
        <td>{{ label(r.strategy) }}</td><td>{{ fmt(r.att) }}</td><td>{{ fmt(r.awt) }}</td>
        <td>{{ fmt(r.aql) }}</td><td>{{ fmt(r.completion) }}%</td>
        <td>{{ r[data.primary+'_delta'] == null ? '—' : fmt(r[data.primary+'_delta']) + (data.primary === 'completion' ? ' 个百分点' : '%') }}</td>
      </tr></tbody>
    </table></div>
    <a :href="artifact('chart')" target="_blank" rel="noopener"><img :src="artifact('chart')" alt="各策略均值与标准差，点击放大"></a>
    <p>{{ data.finding }} {{ data.recommendation }}</p>
    <div class="actions">
      <button class="secondary-button" @click="error=''; dialog.showModal()">SUMO 仿真</button>
      <a class="secondary-button" :href="artifact('report_pdf')" target="_blank" rel="noopener">查看分析报告</a>
      <button class="secondary-button" :disabled="busy" @click="open('folder')">打开输出目录</button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <dialog ref="dialog">
      <h3>仿真回放 · 种子 {{ data.seeds[0] }}</h3>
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
