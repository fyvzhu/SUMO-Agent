import { computed } from 'vue'

const colors = ['#087f77', '#4369be', '#ca7325', '#8656aa', '#b6476a', '#548034',
  '#337e9a', '#6658b8', '#925536', '#a05a85', '#6a7883']
export const color = i => colors[i % colors.length]

export function useSeries(props) {
  const items = computed(() => props.chart.items || [])
  const maximum = computed(() => Math.max(1, ...items.value.map(i => i.count)))
  return { items, maximum }
}
