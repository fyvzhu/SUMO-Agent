<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import sumoIcon from '../assets/SUMO_icon2.png'
import { resourceLabel } from '../resources.js'
const props = defineProps({ messages: Array, draft: String, senderId: String, resourceLoading: Boolean, busy: Boolean, loading: Boolean, disabled: Boolean, error: String, failed: Object, uploadMessageId: String, canceling: Object })
const emit = defineEmits(['update:draft', 'send', 'upload', 'retry', 'reload', 'refresh', 'reset', 'sender-change', 'cancel-job'])
const senderDraft = ref(props.senderId)
watch(() => props.senderId, (value) => { senderDraft.value = value })
function changeSender() { emit('sender-change', senderDraft.value.trim()) }
const container = ref(null)
const copied = ref('')
const copyError = ref('')
const uploadInputs = new Map()
const activeUpload = computed(() => {
  if (props.uploadMessageId !== undefined) return props.messages.find((message) => message.id === props.uploadMessageId) ?? null
  const latest = props.messages.at(-1)
  return latest?.role === 'assistant' && latest.upload?.task_id ? latest : null
})
function uploadDisabled(message) {
  return props.busy || props.disabled || props.loading || activeUpload.value?.id !== message.id
}
function selectFile(event, message) {
  const file = event.target.files?.[0]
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
    copied.value = message.id
  } catch { copyError.value = '复制失败，请检查浏览器剪贴板权限，或手动选择消息文字。' }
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
        <div class="header-info"><h1>SUMO 仿真智能系统</h1>
          <div class="service-info"><div class="service-avatar-wrapper"><img :src="sumoIcon" class="service-avatar" alt="SUMO Agent" /><span class="status-indicator"></span></div><div class="service-details"><span class="service-name">SUMO Agent</span><span class="service-status">在线</span></div></div>
        </div>
        <button type="button" class="clear-button" :disabled="loading" title="新建独立会话" @click="$emit('reset')"><span aria-hidden="true">＋</span> 新对话</button>
      </div>
    </header>
    <section class="controls"><label class="field" for="sender-id"><span>sender_id</span><div class="field-row"><input id="sender-id" v-model="senderDraft" type="text" placeholder="local-user" maxlength="128" :disabled="busy || loading" @change="changeSender" @keydown.enter.prevent="changeSender" /><button type="button" class="secondary-button" :disabled="resourceLoading || disabled" @click="$emit('refresh')">{{ resourceLoading ? '加载中…' : '刷新资源列表' }}</button></div></label></section>
    <section ref="container" class="messages" role="log" aria-label="对话记录" :aria-busy="loading || busy">
      <p v-if="loading" class="empty">正在加载对话历史…</p>
      <template v-for="(turn, index) in turns" :key="turn.id">
        <div v-if="turn.divider" class="history-divider">{{ turn.text || '以上为历史消息' }}</div>
        <article v-else class="turn-card">
          <div class="turn-header"><span class="turn-badge">Turn {{ index + 1 }}</span><span class="turn-label">对话轮次</span></div>
          <div v-for="message in turn.messages" :key="message.id" class="turn-section" :class="message.role === 'user' ? 'user-section' : 'bot-section'">
            <div class="section-header"><div class="avatar-wrapper"><span v-if="message.role === 'user'" class="user-avatar" aria-hidden="true">你</span><img v-else :src="sumoIcon" class="avatar" alt="SUMO Agent" /></div><div class="agent-info"><span class="agent-name">{{ message.role === 'user' ? '你' : 'SUMO Agent' }}</span><span class="agent-label">{{ message.role === 'user' ? '用户' : '仿真助手' }}</span></div><span v-if="message.pending" class="muted tiny">发送中</span><span v-if="message.failed" class="danger tiny">发送失败</span></div>
            <div class="turn-bubble" :class="message.role === 'user' ? 'user-bubble' : 'bot-bubble'">
              <div class="bot-text-row"><p v-if="message.text" class="message-text">{{ message.text }}</p><button v-if="message.role !== 'user'" type="button" class="copy-button" :title="copied === message.id ? '已复制' : '复制文字'" @click="copy(message)">{{ copied === message.id ? '✓' : '📋' }}</button></div>
              <button v-if="message.role === 'assistant' && message.object?.type === 'job' && ['PENDING', 'RUNNING'].includes(message.object.attributes?.status)" type="button" class="text-button" :disabled="disabled || canceling?.[message.object.id]" @click="$emit('cancel-job', message.object)">{{ canceling?.[message.object.id] ? '取消中…' : '取消生成' }}</button>
              <div v-if="message.object && message.object.type !== 'job'" class="object-card"><span class="object-card-badge">{{ resourceLabel(message.object.type) }}</span><strong>{{ message.object.title || message.object.id }}</strong><code>{{ message.object.id }}</code><details><summary>查看详情</summary><pre>{{ JSON.stringify(message.object, null, 2) }}</pre></details></div>
            </div>
            <div v-if="message.role === 'assistant' && message.upload?.task_id" class="message-upload">
              <input :ref="(element) => element ? uploadInputs.set(message.id, element) : uploadInputs.delete(message.id)" type="file" hidden tabindex="-1" :aria-label="message.upload.label || '上传文件'" :accept="message.upload.accept || '.geojson,.json,.csv,.zip'" :disabled="uploadDisabled(message)" @change="selectFile($event, message)" />
              <button type="button" class="secondary-button upload-button" :disabled="uploadDisabled(message)" @click="uploadInputs.get(message.id)?.click()">{{ message.upload.label || '上传文件' }}</button>
              <span v-if="activeUpload?.id !== message.id" class="muted tiny">此上传入口已失效</span>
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
