<script setup>
import { computed, ref } from 'vue'
import ResourceCard from './ResourceCard.vue'
const props = defineProps({ resources: Array, categories: Array, jobs: Array, busy: Boolean, loading: Boolean, error: String, canceling: Object, downloading: String, disabled: Boolean })
defineEmits(['send', 'download', 'cancel', 'inspect','preview','bundle'])
const activeType = ref('network')
const category = computed(() => props.categories.find((item) => item.type === activeType.value) ?? props.categories[0])
const visibleResources = computed(() => props.resources.filter((item) => item.type === activeType.value || activeType.value==='demand' && item.type==='demand_input'))
</script>

<template>
  <aside class="sidebar" aria-label="仿真资源">
    <header class="sidebar-header"><h2>仿真资源</h2></header>
    <div class="tabs" role="tablist" aria-label="资源分类"><button v-for="item in categories" :id="`tab-${item.type}`" :key="item.type" type="button" role="tab" class="tab-button" :class="{ active: activeType === item.type }" :aria-selected="activeType === item.type" aria-controls="resource-list" @click="activeType = item.type">{{ item.label }}</button></div>
    <p v-if="error" class="sidebar-error" role="alert">{{ error }}</p>
    <div id="resource-list" class="sidebar-list" role="tabpanel" :aria-labelledby="`tab-${category.type}`">
      <p v-if="loading && !visibleResources.length" class="sidebar-empty">正在加载资源…</p>
      <p v-else-if="!visibleResources.length" class="sidebar-empty">{{ category.empty }}</p>
      <ResourceCard v-for="resource in visibleResources" :key="`${resource.type}:${resource.id}`" :resource="resource" :category="category" :busy="busy" :disabled="disabled" :downloading="downloading" @send="$emit('send', $event)" @download="(resource, kind) => $emit('download', resource, kind)" @preview="$emit('preview',$event)" @bundle="(resource,style)=>$emit('bundle',resource,style)" />
    </div>
  </aside>
</template>
