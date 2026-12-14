const query = (senderId,sessionId) => `sender_id=${encodeURIComponent(senderId)}` + (sessionId ? `&session_id=${encodeURIComponent(sessionId)}` : '')
const segment = (id) => encodeURIComponent(id)

export async function request(path, { signal, ...options } = {}) {
  const response = await fetch(path, { ...options, signal, headers: { Accept: 'application/json', ...options.headers } })
  const text = await response.text()
  let payload
  try { payload = text ? JSON.parse(text) : {} } catch {
    throw new Error(response.ok ? '服务返回了无法识别的数据。' : `请求失败（HTTP ${response.status}），请检查后端服务。`)
  }
  if (!response.ok) {
    const detail = payload.detail ?? payload.error ?? payload.message
    throw new Error(typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : `请求失败（HTTP ${response.status}）`)
  }
  return payload
}

export const getSessions = (senderId,signal) => request(`/api/sessions?${query(senderId)}`,{signal})
export const createSession = (senderId,signal) => request('/api/sessions',{method:'POST',signal,headers:{'Content-Type':'application/json'},body:JSON.stringify({sender_id:senderId})})
export const getHistory = (senderId, signal,sessionId) => request(`/api/chat/history?${query(senderId,sessionId)}`, { signal })
export const getNetworks = (senderId, signal,sessionId) => request(`/api/networks?${query(senderId,sessionId)}`, { signal })
export const getJobs = (senderId, signal,sessionId) => request(`/api/jobs?${query(senderId,sessionId)}`, { signal })
export const getJob = (senderId, id, signal,sessionId) => request(`/api/jobs/${segment(id)}?${query(senderId,sessionId)}`, { signal })
export const cancelJob = (senderId, id, signal) => request(`/api/jobs/${segment(id)}/cancel?${query(senderId)}`, { method: 'POST', signal })
export const postChat = (senderId, messageId, payload, signal,sessionId) => request('/api/chat', {
  method: 'POST', signal, headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({ sender_id: senderId, message_id: messageId, ...payload,...(sessionId ? {session_id:sessionId}:{}) }),
})

export function uploadFile(senderId, taskId, messageId, file, signal,sessionId) {
  const body = new FormData()
  body.append('sender_id', senderId)
  body.append('task_id', taskId)
  body.append('message_id', messageId)
  body.append('file', file)
  if(sessionId) body.append('session_id',sessionId)
  return request('/api/uploads', { method: 'POST', body, signal })
}

export async function downloadArtifact(senderId, id, kind, signal) {
  const response = await fetch(`/api/networks/${segment(id)}/artifacts/${kind}?${query(senderId)}`, { signal })
  if (!response.ok) {
    let detail
    try { detail = (await response.json()).detail } catch { /* Error may be plain text. */ }
    throw new Error(typeof detail === 'string' ? detail : `下载失败（HTTP ${response.status}）`)
  }
  const blob = await response.blob()
  if (signal?.aborted) return
  const disposition = response.headers.get('Content-Disposition') ?? ''
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
  const quoted = disposition.match(/filename="([^"]+)"/i)?.[1]
  let filename = quoted
  if (encoded) { try { filename = decodeURIComponent(encoded) } catch { filename = undefined } }
  const extensions = { network: 'net.xml', osm: 'osm.xml', metadata: 'metadata.json', log: 'log.txt' }
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = (filename || `${id}.${extensions[kind]}`).replace(/[\\/]/g, '_')
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const networkId = (network) => network.id ?? network.network_id
export const jobId = (job) => job.id ?? job.job_id
export const networkTitle = (network) => network.name || network.title || `真实路网 ${networkId(network)}`
export const displayValue = (value) => value === undefined || value === null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value)
