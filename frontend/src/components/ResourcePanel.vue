<script setup>
import { computed, ref } from 'vue'
import { groupResources } from '../resources.js'
import ResourceFiles from './ResourceFiles.vue'
import ResourceCard from './ResourceCard.vue'
const props = defineProps({ resources: Array, categories: Array, jobs: Array, busy: Boolean, loading: Boolean, error: String, downloading: String, disabled: Boolean })
defineEmits(['send', 'download', 'preview','bundle'])
const activeType = ref('network')
const category = computed(() => props.categories.find((item) => item.type === activeType.value) ?? props.categories[0])
const grouped = computed(() => groupResources(props.resources, activeType.value))
const emptyMessage = computed(() => {
  if (activeType.value === 'network' && props.resources.some(item => item.type === 'network')) {
    return '上传的路网可在对应车流的“资源文件”中查看。'
  }
  return category.value.empty
})
</script>

<template>
  <aside class="sidebar" aria-label="仿真资源">
    <header class="sidebar-header"><h2>仿真资源</h2></header>
    <div class="tabs" role="tablist" aria-label="资源分类"><button v-for="item in categories" :id="`tab-${item.type}`" :key="item.type" type="button" role="tab" class="tab-button" :class="{ active: activeType === item.type }" :aria-selected="activeType === item.type" aria-controls="resource-list" @click="activeType = item.type">{{ item.label }}</button></div>
    <p v-if="error" class="sidebar-error" role="alert">{{ error }}</p>
    <div id="resource-list" class="sidebar-list" role="tabpanel" :aria-labelledby="`tab-${category.type}`">
      <p v-if="loading && !grouped.cards.length && !grouped.unlinked.length" class="sidebar-empty">正在加载资源…</p>
      <p v-else-if="!grouped.cards.length && !grouped.unlinked.length" class="sidebar-empty">{{ emptyMessage }}</p>
      <ResourceCard v-for="resource in grouped.cards" :key="`${resource.type}:${resource.id}`" :resource="resource" :category="category" :busy="busy" :disabled="disabled" :downloading="downloading" @send="$emit('send', $event)" @download="(resource, kind) => $emit('download', resource, kind)" @preview="$emit('preview',$event)" @bundle="(resource,style)=>$emit('bundle',resource,style)" />
      <ResourceFiles v-if="grouped.unlinked.length" :key="activeType" :inputs="grouped.unlinked" :busy="busy"
        :disabled="disabled" :downloading="downloading" @send="$emit('send',$event)" @preview="$emit('preview',$event)"
        @download="(file,kind) => $emit('download',file,kind)" @bundle="(file,style) => $emit('bundle',file,style)" />
    </div>
  </aside>
</template>
