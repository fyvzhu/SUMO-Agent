<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import ChatPanel from './ChatPanel.vue'
import ResourcePanel from './ResourcePanel.vue'
import SessionPanel from './SessionPanel.vue'
import NetworkViewer from './NetworkViewer.vue'
import { RESOURCE_TYPES, resourceTitle, trafficRoutePreview } from '../resources.js'
import { resumeJob, downloadArtifact,downloadTrafficInput,getTraffic,getTrafficInputs, getHistory, getJobs, getNetworks, postChat, uploadFile, getSessions, createSession, deleteSession,visualizeNetwork,downloadViewBundle } from '../api.js'
const userId = ref('local-user')
const messages = ref([]), networks = ref([]), jobs = ref([]), draft = ref('')
const traffic=ref([]),trafficInputs=ref([])
const progress = ref(null)
const busy = ref(false), loading = ref(false), refreshing = ref(false)
const sessions=ref([]),selectedSession=ref(''),sessionLoading=ref(false),sessionError=ref('')
const chatError = ref(''), resourceError = ref(''), failed = ref(null), downloading = ref('')
const viewer=ref(null)
let viewerController
function closeViewer(){viewerController?.abort();viewer.value=null}
async function openViewer(descriptor){
  closeViewer();viewerController=new AbortController()
  const active=viewerController,version=epoch
  viewer.value={descriptor,loading:true,data:null,error:''}
  try {const data=await visualizeNetwork(userId.value.trim(),descriptor.network_id,descriptor,active.signal,selectedSession.value)
    if(current(version) && !active.signal.aborted)viewer.value={descriptor,loading:false,data,error:''}
  } catch(error){if(current(version) && !active.signal.aborted)viewer.value={descriptor,loading:false,data:null,error:error.message}}
}
async function viewBundle(resource,style){
  const {version,sender,signal,session}=context()
  try{await downloadViewBundle(sender,resource.id,style,signal,session)}
  catch(error){if(current(version) && error.name!=='AbortError')resourceError.value=error.message}
}
const resources = computed(() => [
  ...networks.value.map(network => ({ ...network, type: 'network' })),
  ...traffic.value.map(item => ({ ...item, type: 'demand' })),
  ...trafficInputs.value,
  ...messages.value.filter(m => m.interaction?.experiment).map(m => ({
    type: 'signal_control', id: m.interaction.experiment.id, created_at: m.created_at,
    session_id: selectedSession.value, parameters: m.interaction.experiment
  })),
])
const activeInteractionId = ref('')
const attachments = ref([])
const attachmentError = ref('')
function clearAttachments() {
  attachments.value = []
  attachmentError.value = ''
}
let epoch = 0, controller, pollTimer, refreshSequence = 0
const current = (version) => version === epoch && !controller?.signal.aborted
const normalize = (message, index) => ({ ...message, id: message.id || `history-${index}`, role: message.role === 'user' ? 'user' : 'assistant' })
function syncJobNotifications() {
  const byId = new Map(jobs.value.map(job => [job.id, job]))
  for (const message of messages.value) {
    if (message.object?.type === 'job') {
      const job = byId.get(message.object.id)
      message.evaluation = job?.status === 'RUNNING' ? job.evaluation : undefined
      if (job) message.object.attributes = { ...message.object.attributes, status: job.status }
    }
    const job = byId.get(message.interaction?.job_id)
    if (job?.status !== 'SUCCESS') continue
    const params = job.parameters ?? {}
    message.visualization = params.network_type === 'edited'
      ? {network_id:job.network_id,other_network_id:params.parent_network_id,operation:'diff',stage:'actual',title:'查看实际修改前后对比'}
      : trafficRoutePreview(job.network_id,params)
  }
}
function context() { return { version: epoch, sender: userId.value.trim(), signal: controller.signal,session:selectedSession.value } }
async function refresh() {
  if (!userId.value.trim() || !selectedSession.value || refreshing.value) return
  const { version, sender, signal,session } = context(), sequence = ++refreshSequence
  refreshing.value = true
  const results = await Promise.allSettled([getNetworks(sender, signal,session), getJobs(sender, signal,session),getTraffic(sender,signal,session),getTrafficInputs(sender,signal,session)])
  if (!current(version) || sequence !== refreshSequence) return
  const errors = []
  if (results[0].status === 'fulfilled') {
    networks.value = (results[0].value.networks ?? []).filter((network) => !network.status || network.status === 'SUCCESS')

  } else if (results[0].reason.name !== 'AbortError') errors.push(`资源：${results[0].reason.message}`)
  if (results[1].status === 'fulfilled') jobs.value = results[1].value.jobs ?? []
  else if (results[1].reason.name !== 'AbortError') errors.push(`任务：${results[1].reason.message}`)
  if(results[2].status==='fulfilled')traffic.value=results[2].value.traffic??[]
  else if(results[2].reason.name!=='AbortError')errors.push(`车流：${results[2].reason.message}`)
  if(results[3].status==='fulfilled')trafficInputs.value=[...(results[3].value.inputs ?? []), ...(results[3].value.regions ?? [])]
  else if(results[3].reason.name!=='AbortError')errors.push(`输入：${results[3].reason.message}`)
  resourceError.value = errors.join('；')
  syncJobNotifications()
  const delivered = new Set(messages.value.map(m => m.interaction?.job_id))
  const submitted = new Set(messages.value.filter(m => m.role === 'assistant' && m.object?.type === 'job').map(m => m.object.id))
  const completed = jobs.value.filter(job => submitted.has(job.id) && !delivered.has(job.id) &&
    ['SUCCESS','FAILED','CANCELED'].includes(job.status))
  if (completed.length && !busy.value && !loading.value) {
    try {
      for (const job of completed) {
        if (!current(version)) return
        await resumeJob(sender,session,job.id,signal)
      }
      if (current(version) && !busy.value) await history()
    } catch (error) {
      if (current(version) && error.name !== 'AbortError') resourceError.value=error.message
    }
  }
  if (current(version)) refreshing.value = false
}
async function history() {
  if (!userId.value.trim() || !selectedSession.value || busy.value || loading.value) return
  const { version, sender, signal,session } = context()
  loading.value = true; chatError.value = ''
  try {
    const result = await getHistory(sender, signal,session)
    if (current(version)) { messages.value = (result.messages ?? []).map(normalize)
      activeInteractionId.value = messages.value.findLast(m => m.interaction?.active)?.interaction.id || ''
      failed.value = null; syncJobNotifications() }
  } catch (error) { if (current(version) && error.name !== 'AbortError') chatError.value = error.message }
  finally { if (current(version)) loading.value = false }
}
async function send(payload) {
  if (busy.value || loading.value || sessionLoading.value || !userId.value.trim() || !selectedSession.value) return
  const { version, sender, signal,session } = context()
  if (attachments.value.some(item => !item.resource_id)) return
  const attempt = failed.value || {
    id: crypto.randomUUID(),
    payload: { ...payload, interaction_id: attachments.value.length && activeInteractionId.value || undefined,
      attachments: attachments.value.map(({ type, resource_id }) => ({ type, resource_id })) },
    files: attachments.value.map(({ name, resource_id }) => ({ name, resource_id })),
  }
  let userMessage = failed.value ? messages.value.find((message) => message.id === attempt.id) : null
  if (!userMessage) {
    messages.value.push({ id: attempt.id, role: 'user', ...attempt.payload, attachments: attempt.files })
    userMessage = messages.value.at(-1)
  }
  userMessage.pending = true; userMessage.failed = false
  busy.value = true; chatError.value = ''; failed.value = null
  const submittedDraft = draft.value
  draft.value = ''
  try {
    const result = await postChat(sender, attempt.id, attempt.payload, signal, session, update => {
      if (current(version)) progress.value = update
    })
    if (!current(version)) return
    if(result.session_id && result.session_id!==session) {
      selectSession(result.session_id)
      void updateSessions()
      return
    }
    clearAttachments()
    activeInteractionId.value = result.active_interaction_id || ''
    messages.value.push(...(result.messages ?? []).map((message) => ({ ...message, id: crypto.randomUUID(), role: 'assistant' })))
    syncJobNotifications()

    void refresh()
    void updateSessions()
  } catch (error) {
    if (current(version) && error.name !== 'AbortError') {
      draft.value = submittedDraft
      userMessage.failed = true; failed.value = attempt; chatError.value = error.message
    }
  } finally { if (current(version)) { userMessage.pending = false; progress.value = null; busy.value = false } }
}
function removeAttachment(key) {
  attachments.value = attachments.value.filter(item => item.key !== key)
  attachmentError.value = ''
}
function addAttachment(item) {
  if (busy.value || loading.value || sessionLoading.value || !selectedSession.value) return
  const total = attachments.value.reduce((n, a) => n + (a.file?.size || a.size || 0), 0)
  if (total + (item.file?.size || 0) > 64 * 1024 * 1024) {
    attachmentError.value = '本轮上传文件合计不能超过 64 MiB'
    return
  }
  if (attachments.value.length >= 12) {
    attachmentError.value = '每条消息最多添加 12 个附件'
    return
  }
  if (item.resource_id && attachments.value.some(a => a.resource_id === item.resource_id)) return
  attachments.value.push({ ...item, key: crypto.randomUUID() })
  return attachments.value.at(-1)
}
async function stage(item) {
  if (!item || item.pending) return
  const { sender, session, signal, version } = context()
  item.pending = true
  item.error = ''
  try {
    const data = await uploadFile(sender, session, item.file, signal)
    if (current(version)) Object.assign(item, data, { file: undefined })
  } catch (error) {
    if (current(version)) item.error = error.message
  } finally { item.pending = false }
}
function upload(files) {
  for (const file of files) void stage(addAttachment({ name: file.name, file }))
}
function retry() {
  if (failed.value) void send(failed.value.payload)
}
watch([draft, attachments], () => { failed.value = null }, { deep: true, flush: 'sync' })
async function download(resource, kind) {
  if (!['network','demand','demand_input','region_input'].includes(resource.type) || downloading.value) return
  const { version, sender, signal,session } = context(), id = resource.id
  downloading.value = `${id}:${kind}`; resourceError.value = ''
  try {
    if (['demand_input', 'region_input'].includes(resource.type)) {
      await downloadTrafficInput(sender, id, signal, session, resource.type === 'region_input')
    } else {
      await downloadArtifact(sender, id, kind, signal, session)
    }
  }
  catch (error) { if (current(version) && error.name !== 'AbortError') resourceError.value = error.message }
  finally { if (current(version)) downloading.value = '' }
}
function sendResource(resource) {
  if (!['demand_input','region_input'].includes(resource.type) && !RESOURCE_TYPES.find((item) => item.type === resource.type)?.sendable) return
  addAttachment({ type: resource.type, resource_id: resource.id, name: resourceTitle(resource) })
}
async function updateSessions() {
  const {version,sender,signal}=context()
  try { const result=await getSessions(sender,signal);if(current(version)) sessions.value=result.sessions ?? [] }
  catch(error) { if(current(version) && error.name!=='AbortError') sessionError.value=error.message }
}
function selectSession(id) {
  if(!id || (id===selectedSession.value && messages.value.length)) return
  clearAttachments()
  activeInteractionId.value=''
  closeViewer()
  ++epoch;controller?.abort();controller=new AbortController()
  selectedSession.value=id;messages.value=[];jobs.value=[];networks.value=[];traffic.value=[];trafficInputs.value=[];draft.value=''
  try { globalThis.localStorage?.setItem(`sumo-session:${userId.value.trim()}`,id) } catch { /* Storage may be disabled. */ }
  progress.value = null
  busy.value=false;loading.value=false;refreshing.value=false;failed.value=null;chatError.value='';resourceError.value=''
  downloading.value='';sessionError.value=''
  void history();void refresh()
}
async function resetConversation() {
  if(!userId.value.trim() || sessionLoading.value) return
  const {version,sender,signal}=context();sessionLoading.value=true;sessionError.value=''
  try {
    const session=await createSession(sender,signal)
    if(current(version)) { sessions.value=[session,...sessions.value];selectSession(session.session_id) }
  } catch(error) { if(current(version) && error.name!=='AbortError') sessionError.value=error.message }
  finally { if(userId.value.trim()===sender) sessionLoading.value=false }
}
async function initializeSessions() {
  const {version,sender,signal}=context();sessionLoading.value=true
  try {
    const result=await getSessions(sender,signal)
    if(!current(version)) return
    sessions.value=result.sessions ?? []
    let saved
    try { saved=globalThis.localStorage?.getItem(`sumo-session:${sender}`) } catch { /* Use the server's active session. */ }
    if(sessions.value.length) selectSession(sessions.value.some(s=>s.session_id===saved) ? saved : result.current_session_id || sessions.value[0].session_id)
    else { sessionLoading.value=false;await resetConversation() }
  } catch(error) { if(current(version) && error.name!=='AbortError') sessionError.value=error.message }
  finally { if(userId.value.trim()===sender) sessionLoading.value=false }
}
async function removeSession(id) {
  if(sessionLoading.value || busy.value || loading.value) return
  const {version,sender,signal}=context();sessionLoading.value=true;sessionError.value=''
  try {
    const result=await deleteSession(sender,id,signal)
    if(!current(version)) return
    sessions.value=result.sessions ?? []
    if(id===selectedSession.value) selectSession(result.current_session_id)
  } catch(error) { if(current(version) && error.name!=='AbortError') sessionError.value=error.message }
  finally { if(userId.value.trim()===sender) sessionLoading.value=false }
}
watch(() => userId.value.trim(), () => {
  clearAttachments()
  activeInteractionId.value=''
  closeViewer()
  ++epoch; controller?.abort(); clearInterval(pollTimer)
  controller = new AbortController()
  messages.value = []; networks.value = []; traffic.value=[];trafficInputs.value=[]; jobs.value = []
  sessions.value=[];selectedSession.value='';sessionError.value='';sessionLoading.value=false
  draft.value = ''; chatError.value = ''; resourceError.value = ''; failed.value = null
  progress.value = null
  busy.value = false; loading.value = false; refreshing.value = false; downloading.value = ''
  if (!userId.value.trim()) return
  void initializeSessions()
  pollTimer = setInterval(() => void refresh(), 3000)
}, { immediate: true, flush: 'sync' })
onUnmounted(() => { closeViewer();++epoch; controller?.abort(); clearInterval(pollTimer) })
</script>

<template>
  <div class="workspace">
    <SessionPanel :sessions="sessions" :selected="selectedSession" :loading="sessionLoading" :error="sessionError" :disabled="!userId.trim()" :delete-disabled="busy || loading" @create="resetConversation" @select="selectSession" @delete="removeSession" />
    <ChatPanel :session-id="selectedSession" v-model:draft="draft" :progress="progress" :user-id="userId" :resource-loading="refreshing" :messages="messages" :attachments="attachments" :attachment-error="attachmentError" @remove="removeAttachment" @restage="stage" :busy="busy" :loading="loading" :disabled="!userId.trim() || !selectedSession || sessionLoading" :error="chatError" :failed="failed" @user-change="userId = $event" @refresh="refresh" @send="send" @upload="upload" @retry="retry" @reload="history" @preview="openViewer" />
    <ResourcePanel :resources="resources" :categories="RESOURCE_TYPES" :busy="busy || loading || sessionLoading" :loading="refreshing" :error="resourceError" :downloading="downloading" :disabled="!userId.trim() || !selectedSession || sessionLoading" @send="sendResource" @download="download" @preview="openViewer" @bundle="viewBundle" />
    <NetworkViewer v-if="viewer" :user="userId.trim()" :session="selectedSession" :data="viewer.data" :descriptor="viewer.descriptor" :loading="viewer.loading" :error="viewer.error" @close="closeViewer" />
  </div>
</template>
