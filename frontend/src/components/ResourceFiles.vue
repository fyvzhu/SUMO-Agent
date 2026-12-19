<script setup>
import { computed, ref } from 'vue'
import { formatTime, inputLabel, isUpload, networkPreview, resourceAction, resourceTitle } from '../resources.js'

const props = defineProps({ resource: Object, inputs: Array, busy: Boolean, disabled: Boolean, downloading: String })
defineEmits(['send', 'download', 'bundle', 'preview'])
function sendLabel(file) {
  if (file.type === 'network') return '发送路网'
  return file.type === 'demand' || file.role === 'source_demand' ? '发送车流' : '发送输入数据'
}
function downloadKind(file) {
  return file.type === 'network' ? 'network' : file.type === 'demand' ? 'routes' : 'original'
}
const titles = {
  network: 'SUMO 路网 .net.xml', routes: '车流路线 .rou.xml', osm: 'OSM 原始数据 .osm.xml',
  poly: '环境背景 .poly.xml', metadata: '元数据 .json', log: '生成日志',
  taz: '交通分区 .taz.xml', zones_geojson: '行政区边界 .geojson',
  zones_shp: '行政区 Shapefile .zip', zone_ids: '分区编号与名称 .csv',
}
const zones = new Set(['taz', 'zones_geojson', 'zones_shp', 'zone_ids'])
const groups = computed(() => {
  const resource = props.resource
  if (!resource) return []
  const kinds = resource.artifacts ?? []
  return [
    { title: '生成文件', kinds: kinds.filter(kind => !zones.has(kind)) },
    { title: '交通分区文件', kinds: kinds.filter(kind => zones.has(kind)) },
  ].filter(group => group.kinds.length)
})
const copyState = ref({})
async function copyId(id) {
  try {
    await navigator.clipboard.writeText(id)
    copyState.value = { [id]: '已复制' }
  } catch { copyState.value = { [id]: '请手动复制' } }
}
</script>

<template>
  <details class="resource-files">
    <summary>{{ resource ? '资源文件' : `未关联的输入文件（${inputs.length}）` }}</summary>
    <div v-if="resource" class="card-meta resource-id">
      编号：{{ resource.id }}
      <button type="button" @click="copyId(resource.id)">{{ copyState[resource.id] || '复制编号' }}</button>
    </div>
    <div v-for="group in groups" :key="group.title" class="file-group">
      <strong>{{ group.title }}</strong>
      <button v-for="kind in group.kinds" :key="kind" type="button" class="file-button"
        :disabled="disabled || !!downloading" @click="$emit('download',resource,kind)">
        {{ titles[kind] || kind }} <span>{{ downloading === `${resource.id}:${kind}` ? '下载中…' : '↓' }}</span>
      </button>
    </div>
    <template v-if="resource?.type === 'network' && resource.artifacts?.includes('network')">
      <button type="button" class="file-button" :disabled="disabled" @click="$emit('bundle',resource,'simple')">下载简洁查看包</button>
      <button v-if="resource.artifacts.includes('poly')" type="button" class="file-button" :disabled="disabled" @click="$emit('bundle',resource,'context')">下载背景查看包</button>
    </template>
    <div v-if="inputs?.length" class="file-group">
      <strong v-if="resource">输入文件</strong>
      <div v-for="file in inputs" :key="file.type + ':' + file.id" class="input-file">
        <div>{{ inputLabel(file, resource) }} · {{ resourceTitle(file) }}</div>
        <div class="card-meta">{{ resourceAction(file) }}时间：{{ formatTime(file.resource_at ?? file.created_at) }}</div>
        <div v-if="file.role === 'source_demand'" class="card-meta">车流文件记录：{{ file.records }} 条</div>
        <div class="resource-view-actions">
          <button type="button" :disabled="busy || disabled" @click="$emit('send',file)">{{ sendLabel(file) }}</button>
          <button v-if="file.type === 'network'" type="button" :disabled="disabled" @click="$emit('preview',networkPreview(file))">查看路网</button>
          <button type="button" :disabled="disabled || !!downloading" @click="$emit('download',file,downloadKind(file))">下载输入文件</button>
        </div>
        <details v-if="isUpload(file) && (file.type === 'network' || file.role === 'source_demand')" class="card-meta">
          <summary>文件详情</summary>
          <div v-if="file.type === 'network'">节点 {{ file.metadata?.nodes ?? '—' }} · 道路 {{ file.metadata?.edges ?? '—' }}</div>
          <div class="resource-id">编号：{{ file.id }}
            <button type="button" @click="copyId(file.id)">{{ copyState[file.id] || '复制编号' }}</button>
          </div>
          <button v-if="file.artifacts?.includes('network')" type="button" class="file-button" :disabled="disabled"
            @click="$emit('bundle',file,'simple')">下载简洁查看包</button>
        </details>
      </div>
    </div>
  </details>
</template>
