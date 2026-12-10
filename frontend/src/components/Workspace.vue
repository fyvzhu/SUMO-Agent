<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import ChatPanel from './ChatPanel.vue'
import ResourcePanel from './ResourcePanel.vue'
import { RESOURCE_TYPES, resourceTitle } from '../resources.js'
import { cancelJob, downloadArtifact, getHistory, getJob, getJobs, getNetworks, jobId, networkId, postChat } from '../api.js'
const senderId = ref('local-user')
const messages = ref([]), networks = ref([]), jobs = ref([]), draft = ref('')
const busy = ref(false), loading = ref(false), refreshing = ref(false)
const chatError = ref(''), resourceError = ref(''), failed = ref(null), canceling = ref({}), downloading = ref('')
const resources = computed(() => networks.value.map((network) => ({ ...network, id: networkId(network), type: 'network' })))
let epoch = 0, controller, pollTimer, refreshSequence = 0
const current = (version) => version === epoch && !controller?.signal.aborted
const normalize = (message, index) => ({ ...message, id: message.id || `history-${index}`, role: message.role === 'user' ? 'user' : message.role === 'divider' ? 'divider' : 'assistant' })
function context() { return { version: epoch, sender: senderId.value.trim(), signal: controller.signal } }
async function refresh() {
  if (!senderId.value.trim() || refreshing.value) return
  const { version, sender, signal } = context(), sequence = ++refreshSequence
  refreshing.value = true
  const results = await Promise.allSettled([getNetworks(sender, signal), getJobs(sender, signal)])
  if (!current(version) || sequence !== refreshSequence) return
  const errors = []
  if (results[0].status === 'fulfilled') {
    networks.value = (results[0].value.networks ?? []).filter((network) => !network.status || network.status === 'SUCCESS')

  } else if (results[0].reason.name !== 'AbortError') errors.push(`资源：${results[0].reason.message}`)
  if (results[1].status === 'fulfilled') jobs.value = results[1].value.jobs ?? []
  else if (results[1].reason.name !== 'AbortError') errors.push(`任务：${results[1].reason.message}`)
  resourceError.value = errors.join('；')
  refreshing.value = false
}
async function history() {
  if (!senderId.value.trim() || busy.value || loading.value) return
  const { version, sender, signal } = context()
  loading.value = true; chatError.value = ''
  try {
    const result = await getHistory(sender, signal)
    if (current(version)) { messages.value = (result.messages ?? []).map(normalize); failed.value = null }
  } catch (error) { if (current(version) && error.name !== 'AbortError') chatError.value = error.message }
  finally { if (current(version)) loading.value = false }
}
async function send(payload, retry = false) {
  if (busy.value || loading.value || !senderId.value.trim()) return
  const { version, sender, signal } = context()
  const rawDraft = draft.value
  const attempt = retry && failed.value ? failed.value : { id: crypto.randomUUID(), payload }
  if (attempt.payload.text) draft.value = ''
  let userMessage = retry ? messages.value.find((message) => message.id === attempt.id) : null
  if (!userMessage) { userMessage = { id: attempt.id, role: 'user', ...attempt.payload }; messages.value.push(userMessage) }
  userMessage.pending = true; userMessage.failed = false
  busy.value = true; chatError.value = ''; failed.value = null
  try {
    const result = await postChat(sender, attempt.id, attempt.payload, signal)
    if (!current(version)) return
    messages.value.push(...(result.messages ?? []).map((message) => ({ ...message, id: crypto.randomUUID(), role: 'assistant' })))

    void refresh()
  } catch (error) {
    if (current(version) && error.name !== 'AbortError') {
      userMessage.failed = true; failed.value = attempt; chatError.value = error.message
      if (!draft.value && attempt.payload.text) draft.value = rawDraft || attempt.payload.text
    }
  } finally { if (current(version)) { userMessage.pending = false; busy.value = false } }
}
async function inspect(job, cancel = false) {
  const { version, sender, signal } = context(), id = jobId(job)
  if (canceling.value[id]) return
  canceling.value = { ...canceling.value, [id]: true }
  try {
    if (cancel) await cancelJob(sender, id, signal)
    const result = await getJob(sender, id, signal)
    if (!current(version)) return
    const updated = result.job ?? result
    jobs.value = jobs.value.map((entry) => jobId(entry) === id ? { ...entry, ...updated } : entry)
    void refresh()
  } catch (error) { if (current(version) && error.name !== 'AbortError') resourceError.value = `${cancel ? '取消任务' : '加载详情'}失败：${error.message}` }
  finally { if (current(version)) canceling.value = { ...canceling.value, [id]: false } }
}
async function download(resource, kind) {
  if (resource.type !== 'network' || downloading.value) return
  const { version, sender, signal } = context(), id = resource.id
  downloading.value = `${id}:${kind}`; resourceError.value = ''
  try { await downloadArtifact(sender, id, kind, signal) }
  catch (error) { if (current(version) && error.name !== 'AbortError') resourceError.value = error.message }
  finally { if (current(version)) downloading.value = '' }
}
function sendResource(resource) {
  if (!RESOURCE_TYPES.find((item) => item.type === resource.type)?.sendable) return
  void send({ object: { type: resource.type, id: resource.id, title: resourceTitle(resource), attributes: {} } })
}
function resetConversation() {
  if (busy.value || loading.value) return
  messages.value = []; draft.value = ''; chatError.value = ''; failed.value = null
}
watch(() => senderId.value.trim(), () => {
  ++epoch; controller?.abort(); clearInterval(pollTimer)
  controller = new AbortController()
  messages.value = []; networks.value = []; jobs.value = []
  draft.value = ''; chatError.value = ''; resourceError.value = ''; failed.value = null
  busy.value = false; loading.value = false; refreshing.value = false; canceling.value = {}; downloading.value = ''
  if (!senderId.value.trim()) return
  void history(); void refresh()
  pollTimer = setInterval(() => void refresh(), 3000)
}, { immediate: true, flush: 'sync' })
onUnmounted(() => { ++epoch; controller?.abort(); clearInterval(pollTimer) })
</script>

<template>
  <div class="workspace">
    <ChatPanel v-model:draft="draft" :sender-id="senderId" :resource-loading="refreshing" :messages="messages" :busy="busy" :loading="loading" :disabled="!senderId.trim()" :error="chatError" :failed="failed" @sender-change="senderId = $event" @refresh="refresh" @reset="resetConversation" @send="send" @retry="send(failed.payload, true)" @reload="history" />
    <ResourcePanel :resources="resources" :categories="RESOURCE_TYPES" :jobs="jobs" :busy="busy || loading" :loading="refreshing" :error="resourceError" :canceling="canceling" :downloading="downloading" :disabled="!senderId.trim()" @send="sendResource" @download="download" @cancel="inspect($event, true)" @inspect="inspect($event)" />
  </div>
</template>
