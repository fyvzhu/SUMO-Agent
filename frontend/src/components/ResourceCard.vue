<script setup>
import { resourceTitle, resourceLabel } from '../resources.js'
import { displayValue } from '../api.js'
const props = defineProps({ resource: Object, category: Object, busy: Boolean, disabled: Boolean, downloading: String })
defineEmits(['send', 'download','preview','bundle'])
const files = { network: 'SUMO 路网 .net.xml', routes:'车流路线 .rou.xml',osm: 'OSM 原始数据 .osm.xml', poly:'环境背景 .poly.xml',metadata: '元数据 .json', log: '生成日志' }
const levels={light:'轻',medium:'中',heavy:'重',unobserved:'未形成可观测负载'}
</script>

<template>
  <article class="sidebar-card">
    <div class="resource-preview" aria-hidden="true">{{ category.symbol }}</div>
    <div class="card-title">{{ resourceTitle(resource) }}</div>
    <div class="card-meta">{{ resourceLabel(resource.type) }}编号：{{ resource.id }}</div>
    <div class="card-meta"><span class="status-badge success">{{resource.type==='demand_input'?'输入数据':resource.parameters?.network_type==='uploaded'?'本地上传':'已生成'}}</span></div>
    <div v-if="resource.type === 'network'" class="card-meta">节点 {{ displayValue(resource.metadata?.nodes) }} · 道路 {{ displayValue(resource.metadata?.edges) }}</div>
    <div v-if="resource.type==='demand'" class="card-meta">车辆 {{displayValue(resource.metadata?.vehicle_count)}} · 时段 {{displayValue(resource.metadata?.begin)}}–{{displayValue(resource.metadata?.end)}} 秒</div>
    <div v-if="resource.type==='demand'" class="card-meta">源路网：{{resource.source_filename || resource.parameters?.network_id || '—'}}</div>
    <template v-if="resource.type==='demand' && resource.metadata?.target_level">
      <div class="card-meta">目标 {{levels[resource.metadata.target_level]}} · 实测 {{levels[resource.metadata.achieved_level]}} · {{resource.metadata.target_met?'已达到':'未达到目标'}}</div>
      <div class="card-meta">计划 {{resource.metadata.load_metrics?.planned}} · 已进入 {{resource.metadata.load_metrics?.inserted}} · 已完成 {{resource.metadata.load_metrics?.completed}}</div>
      <div class="card-meta">等待发车 {{resource.metadata.load_metrics?.waiting_to_depart}} · 全网平均排队总长 {{resource.metadata.load_metrics?.mean_queue_m?.toFixed(1)}} 米</div>
      <div class="card-meta">平均速度 {{resource.metadata.load_metrics?.mean_speed_mps?.toFixed(1)}} 米/秒 · 已发车平均延迟 {{resource.metadata.load_metrics?.mean_depart_delay_s?.toFixed(1)}} 秒</div>
      <div v-if="resource.metadata.load_metrics?.waiting_to_depart" class="card-meta">尚未发车平均延迟 {{resource.metadata.load_metrics?.mean_pending_depart_delay_s?.toFixed(1)}} 秒</div>
    </template>
    <div v-if="resource.type==='demand_input'" class="card-meta">角色 {{resource.role}} · 记录 {{resource.records}}</div>
    <button type="button" class="secondary-button full-width" :disabled="busy || disabled || !category.sendable" @click="$emit('send', resource)">发送{{ resource.type==='demand_input'?'输入数据':category.label }}</button>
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
