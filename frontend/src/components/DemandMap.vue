<script setup>
import { useId } from 'vue'
import { color, useSeries } from './chartSeries.js'
const props = defineProps({ chart: { type: Object, required: true } })
const { items, maximum } = useSeries(props)
const arrowId = useId()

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

<style scoped>
.map { display:block; width:100%; max-height:255px; border-radius:5px; background:#f6f9fb; }
.map path:hover { stroke-width:5; }
.key, .key span { display:flex; align-items:center; gap:6px; }
.key { flex-wrap:wrap; color:#536577; font-size:11px; margin-top:8px; }
.key span { margin-right:6px; }
i { display:block; width:9px; height:9px; border-radius:2px; flex:none; }
.scale { width:88px; background:linear-gradient(to right,#7bb6df 25%,#159c91 25% 50%,#e29523 50% 75%,#c74b2f 75%); }
</style>
