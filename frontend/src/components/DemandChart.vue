<script setup>
import { computed } from 'vue'
import DemandMap from './DemandMap.vue'
import MetricsChart from './MetricsChart.vue'

const props = defineProps({ chart: { type: Object, required: true } })
const isMap = computed(() => ['heatmap', 'edge', 'route', 'od'].includes(props.chart.kind))
</script>

<template>
  <figure v-if="chart.items?.length || chart.kind === 'mix'" class="demand-chart">
    <figcaption>{{ chart.title }}</figcaption>
    <DemandMap v-if="isMap" :chart="chart" />
    <MetricsChart v-else :chart="chart" />
  </figure>
</template>

<style scoped>
.demand-chart { margin:10px 0 3px; padding:12px; background:white; border-radius:8px; border:1px solid var(--border); font-size:12px; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
figcaption { font-weight:600; margin-bottom:10px; }
</style>
