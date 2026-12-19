<script setup>
import { computed } from 'vue'

const props = defineProps({ view:Object, index:Number, edges:Map, planned:Boolean, chosen:String })
defineEmits(['select','locate'])
const group = computed(() => props.view.groups[props.index])
const reroute = computed(() => props.view.operation === 'reroute')
const alternatives = computed(() => props.view.groups
  .map((g,index) => ({ ...g, index }))
  .filter(g => Boolean(g.reason) === Boolean(group.value.reason)))
const blockedIndex = computed(() => props.view.groups.findIndex(g => g.reason))
const mix = computed(() => Object.entries(group.value.mix).map(([kind,n]) => kind+' '+n+' 辆').join('、'))
const paths = computed(() => {
  const { before, after, reason } = group.value
  const rows = []
  if (before.length) rows.push({ label:reason?'保留原路线':reroute.value?'绕行前':'减少车辆的原路线', ids:before })
  if (after.length) rows.push({ label:reroute.value?'绕行后':'新增车辆路线', ids:after })
  return rows.map(row => ({ ...row, length:row.ids.reduce((n,id) => n + props.edges.get(id)?.length_m, 0) }))
})
const delta = computed(() => paths.value.length === 2 ? paths.value[1].length - paths.value[0].length : NaN)
function endpoints(g) {
  const ids = g.before.length ? g.before : g.after
  return (ids[0] ?? props.view.origin)+' → '+(ids.at(-1) ?? props.view.destination)
}
</script>

<template>
  <aside class="viewer-inspector route-inspector">
    <strong>{{ planned ? '修改计划（尚未执行）' : '实际修改结果' }}</strong>
    <template v-if="reroute">
      <p>避让道路 {{ view.matched_edges.join('、') }}<br>途经 {{ view.matched_count }} 辆，可绕行 {{ view.feasible_count }} 辆</p>
      <div v-if="blockedIndex !== -1" class="choices">
        <button v-if="view.changed_count" :aria-pressed="!group.reason" @click="$emit('select',0)">绕行 {{ view.changed_count }} 辆</button>
        <button :aria-pressed="!!group.reason" @click="$emit('select',blockedIndex)">受限 {{ view.blocked_count }} 辆</button>
      </div>
      <p v-else>选中绕行 {{ view.changed_count }} 辆</p>
    </template>
    <p v-else>{{ view.direction === 'increase' ? '新增' : '减少' }} {{ view.changed_count }} 辆 · {{ view.window_begin }}–{{ view.window_end }} 秒</p>
    <label>路线分组（共 {{ alternatives.length }} 组）
      <select :value="index" @change="$emit('select',Number($event.target.value))">
        <option v-for="(g,i) in alternatives" :key="g.index" :value="g.index">{{ i+1 }} · {{ g.count }} 辆 · {{ endpoints(g) }}</option>
      </select>
    </label>
    <p>{{ endpoints(group) }}<br>{{ mix }}</p>
    <p v-if="group.reason" class="reason">{{ group.reason }}，保留原路线。</p>
    <p v-if="Number.isFinite(delta)">路段总长度变化 {{ delta>0?'+':'' }}{{ delta.toFixed(1) }} 米</p>
    <div v-if="paths.length">点击路段可在叠加图中定位</div>
    <section v-for="path in paths" :key="path.label">
      <strong>{{ path.label }}</strong>
      <span v-if="Number.isFinite(path.length)"> · {{ path.length.toFixed(1) }} 米</span>
      <ol>
        <li v-for="(id,i) in path.ids" :key="i">
          <button :aria-pressed="id===chosen" @click="$emit('locate',id)">
            <code>{{ id }}</code><br>{{ edges.get(id)?.name || '未命名道路' }}
            <span v-if="view.matched_edges?.includes(id)" class="reason"> · 避让</span>
          </button>
        </li>
      </ol>
    </section>
  </aside>
</template>

<style scoped>
.route-inspector{overflow-wrap:anywhere;min-width:0}
.choices{display:flex;gap:5px;margin-bottom:12px;flex-wrap:wrap}
.reason{color:#965000}
select,li button{width:100%;text-align:left;overflow-wrap:anywhere;white-space:normal}
select{padding:5px;margin-top:4px}
section{margin-top:14px}
ol{padding-left:25px}
li{margin-bottom:5px}
button[aria-pressed=true]{background:#e4f5f1;border-color:#11877e;color:#06605a}
</style>
