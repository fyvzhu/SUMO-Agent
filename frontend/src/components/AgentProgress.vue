<script setup>
import { computed } from 'vue'

const props = defineProps({ progress: Object, pending: Boolean })
const steps = computed(() => props.progress?.steps ?? [])
const heading = computed(() => {
  if (!props.pending) return '处理用时 ' + Math.max(0.1, props.progress.elapsed_ms / 1000).toFixed(1) + ' 秒'
  if (props.progress?.current) return '正在' + props.progress.current + '…'
  return steps.value.length ? '正在思考下一步…' : '正在思考…'
})
</script>

<template>
  <details v-if="steps.length || progress?.current" class="agent-progress">
    <summary>
      <span :class="{ 'progress-pulse': pending }">{{ heading }}</span>
      <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
        <path d="m5 3 4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    </summary>
    <ol aria-label="本轮处理记录">
      <li v-for="(step, i) in steps" :key="i" :class="step.status">
        <span class="step-mark" aria-hidden="true">{{ step.status === 'done' ? '✓' : step.status === 'failed' ? '×' : '○' }}</span>
        <span class="sr-only">{{ step.status === 'done' ? '完成' : step.status === 'failed' ? '失败' : '待处理' }}</span>
        {{ step.title }}<span v-if="step.detail"> · {{ step.detail }}</span>
      </li>
      <li v-if="pending && progress.current">{{ heading }}</li>
    </ol>
  </details>
  <span v-else-if="pending" class="progress-pulse">{{ heading }}</span>
</template>
