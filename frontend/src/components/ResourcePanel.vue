<script setup>
import { computed, ref } from 'vue'
import { displayValue, jobId } from '../api.js'
import { JOB_STATUSES } from '../resources.js'
import ResourceCard from './ResourceCard.vue'
const props = defineProps({ resources: Array, categories: Array, jobs: Array, busy: Boolean, loading: Boolean, error: String, canceling: Object, downloading: String, disabled: Boolean })
defineEmits(['send', 'download', 'cancel', 'inspect'])
const activeType = ref('network')
const category = computed(() => props.categories.find((item) => item.type === activeType.value) ?? props.categories[0])
const visibleResources = computed(() => props.resources.filter((item) => item.type === activeType.value))
const visibleJobs = computed(() => props.jobs.filter((job) => (job.resource_type || 'network') === activeType.value))
const statuses = JOB_STATUSES
function stage(job) {
  const progress = job.progress
  if (typeof progress === 'string' && !/^\d+(\.\d+)?%?$/.test(progress)) return progress
  if (progress && typeof progress === 'object') return progress.stage || progress.message || progress.phase || job.message || '等待阶段更新'
  return job.message || ({ PENDING: '等待后端调度', RUNNING: '后端正在生成路网', SUCCESS: '产物已生成', FAILED: '请查看错误信息', CANCELED: '任务已停止' })[job.status] || '等待状态更新'
}
</script>

<template>
  <aside class="sidebar" aria-label="仿真资源">
    <header class="sidebar-header"><h2>仿真资源</h2></header>
    <div class="tabs" role="tablist" aria-label="资源分类"><button v-for="item in categories" :id="`tab-${item.type}`" :key="item.type" type="button" role="tab" class="tab-button" :class="{ active: activeType === item.type }" :aria-selected="activeType === item.type" aria-controls="resource-list" @click="activeType = item.type">{{ item.label }}</button></div>
    <p v-if="error" class="sidebar-error" role="alert">{{ error }}</p>
    <div id="resource-list" class="sidebar-list" role="tabpanel" :aria-labelledby="`tab-${category.type}`">
      <p v-if="loading && !visibleResources.length && !visibleJobs.length" class="sidebar-empty">正在加载资源…</p>
      <p v-else-if="!visibleResources.length && !visibleJobs.length" class="sidebar-empty">{{ category.empty }}</p>
      <ResourceCard v-for="resource in visibleResources" :key="`${resource.type}:${resource.id}`" :resource="resource" :category="category" :busy="busy" :disabled="disabled" :downloading="downloading" @send="$emit('send', $event)" @download="(resource, kind) => $emit('download', resource, kind)" />
      <details v-if="visibleJobs.length" class="resource-jobs"><summary>任务记录（{{ visibleJobs.length }}）</summary>
        <article v-for="job in visibleJobs" :key="jobId(job)" class="job-card">
          <div class="row-between"><strong class="truncate" :title="String(jobId(job))">{{ job.parameters?.network_name || jobId(job) }}</strong><span class="status-badge" :class="job.status?.toLowerCase()">{{ statuses[job.status] || job.status }}</span></div>
          <p class="job-stage">{{ stage(job) }}</p><p v-if="job.error" class="error">{{ displayValue(job.error) }}</p>
          <div class="actions"><button type="button" class="text-button" :disabled="disabled" @click="$emit('inspect', job)">刷新详情</button><button v-if="['PENDING', 'RUNNING'].includes(job.status)" type="button" class="text-button danger" :disabled="canceling[jobId(job)] || disabled" @click="$emit('cancel', job)">{{ canceling[jobId(job)] ? '取消中…' : '取消任务' }}</button></div>
        </article>
      </details>
    </div>
  </aside>
</template>
