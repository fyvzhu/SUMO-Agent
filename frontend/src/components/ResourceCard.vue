<script setup>
import { computed } from 'vue'
import { resourceTitle, resourceLabel } from '../resources.js'
import { displayValue } from '../api.js'
const props = defineProps({ resource: Object, category: Object, busy: Boolean, disabled: Boolean, downloading: String })
defineEmits(['send', 'download','preview','bundle'])
const files = { network: 'SUMO 路网 .net.xml', routes:'车流路线 .rou.xml',osm: 'OSM 原始数据 .osm.xml', poly:'环境背景 .poly.xml',
  taz:'交通分区 .taz.xml', zones_geojson:'行政区边界 .geojson', zones_shp:'行政区 Shapefile .zip',
  zone_ids:'分区编号与名称 .csv', metadata: '元数据 .json', log: '生成日志' }
const od = computed(() => {
  const { type, metadata, parameters } = props.resource
  return type === 'demand' && (metadata?.method ?? parameters?.method) === 'od_pair' ? parameters : null
})
const levels={light:'轻',medium:'中',heavy:'重',unobserved:'未形成可观测负载'}
const sourceDemand = computed(() => props.resource.type === 'demand_input' && props.resource.role === 'source_demand')
const status = computed(() => {
  const resource = props.resource
  if (sourceDemand.value) return '车流文件'
  if (resource.type === 'demand_input') return '输入数据'
  if (resource.parameters?.network_type === 'uploaded') return '本地上传'
  if (resource.type === 'demand' && resource.metadata?.method === 'edit') return '已修改'
  return '已生成'
})
</script>

<template>
  <article class="sidebar-card">
    <div class="resource-preview" aria-hidden="true">{{ category.symbol }}</div>
    <div class="card-title">{{ resourceTitle(resource) }}</div>
    <div class="card-meta">{{ resourceLabel(resource.type) }}编号：{{ resource.id }}</div>
    <div class="card-meta"><span class="status-badge success">{{ status }}</span></div>
    <div v-if="resource.type === 'network'" class="card-meta">节点 {{ displayValue(resource.metadata?.nodes) }} · 道路 {{ displayValue(resource.metadata?.edges) }}</div>
    <template v-if="od">
      <div v-if="od.inputs?.edge_od" class="card-meta">指定起终点（Edge ID）：{{ resource.metadata?.traffic_validation?.input_records }} 组 OD</div>
      <div v-else class="card-meta">指定起终点（Edge ID）：{{ od.origin }} → {{ od.destination }}</div>
      <div v-if="od.via_edge_ids?.length" class="card-meta">途经道路：{{ od.via_edge_ids.join(' → ') }}</div>
      <div v-if="od.rate_vph != null" class="card-meta">小时流率：{{ od.rate_vph }} 辆/小时</div>
    </template>
    <div v-if="resource.type==='demand'" class="card-meta"><template v-if="od?.vehicle_count != null">车辆总数：{{ od.vehicle_count }} 辆</template><template v-else>计划车辆 {{displayValue(resource.metadata?.vehicle_count)}}</template><template v-if="resource.metadata?.begin != null && resource.metadata?.end != null"> · 时段 {{resource.metadata.begin}}–{{resource.metadata.end}} 秒</template></div>
    <div v-if="resource.type==='demand'" class="card-meta">源路网：{{resource.source_filename || resource.parameters?.network_id || '—'}}</div>
    <template v-if="resource.type==='demand' && !od && resource.metadata?.target_level">
      <div class="card-meta">目标 {{levels[resource.metadata.target_level]}} · 实测 {{levels[resource.metadata.achieved_level]}} · {{resource.metadata.target_met?'已达到':'未达到目标'}}</div>
      <div class="card-meta">计划 {{resource.metadata.load_metrics?.planned}} · 已进入 {{resource.metadata.load_metrics?.inserted}} · 已完成 {{resource.metadata.load_metrics?.completed}}</div>
      <div class="card-meta">等待发车 {{resource.metadata.load_metrics?.waiting_to_depart}} · 全网平均排队总长 {{resource.metadata.load_metrics?.mean_queue_m?.toFixed(1)}} 米</div>
      <div class="card-meta">平均速度 {{resource.metadata.load_metrics?.mean_speed_mps?.toFixed(1)}} 米/秒 · 已发车平均延迟 {{resource.metadata.load_metrics?.mean_depart_delay_s?.toFixed(1)}} 秒</div>
      <div v-if="resource.metadata.load_metrics?.waiting_to_depart" class="card-meta">尚未发车平均延迟 {{resource.metadata.load_metrics?.mean_pending_depart_delay_s?.toFixed(1)}} 秒</div>
    </template>
    <div v-if="sourceDemand" class="card-meta">车流记录 {{ displayValue(resource.records) }} 条</div>
    <div v-else-if="resource.type==='demand_input'" class="card-meta">角色 {{resource.role === 'edge_od' ? 'Edge OD 数据' : resource.role}} · 记录 {{resource.records}}</div>
    <button type="button" class="secondary-button full-width" :disabled="busy || disabled || !category.sendable" @click="$emit('send', resource)">发送{{ resource.type==='demand_input' && !sourceDemand ? '输入数据' : category.label }}</button>
    <button v-if="resource.type==='demand_input'" type="button" class="file-button" :disabled="disabled || !!downloading" @click="$emit('download',resource,'original')">下载输入文件</button>
    <div v-if="resource.type==='network'" class="resource-view-actions">
      <button type="button" :disabled="disabled" @click="$emit('preview',{network_id:resource.id,operation:'network',stage:'actual',title:'查看路网'})">查看路网</button>
      <button v-if="resource.parameters?.parent_network_id && resource.parameters?.network_type==='edited'" type="button" :disabled="disabled" @click="$emit('preview',{network_id:resource.id,operation:'diff',other_network_id:resource.parameters.parent_network_id,stage:'actual',title:'实际修改前后对比'})">对比原版本</button>
    </div>
    <details v-if="resource.artifacts?.length" class="resource-files">
      <summary>资源文件</summary>
      <button v-for="kind in resource.artifacts" :key="kind" type="button" class="file-button" :disabled="disabled || !!downloading" @click="$emit('download', resource, kind)">{{ files[kind] || kind }} <span>{{ downloading === `${resource.id}:${kind}` ? '下载中…' : '↓' }}</span></button>
      <button v-if="resource.type==='network'" type="button" class="file-button" :disabled="disabled" @click="$emit('bundle',resource,'simple')">下载简洁查看包</button>
      <button v-if="resource.artifacts.includes('poly')" type="button" class="file-button" :disabled="disabled" @click="$emit('bundle',resource,'context')">下载背景查看包</button>
    </details>
  </article>
</template>
