<script setup>
import { computed, nextTick, onUnmounted, ref, watch } from 'vue'
import sumoIcon from '../assets/SUMO_icon2.png'
import userIcon from '../../../frontend_materials/用户.png'
import { resourceLabel } from '../resources.js'
import { renderMarkdown } from '../markdown.js'
import AgentProgress from './AgentProgress.vue'
import SignalResult from './SignalResult.vue'
import DemandChart from './DemandChart.vue'
const props = defineProps({ messages: Array, progress: Object, draft: String, userId: String, sessionId: String, resourceLoading: Boolean, busy: Boolean, loading: Boolean, disabled: Boolean, error: String, failed: Object, attachments: { type: Array, default: () => [] }, attachmentError: String })
const emit = defineEmits(['update:draft', 'send', 'upload', 'remove', 'restage', 'retry', 'reload', 'refresh', 'user-change', 'preview'])
const userDraft = ref(props.userId)
watch(() => props.userId, (value) => { userDraft.value = value })
function changeUser() { emit('user-change', userDraft.value.trim()) }
const container = ref(null)
const copied = ref('')
const copyError = ref('')
let copyTimer
onUnmounted(() => clearTimeout(copyTimer))
const picker = ref(null)
const locked = computed(() => props.busy || props.disabled || props.loading)
const canSend = computed(() => !locked.value && (props.draft.trim() || props.attachments.length > 0)
  && props.attachments.every(item => item.resource_id))
function selectFiles(event) {
  const files = Array.from(event.target.files || [])
  event.target.value = ''
  if (!locked.value && files.length) emit('upload', files)
}

const turns = computed(() => {
  const result = []
  for (const message of props.messages) {
    if (message.role === 'user' || !result.length) result.push({ id: message.id, messages: [] })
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
    await navigator.clipboard.writeText([message.text, message.interaction?.directory,
      message.object ? JSON.stringify(message.object, null, 2) : ''].filter(Boolean).join('\n'))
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
  if (canSend.value) emit('send', { text: props.draft.trim() })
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
      <article v-for="turn in turns" :key="turn.id" class="turn-card">
        <div v-for="message in turn.messages" :key="message.id" class="turn-section" :data-interaction="message.interaction?.kind" :class="message.role === 'user' ? 'user-section' : 'bot-section'">
          <div class="section-header"><div class="avatar-wrapper"><img v-if="message.role === 'user'" :src="userIcon" class="user-avatar" alt="用户" /><img v-else :src="sumoIcon" class="avatar" alt="SUMO Agent" /></div><span v-if="message.role !== 'user'" class="agent-name">SUMO Agent</span><span v-if="message.pending" class="muted tiny">发送中</span><span v-if="message.failed" class="danger tiny">发送失败</span></div>
          <div class="turn-bubble" :class="message.role === 'user' ? 'user-bubble' : 'bot-bubble'">
            <div v-if="message.attachments?.length" class="file-list">
              <span v-for="item in message.attachments" :key="item.resource_id" class="file-chip">{{ item.name || item.type }}</span>
            </div>
            <AgentProgress v-if="message.role === 'assistant' && message.progress" :progress="message.progress" />
            <div class="bot-text-row"><div v-if="message.text && message.role === 'assistant'" class="agent-markdown" v-html="renderMarkdown(message.text)"></div>
              <p v-else-if="message.text" class="message-text">{{ message.text }}</p><button v-if="message.role !== 'user'" type="button" class="copy-button" :title="copied === message.id ? '已复制' : '复制文字'" @click="copy(message)">{{ copied === message.id ? '✓' : '📋' }}</button></div>
            <div v-if="message.interaction?.kind === 'system_error'" role="alert">
              模型回复暂不可用。{{ message.interaction.committed ? '操作已受理，请勿重复提交。' : '' }}
            </div>
            <code v-if="message.interaction?.directory" class="message-text">{{ message.interaction.directory }}</code>

            <section v-if="message.evaluation" class="evaluation-progress" aria-label="MyLight 评测进度">
              <strong>远程评测 · {{ message.evaluation.completed }} / {{ message.evaluation.total }} 轮</strong>
              <progress :value="message.evaluation.completed" :max="message.evaluation.total" aria-label="已完成轮次"></progress>
              <div v-for="(done, key) in message.evaluation.counts" :key="key">
                {{ message.evaluation.labels[key] }} · {{ done }} / {{ message.evaluation.per_algorithm }}
              </div>
              <ol aria-live="polite">
                <li v-for="(line, index) in message.evaluation.messages" :key="index">{{ line }}</li>
              </ol>
            </section>
            <SignalResult v-if="message.interaction?.experiment" :data="message.interaction.experiment" :user="userId" :session="sessionId" />
            <DemandChart v-if="message.role === 'assistant' && message.chart" :chart="message.chart" />
              <div v-if="message.object && message.object.type !== 'job'" class="object-card"><span class="object-card-badge">{{ resourceLabel(message.object.type) }}</span><strong>{{ message.object.title || message.object.id }}</strong><details><summary>查看详情</summary><pre>{{ JSON.stringify(message.object, null, 2) }}</pre></details></div>
          </div>
          <button v-if="message.visualization" type="button" class="secondary-button preview-button" :disabled="disabled" @click="$emit('preview',message.visualization)">{{ message.visualization.title || '查看路网预览' }}</button>
        </div>
      </article>
    </section>
    <div v-if="busy" class="typing-indicator" role="status"><img :src="sumoIcon" class="avatar" alt="" /><AgentProgress :progress="progress" pending /></div>
    <div v-if="error || copyError" class="chat-error" role="alert"><p class="error">{{ error || copyError }}</p><button v-if="failed" type="button" class="text-button" :disabled="busy || disabled || loading" @click="$emit('retry')">重试上次发送</button><button v-else-if="error" type="button" class="text-button" :disabled="busy || disabled || loading" @click="$emit('reload')">重新加载历史</button></div>
    <p v-if="attachmentError" class="error" role="alert">{{ attachmentError }}</p>
    <div v-if="attachments.length" class="file-list pending-files" aria-live="polite">
      <div v-for="item in attachments" :key="item.key" class="file-chip">
        <span>{{ item.name }}</span>
        <span v-if="item.pending">上传中…</span>
        <span v-if="item.error" class="error">{{ item.error }}</span>
        <button v-if="item.error" type="button" :disabled="locked" @click="$emit('restage', item)">重试上传</button>
        <button type="button" :aria-label="'移除 ' + item.name" :disabled="locked" @click="$emit('remove', item.key)">×</button>
      </div>
    </div>
    <form class="composer" @submit.prevent="submit()" @dragover.prevent @drop.prevent="!locked && $emit('upload', $event.dataTransfer.files)">
      <input ref="picker" type="file" hidden multiple accept=".xml,.csv,.json,.geojson,.zip" :disabled="locked" @change="selectFiles" />
      <button type="button" class="add-file" title="添加附件" aria-label="添加附件" :disabled="locked" @click="picker.click()">
        <svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">
          <path d="M3 9H15M9 3V15" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
        </svg>
      </button>
      <label class="sr-only" for="message-input">询问 SUMO Agent</label>
      <input id="message-input" :value="draft" :disabled="locked" type="text" placeholder="询问 SUMO Agent" @input="$emit('update:draft', $event.target.value)" @keydown.enter="submit" />
      <button type="submit" :disabled="!canSend">{{ busy ? '发送中…' : '发送' }}</button>
    </form>
  </main>
</template>

<style scoped>
.evaluation-progress { margin-top: 12px; font-size: 14px; line-height: 1.6; font-variant-numeric: tabular-nums }
.evaluation-progress progress { display: block; width: 100%; margin: 6px 0; accent-color: #087c71 }
.evaluation-progress ol { list-style: none; color: #485b70; padding: 0; font-size: 13px }
</style>
