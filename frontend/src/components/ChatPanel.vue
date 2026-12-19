<script setup>
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import sumoIcon from '../assets/SUMO_icon2.png'
import userIcon from '../../../frontend_materials/用户.png'
import { resourceLabel } from '../resources.js'
import DemandChart from './DemandChart.vue'
const props = defineProps({ messages: Array, draft: String, userId: String, resourceLoading: Boolean, busy: Boolean, loading: Boolean, disabled: Boolean, error: String, failed: Object, activeInteractionId: String })
const emit = defineEmits(['update:draft', 'send', 'upload', 'retry', 'reload', 'refresh', 'user-change', 'preview'])
const userDraft = ref(props.userId)
watch(() => props.userId, (value) => { userDraft.value = value })
function changeUser() { emit('user-change', userDraft.value.trim()) }
const container = ref(null)
const copied = ref('')
const copyError = ref('')
let copyTimer
onUnmounted(() => clearTimeout(copyTimer))
const uploadInputs = new Map()
function isActive(message) {
  return !!props.activeInteractionId && props.activeInteractionId===message.interaction?.id
}
function uploadDisabled(message) {
  return props.busy || props.disabled || props.loading || !isActive(message)
}
function selectFile(event, message) {
  const parts = Array.from(event.target.files || [])
  const file = parts.length > 1 ? parts : parts[0]
  event.target.value = ''
  if (file && !uploadDisabled(message)) emit('upload', { file, upload: message.upload })
}

const turns = computed(() => {
  const result = []
  for (const message of props.messages) {
    if (message.role === 'divider') { result.push({ divider: true, id: message.id, text: message.text }); continue }
    if (message.role === 'user' || !result.length || result.at(-1).divider) result.push({ id: message.id, messages: [] })
    result.at(-1).messages.push(message)
  }
  return result
})
watch(() => [props.messages.length, props.busy], async () => {
  await nextTick()
  if (container.value) container.value.scrollTop = container.value.scrollHeight
})
async function copy(message) {
  copyError.value = ''
  try {
    await navigator.clipboard.writeText([message.text, message.object ? JSON.stringify(message.object, null, 2) : ''].filter(Boolean).join('\n'))
    clearTimeout(copyTimer)
    copied.value = message.id
    copyTimer = setTimeout(() => { copied.value = '' }, 1500)
  } catch {
    clearTimeout(copyTimer)
    copied.value = ''
    copyError.value = '复制失败，请检查浏览器剪贴板权限，或手动选择消息文字。'
  }
}
function submit(event) {
  if (event?.isComposing || event?.shiftKey) return
  event?.preventDefault()
  if (!props.busy && !props.disabled && !props.loading && props.draft.trim()) emit('send', { text: props.draft.trim() })
}
</script>

<template>
  <main class="chat-card">
    <header class="chat-header">
      <div class="header-content">
        <div class="header-info"><h1>SUMO 智能交通仿真平台</h1>
          <div class="service-info"><div class="service-avatar-wrapper"><img :src="sumoIcon" class="service-avatar" alt="SUMO Agent" /><span class="status-indicator"></span></div><div class="service-details"><span class="service-name">SUMO Agent</span><span class="service-status">在线</span></div></div>
        </div>
      </div>
    </header>
    <section class="controls"><label class="field" for="user-id"><span>user_id</span><div class="field-row"><input id="user-id" v-model="userDraft" type="text" placeholder="local-user" maxlength="128" :disabled="busy || loading" @change="changeUser" @keydown.enter.prevent="changeUser" /><button type="button" class="secondary-button" :disabled="resourceLoading || disabled" @click="$emit('refresh')">{{ resourceLoading ? '加载中…' : '刷新资源列表' }}</button></div></label></section>
    <section ref="container" class="messages" role="log" aria-label="对话记录" :aria-busy="loading || busy">
      <p v-if="loading" class="empty">正在加载对话历史…</p>
      <template v-for="turn in turns" :key="turn.id">
        <div v-if="turn.divider" class="history-divider">{{ turn.text || '以上为历史消息' }}</div>
        <article v-else class="turn-card">
          <div v-for="message in turn.messages" :key="message.id" class="turn-section" :class="message.role === 'user' ? 'user-section' : 'bot-section'">
            <div class="section-header"><div class="avatar-wrapper"><img v-if="message.role === 'user'" :src="userIcon" class="user-avatar" alt="用户" /><img v-else :src="sumoIcon" class="avatar" alt="SUMO Agent" /></div><span v-if="message.role !== 'user'" class="agent-name">SUMO Agent</span><span v-if="message.pending" class="muted tiny">发送中</span><span v-if="message.failed" class="danger tiny">发送失败</span></div>
            <div class="turn-bubble" :class="message.role === 'user' ? 'user-bubble' : 'bot-bubble'">
              <div class="bot-text-row"><p v-if="message.text" class="message-text">{{ message.text }}</p><button v-if="message.role !== 'user'" type="button" class="copy-button" :title="copied === message.id ? '已复制' : '复制文字'" @click="copy(message)">{{ copied === message.id ? '✓' : '📋' }}</button></div>
              <DemandChart v-if="message.role === 'assistant' && message.chart" :chart="message.chart" />
                <div v-if="message.object && message.object.type !== 'job'" class="object-card"><span class="object-card-badge">{{ resourceLabel(message.object.type) }}</span><strong>{{ message.object.title || message.object.id }}</strong><code>{{ message.object.id }}</code><details><summary>查看详情</summary><pre>{{ JSON.stringify(message.object, null, 2) }}</pre></details></div>
            </div>
            <div v-if="isActive(message) && message.interaction.files?.length" class="flow-controls">
              <div class="flow-files">
                <span v-for="item in message.interaction.files" :key="item.label">{{ item.label }} · {{ item.provided?'已提供':'待提供' }}</span>
              </div>
            </div>
            <button v-if="message.visualization" type="button" class="secondary-button preview-button" :disabled="disabled" @click="$emit('preview',message.visualization)">{{ message.visualization.title || '查看路网预览' }}</button>
            <div v-if="message.role === 'assistant' && message.upload?.task_id" class="message-upload">
              <input :ref="(element) => element ? uploadInputs.set(message.id, element) : uploadInputs.delete(message.id)" type="file" :multiple="message.upload.multiple" hidden tabindex="-1" :aria-label="message.upload.label || '上传文件'" :accept="message.upload.accept || '.geojson,.json,.csv,.zip'" :disabled="uploadDisabled(message)" @change="selectFile($event, message)" />
              <button type="button" class="secondary-button upload-button" :disabled="uploadDisabled(message)" @click="uploadInputs.get(message.id)?.click()">{{ message.upload.label || '上传文件' }}</button>
              <span v-if="!isActive(message)" class="muted tiny">此上传入口已失效</span>
            </div>
          </div>
        </article>
      </template>
    </section>
    <div v-if="busy" class="typing-indicator" role="status"><img :src="sumoIcon" class="avatar" alt="" /><span>SUMO Agent 正在输入…</span></div>
    <div v-if="error || copyError" class="chat-error" role="alert"><p class="error">{{ error || copyError }}</p><button v-if="failed" type="button" class="text-button" :disabled="busy || disabled || loading" @click="$emit('retry')">重试上次发送</button><button v-else-if="error" type="button" class="text-button" :disabled="busy || disabled || loading" @click="$emit('reload')">重新加载历史</button></div>
    <form class="composer" @submit.prevent="submit()"><label class="sr-only" for="message-input">询问 SUMO Agent</label><input id="message-input" :value="draft" :disabled="busy || disabled || loading" type="text" placeholder="询问 SUMO Agent" @input="$emit('update:draft', $event.target.value)" @keydown.enter="submit" /><button type="submit" :disabled="busy || disabled || loading || !draft.trim()">{{ busy ? '发送中…' : '发送' }}</button></form>
  </main>
</template>
