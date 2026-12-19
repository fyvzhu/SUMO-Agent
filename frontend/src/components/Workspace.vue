<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import ChatPanel from './ChatPanel.vue'
import ResourcePanel from './ResourcePanel.vue'
import SessionPanel from './SessionPanel.vue'
import NetworkViewer from './NetworkViewer.vue'
import { RESOURCE_TYPES, resourceTitle, trafficRoutePreview } from '../resources.js'
import { resumeJob, downloadArtifact,downloadTrafficInput,getTraffic,getTrafficInputs, getHistory, getJobs, getNetworks, jobId, networkId, postChat, uploadFile, getSessions, createSession, deleteSession,visualizeNetwork,downloadViewBundle } from '../api.js'
const userId = ref('local-user')
const messages = ref([]), networks = ref([]), jobs = ref([]), draft = ref('')
const traffic=ref([]),trafficInputs=ref([])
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
  ...networks.value.map(network => ({ ...network, id: networkId(network), type: 'network' })),
  ...traffic.value.map(item => ({ ...item, type: 'demand' })),
  ...trafficInputs.value,
])
const activeInteractionId = ref('')
const activePrompt = computed(() => messages.value.findLast(m =>
  activeInteractionId.value && m.interaction?.id === activeInteractionId.value))
let epoch = 0, controller, pollTimer, refreshSequence = 0
const current = (version) => version === epoch && !controller?.signal.aborted
const normalize = (message, index) => ({ ...message, id: message.id || `history-${index}`, role: message.role === 'user' ? 'user' : message.role === 'divider' ? 'divider' : 'assistant' })
function syncJobNotifications() {
  // Job SQL rows persist the result; reconstruct notifications on history reload
  // without storing transient polling messages or inventing user turns.
  const byId = new Map(jobs.value.map(job => [jobId(job), job]))
  const existing = new Set(messages.value.map(message => message.id))
  // Insert immediately after the submitting message so a reload never buries a newer reply.
  for (let index = 0; index < messages.value.length; index++) {
    const message = messages.value[index]
    if (message.object?.type !== 'job') continue
    const id = message.object.id, job = byId.get(id)
    if (!job) continue
    message.object.attributes = { ...message.object.attributes, status: job.status }
    const notificationId = `job-result-${id}`
    if (message.role !== 'assistant' || existing.has(notificationId) || !job.notification ||
        !['SUCCESS', 'FAILED', 'CANCELED'].includes(job.status)) continue
    existing.add(notificationId)
    const params=job.parameters??{}
    const visualization=job.status!=='SUCCESS' ? null : params.network_type==='edited'
      ? {network_id:job.network_id,other_network_id:params.parent_network_id,operation:'diff',stage:'actual',title:'查看实际修改前后对比'}
      : trafficRoutePreview(job.network_id,params)
    messages.value.splice(index + 1, 0, { id: notificationId, role: 'assistant', text: job.notification, visualization, chart: job.chart })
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
  const pending = activePrompt.value?.interaction
  const completed = pending?.kind === 'job' && jobs.value.some(job =>
    jobId(job) === pending.job_id && ['SUCCESS','FAILED','CANCELED'].includes(job.status))
  if (completed && !busy.value && !loading.value) {
    try {
      await resumeJob(sender,session,pending.job_id,signal)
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
async function send(payload, retry = false) {
  if (busy.value || loading.value || sessionLoading.value || !userId.value.trim() || !selectedSession.value) return
  const { version, sender, signal,session } = context()
  const rawDraft = draft.value
  const attempt = retry && failed.value ? failed.value : { id: crypto.randomUUID(), payload }
  if (attempt.payload.text && !attempt.file) draft.value = ''
  let userMessage = retry ? messages.value.find((message) => message.id === attempt.id) : null
  if (!userMessage) {
    messages.value.push({ id: attempt.id, role: 'user', ...attempt.payload })
    userMessage = messages.value.at(-1)
  }
  userMessage.pending = true; userMessage.failed = false
  busy.value = true; chatError.value = ''; failed.value = null
  try {
    const result = attempt.file
      ? await uploadFile(sender, attempt.upload.task_id, attempt.id, attempt.file, signal,session)
      : await postChat(sender, attempt.id, attempt.payload, signal,session)
    if (!current(version)) return
    if(result.session_id && result.session_id!==session) {
      selectSession(result.session_id)
      void updateSessions()
      return
    }
    activeInteractionId.value = result.active_interaction_id || ''
    messages.value.push(...(result.messages ?? []).map((message) => ({ ...message, id: crypto.randomUUID(), role: 'assistant' })))
    syncJobNotifications()

    void refresh()
    void updateSessions()
  } catch (error) {
    if (current(version) && error.name !== 'AbortError') {
      userMessage.failed = true; failed.value = attempt; chatError.value = error.message
      if (!draft.value && attempt.payload.text && !attempt.file) draft.value = rawDraft || attempt.payload.text
    }
  } finally { if (current(version)) { userMessage.pending = false; busy.value = false } }
}
async function upload({ file, upload: prompt }) {
  if (busy.value || loading.value || sessionLoading.value || !userId.value.trim() || !file) return
  const latest = activePrompt.value
  if (latest?.role !== 'assistant' || !prompt?.task_id || latest.upload?.task_id !== prompt.task_id) return
  // Keep the File and request ID together so retries replay the same upload.
  failed.value = { id: crypto.randomUUID(), payload: { text: `上传文件：${[file].flat().map(f=>f.name).join('、')}` }, file, upload: { ...prompt } }
  await send(failed.value.payload, true)
}
function retry() { if (failed.value) void send(failed.value.payload, true) }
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
  void send({ interaction_id:activeInteractionId.value || undefined, object: { type: resource.type, id: resource.id, title: resourceTitle(resource), attributes: {} } })
}
async function updateSessions() {
  const {version,sender,signal}=context()
  try { const result=await getSessions(sender,signal);if(current(version)) sessions.value=result.sessions ?? [] }
  catch(error) { if(current(version) && error.name!=='AbortError') sessionError.value=error.message }
}
function selectSession(id) {
  if(!id || (id===selectedSession.value && messages.value.length)) return
  activeInteractionId.value=''
  closeViewer()
  ++epoch;controller?.abort();controller=new AbortController()
  selectedSession.value=id;messages.value=[];jobs.value=[];networks.value=[];traffic.value=[];trafficInputs.value=[];draft.value=''
  try { globalThis.localStorage?.setItem(`sumo-session:${userId.value.trim()}`,id) } catch { /* Storage may be disabled. */ }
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
  activeInteractionId.value=''
  closeViewer()
  ++epoch; controller?.abort(); clearInterval(pollTimer)
  controller = new AbortController()
  messages.value = []; networks.value = []; traffic.value=[];trafficInputs.value=[]; jobs.value = []
  sessions.value=[];selectedSession.value='';sessionError.value='';sessionLoading.value=false
  draft.value = ''; chatError.value = ''; resourceError.value = ''; failed.value = null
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
    <ChatPanel v-model:draft="draft" :user-id="userId" :resource-loading="refreshing" :messages="messages" :active-interaction-id="activeInteractionId" :busy="busy" :loading="loading" :disabled="!userId.trim() || !selectedSession || sessionLoading" :error="chatError" :failed="failed" @user-change="userId = $event" @refresh="refresh" @send="send" @upload="upload" @retry="retry" @reload="history" @preview="openViewer" />
    <ResourcePanel :resources="resources" :categories="RESOURCE_TYPES" :jobs="jobs" :busy="busy || loading || sessionLoading" :loading="refreshing" :error="resourceError" :downloading="downloading" :disabled="!userId.trim() || !selectedSession || sessionLoading" @send="sendResource" @download="download" @preview="openViewer" @bundle="viewBundle" />
    <NetworkViewer v-if="viewer" :user="userId.trim()" :session="selectedSession" :data="viewer.data" :descriptor="viewer.descriptor" :loading="viewer.loading" :error="viewer.error" @close="closeViewer" />
  </div>
</template>
