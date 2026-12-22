const query = (userId,sessionId) => `user_id=${encodeURIComponent(userId)}` + (sessionId ? `&session_id=${encodeURIComponent(sessionId)}` : '')
const segment = (id) => encodeURIComponent(id)

export async function request(path, { signal, ...options } = {}) {
  const response = await fetch(path, { ...options, signal, headers: { Accept: 'application/json', ...options.headers } })
  return readJson(response)
}

async function readJson(response) {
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

export const getSessions = (userId,signal) => request(`/api/sessions?${query(userId)}`,{signal})
export const createSession = (userId,signal) => request('/api/sessions',{method:'POST',signal,headers:{'Content-Type':'application/json'},body:JSON.stringify({user_id:userId})})
export const deleteSession = (userId,id,signal) => request(`/api/sessions/${segment(id)}?${query(userId)}`,{method:'DELETE',signal})
export const getHistory = (userId, signal,sessionId) => request(`/api/chat/history?${query(userId,sessionId)}`, { signal })
export const getNetworks = (userId, signal,sessionId) => request(`/api/networks?${query(userId,sessionId)}`, { signal })
export const getTraffic = (userId,signal,sessionId) => request(`/api/traffic?${query(userId,sessionId)}`,{signal})
export const getTrafficInputs = (userId,signal,sessionId) => request(`/api/traffic-inputs?${query(userId,sessionId)}`,{signal})
export async function downloadTrafficInput(userId,id,signal,sessionId,region=false) {
  const response=await fetch(`/api/traffic-inputs/${segment(id)}/file?${query(userId,sessionId)}${region?'&region=true':''}`,{signal})
  if(!response.ok){const payload=await response.json();throw new Error(payload.detail||'输入文件下载失败')}
  const disposition=response.headers.get('Content-Disposition')??''
  const encoded=disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1]
  const filename=encoded?decodeURIComponent(encoded):disposition.match(/filename="([^"]+)"/i)?.[1]||'traffic-input'
  const url=URL.createObjectURL(await response.blob()),a=document.createElement('a');a.href=url;a.download=filename.replace(/[\\/]/g,'_');a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
}
const viewFields=['operation','edge_ids','lane_ids','junction_ids','other_network_id','expected_source_sha256','task_id','plan_fingerprint','demand_id']
export const visualizationBody = descriptor => Object.fromEntries(viewFields.filter(k=>descriptor[k]!=null).map(k=>[k,descriptor[k]]))
export const visualizeNetwork = (userId,id,descriptor,signal,sessionId) => {
  const body=visualizationBody(descriptor)
  return request(`/api/networks/${segment(id)}/visualization?${query(userId,sessionId)}`,{method:'POST',signal,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
}
export async function downloadViewBundle(userId,id,style,signal,sessionId) {
  const response=await fetch(`/api/networks/${segment(id)}/view-bundle?${query(userId,sessionId)}&style=${style}`,{signal})
  if(!response.ok){const data=await response.json();throw new Error(data.detail||'查看包下载失败')}
  const url=URL.createObjectURL(await response.blob()),a=document.createElement('a');a.href=url;a.download=`network_${style}.zip`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
}
export const getJobs = (userId, signal,sessionId) => request(`/api/jobs?${query(userId,sessionId)}`, { signal })
export async function postChat(userId, messageId, payload, signal, sessionId, onProgress) {
  const response = await fetch('/api/chat', {
    method: 'POST', signal, headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify({ user_id: userId, message_id: messageId, ...payload, session_id: sessionId }),
  })
  if (!response.ok) return readJson(response)
  if (!response.body || !response.headers.get('content-type')?.startsWith('text/event-stream')) {
    throw new Error('对话服务未返回事件流，请检查后端连接。')
  }

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader()
  let pending = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) throw new Error('连接中断，请重试上次发送。')
      pending += value
      const frames = pending.split(/\r?\n\r?\n/)
      pending = frames.pop()
      for (const frame of frames) {
        const lines = frame.split(/\r?\n/)
        const event = lines.find(line => line.startsWith('event:'))?.slice(6).trim()
        if (!event) continue // Connection and heartbeat comments.
        const data = JSON.parse(lines.filter(line => line.startsWith('data:')).map(line => line.slice(5)).join('\n'))
        if (event === 'progress') onProgress(data)
        if (event === 'error') throw new Error(data.detail)
        if (event === 'final') {
          if (data.message_id !== messageId || data.user_id !== userId || !Array.isArray(data.messages)) {
            throw new Error('响应与当前消息不匹配，请重试上次发送。')
          }
          return data
        }
      }
    }
  } finally {
    await reader.cancel().catch(() => {})
    reader.releaseLock()
  }
}

export function uploadFile(userId, sessionId, file, signal) {
  const body = new FormData()
  body.append('user_id', userId)
  body.append('session_id', sessionId)
  body.append('file', file)
  return request('/api/uploads', { method: 'POST', body, signal })
}

export async function downloadArtifact(userId, id, kind, signal,sessionId) {
  const response = await fetch(`/api/networks/${segment(id)}/artifacts/${kind}?${query(userId,sessionId)}`, { signal })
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
  const extensions = { network: 'net.xml', osm: 'osm.xml', routes:'rou.xml',poly:'poly.xml', taz:'taz.xml', zones_geojson:'geojson', zones_shp:'zip', zone_ids:'csv', metadata: 'metadata.json', log: 'log.txt' }
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = (filename || `${id}.${extensions[kind]}`).replace(/[\\/]/g, '_')
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const displayValue = (value) => value === undefined || value === null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value)

export const resumeJob = (user_id, session_id, job_id, signal) => request('/api/chat/resume-job', {
  method: 'POST', signal, headers: {'Content-Type':'application/json'},
  body: JSON.stringify({user_id,session_id,job_id}),
})

export function nativePreview(user,session,path,payload,signal){
  return request('/api/netedit/'+path+(path.includes('?')?'&':'?')+query(user,session),{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload),signal
  })
}
