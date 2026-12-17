<script setup>
import { computed, useId } from 'vue'

const props = defineProps({ chart: { type: Object, required: true } })
const arrowId = useId()
const classes = new Map([
  ['passenger', '乘用车'], ['bus', '公交车'], ['truck', '货车'], ['bicycle', '自行车'],
  ['motorcycle', '摩托车'], ['taxi', '出租车'], ['delivery', '配送车']
])
const className = id => classes.get(id) ?? id
const colors = ['#087f77', '#4369be', '#ca7325', '#8656aa', '#b6476a', '#548034',
  '#337e9a', '#6658b8', '#925536', '#a05a85', '#6a7883']
const arrows = { 左转: '↰', 直行: '↑', 右转: '↱', 掉头: '↶' }
const items = computed(() => props.chart.items || [])
const maximum = computed(() => Math.max(1, ...items.value.map(i => i.count)))
const total = computed(() => items.value.reduce((sum, i) => sum + i.count, 0))
const share = n => total.value ? (100 * n / total.value).toFixed(1) + '%' : '—'
const color = i => colors[i % colors.length]
const isMap = computed(() => ['heatmap', 'edge', 'route', 'od'].includes(props.chart.kind))
const mixes = computed(() => {
  const { before_mix = {}, after_mix = {} } = props.chart
  const labels = [...new Set([...Object.keys(before_mix), ...Object.keys(after_mix)])]
  return ['修改前', '修改后'].map((label, i) => {
    const data = i ? after_mix : before_mix
    const sum = Object.values(data).reduce((s, n) => s + n, 0)
    return { label, items: labels.map(name => ({
      name, count: data[name] || 0, percent: sum ? 100 * (data[name] || 0) / sum : 0
    })) }
  })
})
const ring = computed(() => {
  let offset = 0
  return items.value.map((item, index) => {
    const start = offset
    offset += 100 * item.count / total.value
    return color(index) + ' ' + start + '% ' + offset + '%'
  }).join(', ')
})

function stroke(item, index) {
  if (props.chart.kind === 'od') return color(index)
  if (props.chart.kind !== 'heatmap') return '#087f77'
  const level = item.count / maximum.value
  return level >= .75 ? '#c74b2f' : level >= .5 ? '#e29523' : level >= .25 ? '#159c91' : '#7bb6df'
}
function line(item) {
  if (props.chart.kind !== 'od') return 'M' + item.points.join(' L')
  const [[x, y], [u, v]] = item.points
  // Opposite OD directions curve to opposite sides of the chord.
  return 'M' + [x,y] + ' Q' + [(x+u)/2 + (v-y)*.12, (y+v)/2 - (u-x)*.12] + ' ' + [u,v]
}
</script>

<template>
  <figure v-if="items.length || chart.kind === 'mix'" class="demand-chart">
    <figcaption>{{ chart.title }}</figcaption>
    <template v-if="isMap">
      <svg class="map" viewBox="0 0 440 220" role="img" :aria-label="chart.title">
        <defs>
          <marker :id="arrowId" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="4" markerHeight="4" orient="auto">
            <path d="M0 0 L10 5 L0 10 Z" fill="#23495b" />
          </marker>
        </defs>
        <g fill="none" stroke-linecap="round" stroke-linejoin="round">
          <polyline v-for="(points,i) in chart.context" :key="i" :points="points.join(' ')" stroke="#dce3e9" stroke-width="1.4" />
          <path v-for="(item,i) in items" :key="i" :d="line(item)" :stroke="stroke(item, i)"
            :stroke-width="chart.kind === 'route' ? 3 : 1.6 + 2.4 * item.count / maximum"
            :marker-end="['route','od'].includes(chart.kind) ? 'url(#' + arrowId + ')' : null">
            <title>{{ item.label }}{{ chart.kind === 'route' ? '' : ' · ' + item.count + ' 辆' }}</title>
          </path>
        </g>
        <template v-if="chart.kind === 'route'">
          <circle :cx="items[0].points[0][0]" :cy="items[0].points[0][1]" r="5" fill="#087f77" stroke="white" />
          <circle :cx="items.at(-1).points.at(-1)[0]" :cy="items.at(-1).points.at(-1)[1]" r="5" fill="#c74b2f" stroke="white" />
        </template>
        <text x="418" y="18" fill="#536577" font-size="10">北↑</text>
      </svg>
      <div v-if="chart.kind === 'heatmap'" class="key">少 <i class="scale"></i> 多 · 最高 {{ maximum }} 辆</div>
      <div v-else-if="chart.kind === 'route'" class="key"><i style="background:#087f77"></i> 起点 <i style="background:#c74b2f"></i> 终点</div>
      <div v-else class="key">
        <span v-for="(item,i) in items.slice(0,10)" :key="i"><i :style="{background:stroke(item,i)}"></i>{{ item.label }} · {{ item.count }} 辆</span>
        <span v-if="items.length>10">图例仅列前 10 段</span>
      </div>
    </template>
    <template v-else-if="chart.kind === 'bars'">
      <div class="bars">
        <div v-for="(item,i) in items" :key="i" :title="item.label + ' 秒 · ' + item.count + ' 辆'">
          <span v-if="items.length <= 12">{{ item.count }}</span>
          <i :style="{height: 100*item.count/maximum + '%'}"></i>
          <small v-if="items.length <= 5">{{ item.label }}</small>
        </div>
      </div>
      <div v-if="items.length>5" class="ends"><span>{{ items[0].label }}</span><span>最高 {{ maximum }} 辆</span><span>{{ items.at(-1).label }}</span></div>
    </template>
    <div v-else-if="chart.kind === 'mix'" class="mix">
      <div v-for="group in mixes" :key="group.label">
        <strong>{{ group.label }}</strong>
        <div class="track"><i v-for="(item,i) in group.items" :key="i" :style="{background:color(i),width:item.percent+'%'}"></i></div>
        <div class="key"><span v-for="(item,i) in group.items" :key="i"><i :style="{background:color(i)}"></i>{{ className(item.name) }} · {{ item.count }} 辆（{{ item.percent.toFixed(1) }}%）</span></div>
      </div>
    </div>
    <div v-else class="shares">
      <div v-if="chart.kind === 'donut'" class="ring" :style="{background:'conic-gradient(' + ring + ')'}">
        <strong>{{ total }} 辆</strong>
      </div>
      <div class="rows">
        <div v-for="(item,i) in items" :key="i" class="row">
          <span v-if="chart.kind === 'turns'" class="arrow" :style="{color:color(i)}">{{ arrows[item.label] || '·' }}</span>
          <i v-else :style="{background:color(i)}"></i>
          <span>{{ chart.kind === 'donut' ? className(item.label) : item.label }}</span>
          <div v-if="chart.kind === 'turns'" class="track"><i :style="{background:color(i),width:share(item.count)}"></i></div>
          <span>{{ item.count }} {{ chart.kind === 'turns' ? '车次' : '辆' }}</span>
          <strong>{{ share(item.count) }}</strong>
        </div>
      </div>
    </div>
  </figure>
</template>

<style scoped>
.demand-chart { margin:10px 0 3px; padding:12px; background:white; border-radius:8px; border:1px solid var(--border); font-size:12px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
figcaption { font-weight:600; margin-bottom:10px; }
.map { display:block; width:100%; max-height:255px; border-radius:5px; background:#f6f9fb; }
.map path:hover { stroke-width:5; }
.key, .key span, .row, .shares, .ends { display:flex; align-items:center; gap:6px; }
.key, .ends { flex-wrap:wrap; color:#536577; font-size:11px; margin-top:8px; }
.key span { margin-right:6px; }
i { display:block; width:9px; height:9px; border-radius:2px; flex:none; }
.scale { width:88px; background:linear-gradient(to right,#7bb6df 25%,#159c91 25% 50%,#e29523 50% 75%,#c74b2f 75%); }
.shares { justify-content:center; flex-wrap:wrap; gap:18px; }
.ring, .ring strong { display:grid; place-items:center; border-radius:50%; }
.ring { width:112px; height:112px; }
.ring strong { background:white; width:78px; height:78px; }
.rows { flex:1 1 175px; min-width:0; }
.row { line-height:1.85; }
.row > span:nth-child(2) { margin-right:auto; }
.row strong { width:52px; text-align:right; }
.arrow { font-size:22px; font-weight:bold; line-height:1.3; }
.track { display:flex; overflow:hidden; height:9px; background:#edf2f5; border-radius:4px; }
.track i { border-radius:0; }
.row .track { flex:1; }
.mix > div + div { margin-top:14px; }
.mix .track { margin-top:6px; }
.bars { display:flex; height:134px; gap:2px; padding-top:18px; margin-bottom:20px; border-bottom:1px solid #ced8e1; }
.bars div { flex:1; min-width:0; display:flex; flex-direction:column; justify-content:flex-end; align-items:center; position:relative; }
.bars i { background:#148b81; width:84%; max-width:56px; border-radius:3px 3px 0 0; }
.bars i:hover { background:#11675f; }
.bars small { position:absolute; top:100%; text-align:center; margin-top:4px; color:#536577; }
.ends { justify-content:space-between; margin-top:-14px; }
</style>
