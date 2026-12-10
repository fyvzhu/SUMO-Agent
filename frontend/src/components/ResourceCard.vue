<script setup>
import { resourceTitle, resourceLabel } from '../resources.js'
import { displayValue } from '../api.js'
const props = defineProps({ resource: Object, category: Object, busy: Boolean, disabled: Boolean, downloading: String })
defineEmits(['send', 'download'])
const files = { network: 'SUMO 路网 .net.xml', osm: 'OSM 原始数据 .osm.xml', metadata: '元数据 .json', log: '生成日志' }
</script>

<template>
  <article class="sidebar-card">
    <div class="resource-preview" aria-hidden="true">{{ category.symbol }}</div>
    <div class="card-title">{{ resourceTitle(resource) }}</div>
    <div class="card-meta">{{ resourceLabel(resource.type) }}编号：{{ resource.id }}</div>
    <div class="card-meta"><span class="status-badge success">已生成</span></div>
    <div v-if="resource.type === 'network'" class="card-meta">节点 {{ displayValue(resource.metadata?.nodes) }} · 道路 {{ displayValue(resource.metadata?.edges) }}</div>
    <button type="button" class="secondary-button full-width" :disabled="busy || disabled || !category.sendable" @click="$emit('send', resource)">发送{{ category.label }}</button>
    <details v-if="resource.artifacts?.length" class="resource-files">
      <summary>资源文件</summary>
      <button v-for="kind in resource.artifacts" :key="kind" type="button" class="file-button" :disabled="disabled || !!downloading" @click="$emit('download', resource, kind)">{{ files[kind] || kind }} <span>{{ downloading === `${resource.id}:${kind}` ? '下载中…' : '↓' }}</span></button>
    </details>
  </article>
</template>
