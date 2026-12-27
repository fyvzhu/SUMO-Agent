<script setup>
import { computed } from 'vue'
import ResourceFiles from './ResourceFiles.vue'
import { resourceTitle, generationMethod, formatTime, isEdit, resourceAction, networkPreview, trafficRoutePreview } from '../resources.js'
import { displayValue } from '../api.js'

const props = defineProps({ resource: Object, category: Object, busy: Boolean, disabled: Boolean, downloading: String })
defineEmits(['send', 'download', 'preview', 'bundle'])
const edited = computed(() => isEdit(props.resource))
const routePreview = computed(() => trafficRoutePreview(props.resource.id, props.resource.parameters))
const action = computed(() => resourceAction(props.resource))
const period = computed(() => {
  const { metadata = {}, parameters = {} } = props.resource
  const begin = metadata.begin ?? (edited.value ? null : parameters.begin)
  const end = metadata.end ?? (edited.value ? null : parameters.end)
  return begin != null && end != null ? `${begin}–${end} 秒` : '—'
})
</script>

<template>
  <article class="sidebar-card">
    <template v-if="resource.type === 'signal_control'">
      <strong>信号策略对比</strong>
      <p>{{ resource.parameters.lights }} 个控制器 · {{ resource.parameters.strategies.length }} 种策略</p>
      <p>{{ resource.parameters.begin }}–{{ resource.parameters.end }} 秒 · 种子 {{ resource.parameters.seeds.join(', ') }}</p>
      <a class="secondary-button" :href="'#experiment-'+resource.id">定位分析结果</a>
    </template>
    <template v-else>
      <div class="resource-preview" aria-hidden="true">{{ category.symbol }}</div>
      <div class="card-title">{{ resourceTitle(resource) }}</div>
      <div class="card-meta"><span class="status-badge">已{{ action }}</span></div>
      <div class="card-meta">
        <div>{{ action }}时间：{{ formatTime(resource.resource_at ?? resource.created_at) }}</div>
        <div>生成方式：{{ generationMethod(resource) }}</div>
        <template v-if="resource.type === 'network'">
          <div>节点数量：{{ displayValue(resource.metadata?.nodes) }} 个</div>
          <div>道路数量：{{ displayValue(resource.metadata?.edges) }} 条</div>
        </template>
        <template v-else-if="resource.type === 'demand'">
          <div>车辆总数：{{ displayValue(resource.metadata?.vehicle_count) }} 辆</div>
          <div>{{ edited ? '发车时间范围' : '时段' }}：{{ period }}</div>
          <div>源路网：{{ resource.source_filename || '—' }}</div>
        </template>
      </div>
      <button type="button" class="secondary-button full-width" :disabled="busy || disabled || !category.sendable" @click="$emit('send',resource)">添加{{ category.label }}</button>
      <div v-if="resource.type === 'network'" class="resource-view-actions">
        <button type="button" :disabled="disabled" @click="$emit('preview',networkPreview(resource))">查看路网</button>
        <button v-if="edited && resource.parameters?.parent_network_id" type="button" :disabled="disabled" @click="$emit('preview',{network_id:resource.id,operation:'diff',other_network_id:resource.parameters.parent_network_id,stage:'actual',title:'实际修改前后对比'})">对比原版本</button>
      </div>
      <button v-if="routePreview" type="button" :disabled="disabled" @click="$emit('preview',routePreview)">{{ routePreview.title }}</button>
    </template>
    <ResourceFiles :resource="resource" :inputs="resource.inputFiles" :busy="busy" :disabled="disabled" :downloading="downloading"
      @send="$emit('send',$event)" @preview="$emit('preview',$event)"
      @download="(file,kind) => $emit('download',file,kind)" @bundle="(file,style) => $emit('bundle',file,style)" />
  </article>
</template>
