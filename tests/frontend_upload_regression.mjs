// Runs real API multipart requests and compiled Vue components without a browser.
import assert from 'node:assert/strict'
import fs from 'node:fs'
import http from 'node:http'
import { createRequire } from 'node:module'
import test from 'node:test'
import * as markdown from '../frontend/src/markdown.js'
import * as api from '../frontend/src/api.js'
import * as resources from '../frontend/src/resources.js'

test('verified traffic edits open the correct network and demand in both viewers', () => {
  const params={network_type:'traffic',method:'edit',operation:'reroute',parent_network_id:'net',source_sha256:'sha'}
  assert.equal(resources.trafficRoutePreview('out',params),null)
  params.route_plan_sha256='verified'
  for(const operation of ['adjust_od','reroute']){
    const descriptor=resources.trafficRoutePreview('out',{...params,operation})
    assert.equal(descriptor.network_id,'net')
    assert.deepEqual(api.visualizationBody(descriptor),{operation:'traffic_routes',expected_source_sha256:'sha',demand_id:'out'})
  }
  assert.equal(resources.trafficRoutePreview('out',{...params,operation:'scale_global'}),null)
})

test('resource titles use the actual output filename before UUID or generic name', () => {
  const filename = 'simplified_network_20261214_094509_617188.net.xml'
  assert.equal(resources.resourceTitle({type:'network',id:'uuid',filename,name:'generic',title:'old title'}), filename)
  assert.equal(resources.resourceTitle({type:'network',id:'uuid',parameters:{network_name:'custom'}}), 'custom')
})

function chatResponse(input, messages, session = input.session_id) {
  const result = {user_id:input.user_id, message_id:input.message_id, session_id:session, messages}
  return new Response('event: final\ndata: ' + JSON.stringify(result) + '\n\n', {headers:{'content-type':'text/event-stream'}})
}

test('chat stream handles fragmented Chinese, SSE heartbeats, errors and early disconnect',async()=>{
  const original = globalThis.fetch
  const get = async stream => {
    globalThis.fetch = async (_path, req) => {
      assert.equal(req.headers.Accept,'text/event-stream')
      const bytes = new TextEncoder().encode(stream)
      return new Response(new ReadableStream({start(c) {
        for (const byte of bytes) c.enqueue(Uint8Array.of(byte))
        c.close()
      }}), {headers:{'content-type':'text/event-stream; charset=utf-8'}})
    }
    return api.postChat('alice','m',{},undefined,'s',step=>steps.push(step))
  }
  const steps = []
  try {
    const res = await get(': keep-alive\n\nevent: progress\r\ndata: {"current":"检查附件"}\r\n\r\nevent: final\ndata: {"message_id":"m","user_id":"alice","messages":[{"text":"结果"}]}\n\n')
    assert.equal(steps[0].current,'检查附件')
    assert.equal(res.messages[0].text,'结果')
    await assert.rejects(get('event: progress\ndata: {}\n\n'), /连接中断/)
    await assert.rejects(get('event: error\ndata: {"detail":"过期"}\n\n'), /过期/)
    await assert.rejects(get('event: final\ndata: {"message_id":"wrong","user_id":"alice","messages":[]}\n\n'), /响应与当前消息不匹配/)
  } finally { globalThis.fetch = original }
})

const require = createRequire(new URL('../frontend/package.json', import.meta.url))
const vue = require('vue')
const { parse, compileScript } = require('@vue/compiler-sfc')
// v-model checks browser root classes when changing the sender field.
globalThis.Document ??= class Document {}
globalThis.ShadowRoot ??= class ShadowRoot {}
const tick = async () => { await vue.nextTick(); await new Promise((resolve) => setImmediate(resolve)); await vue.nextTick() }
function component(name, dependencies = {}) {
  const descriptor = parse(fs.readFileSync(new URL(`../frontend/src/components/${name}.vue`, import.meta.url), 'utf8')).descriptor
  let code = compileScript(descriptor, { id: name, inlineTemplate: true }).content
  code = code.replace(/^import\s+(.+?)\s+from\s+['"](.+?)['"]\s*$/gm, (_, bindings, path) => {
    const value = path === 'vue' ? 'vue' : path.endsWith('api.js') ? 'api' : path.endsWith('resources.js') ? 'resources' : `dependencies[${JSON.stringify(path)}]`
    return bindings.startsWith('{') ? `const ${bindings.replace(/\bas\b/g, ':')} = ${value}` : `const ${bindings} = ${value}`
  }).replace('export default', 'return')
  return new Function('vue', 'api', 'resources', 'dependencies', code)(vue, api, resources, dependencies)
}
function node(tag, text = '') {
  return { tag, tagName: tag.toUpperCase(), text, props: {}, children: [], parent: null, listeners: {},
    addEventListener(event, fn) { this.listeners[event] = fn }, removeEventListener() {},
    setAttribute(key, value) { this.props[key] = value }, removeAttribute(key) { delete this.props[key] },
    get options() { return this.children.filter(child => child.tag === 'option') },
    getRootNode() { return { activeElement: null } },
    click() { this.clicked = true }, value: '' }
}
const renderer = vue.createRenderer({
  createElement: node, createText: (text) => node('#text', text), createComment: (text) => node('#comment', text),
  setText: (target, text) => { target.text = text }, setElementText: (target, text) => { target.text = text; target.children = [] },
  patchProp: (target, key, _old, value) => {
    target.props[key] = value
    if (key === 'innerHTML') target.text = String(value || '').replace(/<[^>]*>/g, '').trimEnd()
  },
  parentNode: (target) => target.parent, nextSibling: (target) => target.parent?.children[target.parent.children.indexOf(target) + 1],
  insert(target, parent, anchor) {
    if (target.parent) target.parent.children.splice(target.parent.children.indexOf(target), 1)
    const index = anchor ? parent.children.indexOf(anchor) : -1
    parent.children.splice(index < 0 ? parent.children.length : index, 0, target); target.parent = parent
  },
  remove(target) { target.parent.children.splice(target.parent.children.indexOf(target), 1); target.parent = null },
})
const all = (root, predicate) => [root, ...root.children.flatMap((child) => all(child, predicate))].filter(predicate)
const text = (root) => root.text + root.children.map(text).join('')
const hasClass = (root, name) => String(root.props.class ?? '').split(' ').includes(name)
const uploadInputs = (root) => all(root, (item) => item.tag === 'input' && item.props.type === 'file')
const uploadButtons = (root) => all(root, (item) => item.tag === 'button' && /上传/.test(text(item)))
const chartHelpers = { './chartSeries.js': await import('../frontend/src/components/chartSeries.js') }
const DemandChart = component('DemandChart', {
  './DemandMap.vue': component('DemandMap', chartHelpers),
  './MetricsChart.vue': component('MetricsChart', chartHelpers)
})
const AgentProgress = component('AgentProgress')
const ChatPanel = component('ChatPanel', { './SignalResult.vue': component('SignalResult'), './AgentProgress.vue': AgentProgress, '../markdown.js': markdown, './DemandChart.vue': DemandChart, '../assets/SUMO_icon2.png': 'sumo.png', '../../../frontend_materials/用户.png': 'user.png' })
const fileComponents = { './ResourceFiles.vue': component('ResourceFiles') }
test('copy feedback resets after the latest successful click and clears on failure', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const writes = []
  const clipboard = { writeText: async value => { writes.push(value) } }
  const previous = Object.getOwnPropertyDescriptor(navigator, 'clipboard')
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: clipboard })
  const messages = ['第一条', '第二条'].map((text, id) => ({ id: String(id), role: 'assistant', text }))
  const root = node('root'), app = renderer.createApp(ChatPanel, { messages, draft: '', userId: 'u' })
  app.mount(root)
  try {
    const [first, second] = all(root, item => hasClass(item, 'copy-button'))
    await first.props.onClick()
    await tick()
    assert.equal(text(first), '✓')
    t.mock.timers.tick(1000)
    await first.props.onClick()
    t.mock.timers.tick(600)
    await tick()
    assert.equal(text(first), '✓')
    t.mock.timers.tick(900)
    await tick()
    assert.equal(text(first), '📋')
    assert.equal(first.props.title, '复制文字')
    await first.props.onClick()
    await second.props.onClick()
    await tick()
    assert.equal(text(first), '📋')
    assert.equal(text(second), '✓')
    assert.deepEqual(writes, ['第一条', '第一条', '第一条', '第二条'])
    clipboard.writeText = async () => { throw new Error('denied') }
    await second.props.onClick()
    await tick()
    assert.equal(text(second), '📋')
    assert.match(text(root), /复制失败/)
  } finally {
    app.unmount()
    if (previous) Object.defineProperty(navigator, 'clipboard', previous)
    else delete navigator.clipboard
  }
})
const ResourceCard = component('ResourceCard',fileComponents)
const ResourcePanel = component('ResourcePanel', { ...fileComponents, './ResourceCard.vue': ResourceCard })
const SessionPanel = component('SessionPanel')
const Workspace = component('Workspace', { './ChatPanel.vue': ChatPanel, './ResourcePanel.vue': ResourcePanel, './SessionPanel.vue':SessionPanel })

test('inline demand charts render from history, with no selection buttons or raw markup', async () => {
  const charts = ['heatmap','route','edge','od','turns','donut','bars','mix'].map((kind,index) => ({
    id:String(index),role:'assistant',text:'计划车辆',
    chart:{kind,title:'计划分布',items:[{label:kind==='turns'?'直行':'<b>首段</b>',count:3,points:[[40,50],[120,80]]}],
      context:[[[0,100],[110,200]]],before_mix:{bus:1,passenger:2},after_mix:{bus:2,passenger:1}}
  }))
  const root=node('root'), app=renderer.createApp(ChatPanel,{messages:charts,draft:'',userId:'u'})
  app.mount(root)
  try {
    await tick()
    const figures=all(root,n=>hasClass(n,'demand-chart'))
    assert.equal(figures.length,8)
    assert.ok(figures.every(f=>all(f,n=>n.tag==='button').length===0))
    assert.ok(figures.slice(0,4).every(f=>all(f,n=>n.tag==='svg').length===1))
    assert.match(text(figures[4]),/直行/)
    assert.match(text(figures[5]),/<b>首段<\/b>/)
    assert.match(text(figures[6]),/3/)
    assert.match(text(figures[7]),/修改前.*公交车.*乘用车.*修改后/)
  } finally {app.unmount()}
})

test('paired route upload and reusable route input keep the source demand role', async () => {
  const root=node('root'),uploads=[]
  const app=renderer.createApp(ChatPanel,{messages:[],draft:'',userId:'u',onUpload:v=>uploads.push(v)})
  app.mount(root)
  try {
    const picker=uploadInputs(root)[0]
    assert.equal(picker.props.accept,'.xml,.csv,.json,.geojson,.zip')
    assert.ok('multiple' in picker.props)
    const files=[new File(['<routes/>'],'a.rou.xml'),new File(['<net/>'],'b.net.xml')]
    picker.props.onChange({target:{files}})
    assert.deepEqual(uploads,[files])
  } finally {app.unmount()}
  const input={type:'demand_input',role:'source_demand',records:3,filename:'a.rou.xml',id:'i',session_id:'s'}
  const edited={type:'demand',id:'d',metadata:{method:'edit',vehicle_count:5},filename:'edit.rou.xml',
    session_id:'s',parameters:{demand_id:'i'}}
  const sent=[],panel=renderer.createApp(ResourcePanel,{resources:[input,edited],categories:resources.RESOURCE_TYPES,onSend:r=>sent.push(r)})
  panel.mount(root)
  try {
    all(root,n=>n.props.id==='tab-demand')[0].props.onClick()
    await tick()
    assert.equal(all(root,n=>n.tag==='article').length,1)
    assert.match(text(root),/已修改.*5.*源车流.*a\.rou\.xml.*3 条/s)
    for (const button of all(root,n=>n.tag==='button' && /添加车流/.test(text(n)))) button.props.onClick()
    assert.deepEqual(sent.map(r=>r.id),['d','i'])
  } finally {panel.unmount()}
})

test('Workspace restores demand charts and only shows edit comparisons for jobs in this session history', async t => {
  const chart={kind:'donut',title:'车型占比',items:[{label:'bus',count:2}]}
  const mix={kind:'mix',title:'修改对比',before_mix:{bus:2},after_mix:{passenger:2}}
  const jobs=[
    {id:'mine',status:'SUCCESS',notification:'过时文本',chart:mix},
    {id:'other',status:'SUCCESS',notification:'其他会话',chart:mix}
  ]
  let poll
  t.mock.method(globalThis,'setInterval',callback=>{poll=callback;return 0})
  t.mock.method(globalThis,'fetch',async path=>{
    const result=path.startsWith('/api/sessions')?{sessions:[{session_id:'one'}],current_session_id:'one'}
      :path.startsWith('/api/chat/history')?{messages:[{role:'bot',text:'计划车辆',chart},
        {role:'bot',text:'已提交',object:{type:'job',id:'mine'}},
        {role:'bot',text:'修改完成',interaction:{kind:'job_result',job_id:'mine'},chart:mix},
        {role:'user',text:'我想查询车流总数'}, {role:'bot',text:'车辆总数'}]}
      :path.startsWith('/api/jobs')?{jobs}:{}
    return new Response(JSON.stringify(result))
  })
  const root=node('root'),app=renderer.createApp(Workspace)
  app.mount(root)
  try {
    await tick();poll();await tick()
    assert.equal(all(root,n=>hasClass(n,'demand-chart')).length,2)
    assert.match(text(root),/车型占比.*修改完成.*修改对比.*修改前.*修改后/)
    assert.doesNotMatch(text(root),/其他会话/)
    assert.match(text(root),/已提交.*修改完成.*我想查询车流总数.*车辆总数/)
    assert.equal(text(root).split('修改完成').length, 2)
  } finally {app.unmount()}
})

test('OD card shows final vehicle count for either demand unit', async () => {
  for (const quantity of [{vehicle_count:5},{rate_vph:120}]) {
    const root=node('root')
    const app=renderer.createApp(ResourceCard,{resource:{id:'od',type:'demand',filename:'od.rou.xml',
      parameters:{method:'od_pair',origin:'inA',destination:'outB',...quantity},
      metadata:{method:'od_pair',vehicle_count:5,begin:0,end:150}},category:{symbol:'T'}})
    app.mount(root)
    try {
      await vue.nextTick()
      assert.match(text(root),/车辆总数：5 辆/)
      assert.doesNotMatch(text(root),/小时流率|inA|outB/)
      assert.doesNotMatch(text(root),/目标|车流程度|泊松/)
    } finally {app.unmount()}
  }
})

test('Edge OD CSV shows the same generation method and total', async () => {
  const root=node('root')
  const app=renderer.createApp(ResourceCard,{resource:{id:'od',type:'demand',filename:'od.rou.xml',
    parameters:{method:'od_pair',inputs:{edge_od:'csv'}},
    metadata:{vehicle_count:8,traffic_validation:{input_records:2}}},category:{symbol:'T'}})
  app.mount(root)
  try {
    await vue.nextTick()
    assert.match(text(root),/生成方式：指定起终点（Edge ID）/)
    assert.match(text(root),/车辆总数：8 辆/)
    assert.doesNotMatch(text(root),/→|undefined|null/)
  } finally {app.unmount()}
})

test('demand cards omit diagnostics while showing the final file count', async () => {
  const root=node('root')
  const app=renderer.createApp(ResourceCard,{resource:{id:'measured',type:'demand',filename:'traffic.rou.xml',
    metadata:{vehicle_count:100,begin:0,end:3600,target_level:'heavy',achieved_level:'medium',target_met:false,
      load_metrics:{planned:100,inserted:70,completed:50,waiting_to_depart:30,mean_queue_m:25.4,
        mean_speed_mps:8.2,mean_depart_delay_s:3.1,mean_pending_depart_delay_s:90}}},
    category:{label:'车流',symbol:'T',sendable:true}})
  app.mount(root)
  try { await vue.nextTick();assert.doesNotMatch(text(root),/目标|实测|已进入|发车平均延迟/)
    assert.match(text(root),/车辆总数：100 辆.*时段：0–3600 秒/)
  } finally {app.unmount()}
})

test('API sends a real multipart file with stable owner/session fields and propagates HTTP failures', async () => {
  assert.equal(typeof api.uploadFile, 'function', 'API must expose uploadFile')
  const received = []
  const server = http.createServer(async (request, response) => {
    const form = await new Request('http://localhost/api/uploads', { method: 'POST', headers: request.headers, body: request, duplex: 'half' }).formData()
    const file = form.get('file')
    received.push({ text: form.get('text'), url: request.url, owner: form.get('user_id'), session: form.get('session_id'), task: form.get('task_id'), id: form.get('message_id'), filename: file.name, data: await file.text() })
    response.setHeader('Content-Type', 'application/json')
    if (received.length === 2) { response.statusCode = 422; response.end(JSON.stringify({ detail: '文件无效' })) }
    else response.end(JSON.stringify({ resource_id: 'file-id' }))
  })
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const original = globalThis.fetch
  globalThis.fetch = (path, options) => original(`http://127.0.0.1:${server.address().port}${path}`, options)
  try {
    const file = new File(['{"type":"Polygon"}'], '区域.geojson', { type: 'application/geo+json' })
    assert.equal((await api.uploadFile('owner a', 'session-a', file, new AbortController().signal)).resource_id, 'file-id')
    assert.deepEqual(received[0], { text: null, url: '/api/uploads', owner: 'owner a', session: 'session-a', task: null, id: null, filename: '区域.geojson', data: '{"type":"Polygon"}' })
    await assert.rejects(api.uploadFile('owner a', 'session-a', file), /文件无效/)
  } finally { globalThis.fetch = original; await new Promise((resolve) => server.close(resolve)) }
})

test('file input belongs to the composer even before the first reply', async () => {
  const root = node('root'), app = renderer.createApp(ChatPanel,{messages:[],draft:'',userId:'u'})
  app.mount(root)
  try {
    assert.equal(uploadInputs(root).length, 1)
    assert.equal(uploadInputs(all(root,n=>hasClass(n,'composer'))[0]).length, 1)
    assert.equal(all(root,n=>n.props['aria-label']==='添加附件').length, 1)
  } finally {app.unmount()}
})

test('Workspace uploads show filenames, retain file/id on retry, and abort owner changes and unmounts', async () => {
  const original = globalThis.fetch, originalInterval = globalThis.setInterval
  let mode = 'fail', pending, lastSignal, finishChat
  const forms = [], chatCalls = []
  globalThis.fetch = async (path, options = {}) => {
    if (path.startsWith('/api/sessions')) return new Response('{"sessions":[{"session_id":"test-session","title":"测试会话"}],"current_session_id":"test-session"}')
    if (path.startsWith('/api/chat/history')) return new Response(JSON.stringify({ messages: [{ id: 'prompt', role: 'assistant', text: '上传区域', interaction:{id:'task-a',active:true} }] }))
    if (path.startsWith('/api/networks')) return new Response('{"networks":[]}')
    if (path.startsWith('/api/jobs')) return new Response('{"jobs":[]}')
    if (path === '/api/chat') {
      chatCalls.push(JSON.parse(options.body))
      if (chatCalls.length === 1) return new Promise(resolve => { finishChat = resolve })
      return chatResponse(chatCalls.at(-1),[{text:'普通消息已收到'}])
    }
    if (path !== '/api/uploads') throw new Error(`Unexpected ${path}`)
    forms.push(options.body); lastSignal = options.signal
    if (mode === 'pending') return new Promise((resolve) => { pending = resolve })
    if (mode === 'fail') return new Response('{"detail":"上传失败，请重试"}', { status: 422 })
    return new Response('{"resource_id":"f1","type":"file","name":"selected.geojson"}')
  }
  globalThis.setInterval = () => 0
  const root = node('root'), app = renderer.createApp(Workspace)
  app.mount(root); await tick()
  try {
    const file = new File(['{}'], 'selected.geojson')
    const composer = all(root, (item) => item.tag === 'input' && item.props.id === 'message-input')[0]
    composer.props.onInput({ target: { value: '确认前的草稿' } }); await tick()
    const pick = () => uploadInputs(root)[0].props.onChange({target:{files:[file]}})
    pick(); await tick()
    assert.match(text(root),/上传失败/)
    assert.equal(chatCalls.length,0)
    mode='success'
    all(root,n=>n.tag==='button' && text(n)==='重试上传')[0].props.onClick()
    await tick()
    assert.equal(forms.length,2)
    assert.equal(chatCalls.length,0)
    assert.equal(composer.props.value,'确认前的草稿')
    const form = all(root,n=>hasClass(n,'composer'))[0]
    form.props.onSubmit({preventDefault(){}}); await tick()
    assert.equal(chatCalls[0].text,'确认前的草稿')
    assert.deepEqual(chatCalls[0].attachments,[{resource_id:'f1',type:'file'}])
    assert.match(text(root),/selected.geojson/)
    assert.equal(composer.props.value,'')
    assert.equal(composer.props.placeholder,'询问 SUMO Agent')
    assert.match(text(root),/确认前的草稿/)
    finishChat(new Response('{"detail":"发送失败"}',{status:503}))
    await tick()
    assert.equal(composer.props.value,'确认前的草稿')
    form.props.onSubmit({preventDefault(){}}); await tick()
    assert.deepEqual(chatCalls[0],chatCalls[1])
    assert.equal(forms.length,2)
    assert.equal(composer.props.value,'')
    pick(); await tick()
    all(root,n=>n.props['aria-label']==='移除 selected.geojson')[0].props.onClick(); await tick()
    assert.equal(all(root,n=>hasClass(n,'pending-files')).length,0)
    mode='pending'; pick(); await tick()
    const previous=lastSignal
    const user = all(root,n=>n.props.id==='user-id')[0]
    user.props['onUpdate:modelValue']('other')
    user.props.onChange()
    await tick()
    assert.ok(previous.aborted)
    pending(new Response('{"resource_id":"aborted","name":"stale.csv"}'))
    await tick()
    assert.doesNotMatch(text(root),/stale.csv/)
    pick(); await tick()
  } finally {
    app.unmount()
    globalThis.fetch=original
    globalThis.setInterval=originalInterval
  }
  assert.ok(lastSignal.aborted)
})

test('generated resources keep internal review metadata out of the visible resource card', async () => {
  const root = node('root')
  const app = renderer.createApp(ResourceCard, { resource: { id: 'n1', type: 'network', status: 'SUCCESS', metadata: { nodes: 4, edges: 8, quality_status: 'review_required' } }, category: { label: '路网', symbol: 'N', sendable: true } })
  app.mount(root)
  try { assert.match(text(root), /已生成/); assert.doesNotMatch(text(root), /待检查|review_required/); assert.match(text(root), /节点数量：4 个.*道路数量：8 条/) } finally { app.unmount() }
})

test('terminal jobs notify in chat once, survive reload, and never appear in the resource sidebar', async () => {
  const original = globalThis.fetch, originalInterval = globalThis.setInterval
  const sent = []
  let poll, status = 'RUNNING', delivered = false
  globalThis.setInterval = (callback) => { poll = callback; return 0 }
  globalThis.fetch = async (path, options) => {
    if (path === '/api/chat/resume-job') {
      assert.equal(delivered,false)
      delivered = true
      return new Response('{"resumed":true}')
    }
    if (path === '/api/chat') {
      sent.push(JSON.parse(options.body))
      return chatResponse(sent.at(-1),[{text:'已重新提交真实路网生成任务',object:{type:'job',id:'j2'}}])
    }
    if (path.startsWith('/api/sessions')) return new Response('{"sessions":[{"session_id":"test-session","title":"测试会话"}],"current_session_id":"test-session"}')
    if (path.startsWith('/api/chat/history')) return new Response(JSON.stringify({ messages: [
      { role: 'bot', text: '已提交路网生成任务，正在处理，请稍等。', object: { type: 'job', id: 'j1', attributes: {} } },
      ...(delivered ? [{role:'bot',text:'道路数据下载失败，请稍后回复“请重试”。',interaction:{kind:'job_result',job_id:'j1'}}] : []),
    ] }))
    if (path.startsWith('/api/networks')) return new Response('{"networks":[]}')
    if (path.startsWith('/api/jobs')) return new Response(JSON.stringify({ jobs: [
      { id: 'j1', status, error: 'PRIVATE TRACEBACK open64' },
    ] }))
    throw new Error(`Unexpected ${path}`)
  }
  const root = node('root'), app = renderer.createApp(Workspace); app.mount(root)
  try {
    await tick(); assert.doesNotMatch(text(root), /任务记录|PRIVATE TRACEBACK/)
    status = 'FAILED'; poll(); await tick(); poll(); await tick()
    assert.equal((text(root).match(/道路数据下载失败，请稍后回复“请重试”。/g) || []).length, 1)
    assert.doesNotMatch(text(root), /任务记录|PRIVATE TRACEBACK/)
    app.unmount()
    const reloaded = renderer.createApp(Workspace); reloaded.mount(root)
    try {
      await tick()
      assert.equal((text(root).match(/道路数据下载失败，请稍后回复“请重试”。/g) || []).length, 1)
      all(root, item => item.props.id === 'message-input')[0].props.onInput({target:{value:'请重试'}})
      await tick()
      all(root, item => item.tag === 'form')[0].props.onSubmit({preventDefault(){}})
      await tick()
      assert.equal(sent.length, 1)
      assert.equal(sent[0].text, '请重试')
      assert.equal(sent[0].session_id, 'test-session')
      assert.match(text(root), /已重新提交真实路网生成任务/)
    }
    finally { reloaded.unmount() }
  } finally { if (app._container) app.unmount(); globalThis.fetch = original; globalThis.setInterval = originalInterval }
})

test('session switching scopes history, aborts old replies, and creates a fresh persisted session', async () => {
  const original=globalThis.fetch, interval=globalThis.setInterval
  let pending,oldSignal
  const sent=[]
  globalThis.setInterval=()=>0
  globalThis.fetch=async(path,options={})=>{
    if(path==='/api/sessions' && options.method==='POST') return new Response('{"session_id":"three","title":"新会话"}')
    if(path.startsWith('/api/sessions')) return new Response('{"sessions":[{"session_id":"one","title":"会话一"},{"session_id":"two","title":"会话二"}],"current_session_id":"one"}')
    if(path.startsWith('/api/chat/history')) return new Response(JSON.stringify({messages:[{role:'bot',text:path.includes('session_id=two')?'SECOND SESSION':'FIRST SESSION'}]}))
    if(path.startsWith('/api/networks')) return new Response('{"networks":[]}')
    if(path.startsWith('/api/jobs')) return new Response('{"jobs":[]}')
    if(path==='/api/chat') { sent.push(JSON.parse(options.body));oldSignal=options.signal;return await new Promise(resolve=>{pending=resolve}) }
    throw new Error(path)
  }
  const root=node('root'),app=renderer.createApp(Workspace);app.mount(root)
  try {
    await tick();assert.match(text(root),/FIRST SESSION/)
    const input=all(root,item=>item.props.id==='message-input')[0]
    input.props.onInput({target:{value:'旧会话问题'}});await tick()
    all(root,item=>item.tag==='form')[0].props.onSubmit({preventDefault(){}});await tick()
    assert.equal(sent[0].session_id,'one')
    const second=all(root,item=>hasClass(item,'session-item') && /会话二/.test(text(item)))[0]
    second.props.onClick();await tick();assert.equal(oldSignal.aborted,true)
    pending(chatResponse(sent[0],[{text:'STALE FIRST REPLY'}]));await tick()
    assert.match(text(root),/SECOND SESSION/);assert.doesNotMatch(text(root),/STALE FIRST REPLY|旧会话问题|FIRST SESSION/)
    const create=all(root,item=>item.tag==='button' && /新建会话/.test(text(item)))[0]
    create.props.onClick();await tick()
    assert.match(text(root),/three/)
  } finally {app.unmount();globalThis.fetch=original;globalThis.setInterval=interval}
})

test('chat uses the user image and user_id, without turn headers or duplicate create buttons', async () => {
  const root=node('root'),app=renderer.createApp(ChatPanel,{messages:[{id:'u',role:'user',text:'hello'}],draft:'',userId:'u1'})
  app.mount(root);await tick()
  try {
    assert.doesNotMatch(text(root),/Turn|对话轮次|新对话|你|sender_id/)
    assert.match(text(root),/user_id/)
    const image=all(root,item=>item.tag==='img' && item.props.alt==='用户')[0]
    assert.equal(image.props.src,'user.png')
  } finally {app.unmount()}
})

test('session deletion calls the backend, selects a survivor and survives reload', async () => {
  const original=globalThis.fetch,interval=globalThis.setInterval
  let entries=[{session_id:'one',title:'first'},{session_id:'two',title:'second'}],deleted=[]
  globalThis.setInterval=()=>0
  globalThis.fetch=async(path,options={})=>{
    if(options.method==='DELETE') {
      deleted.push(path);entries=entries.filter(e=>e.session_id!=='one')
      return new Response(JSON.stringify({sessions:entries,current_session_id:'two',deleted_session_id:'one'}))
    }
    if(path.startsWith('/api/sessions'))return new Response(JSON.stringify({sessions:entries,current_session_id:entries[0].session_id}))
    if(path.startsWith('/api/chat/history'))return new Response(JSON.stringify({messages:[{role:'bot',text:path.includes('session_id=two')?'SECOND HISTORY':'FIRST HISTORY'}]}))
    if(path.startsWith('/api/networks'))return new Response('{"networks":[]}')
    if(path.startsWith('/api/jobs'))return new Response('{"jobs":[]}')
    throw new Error(path)
  }
  const root=node('root');let app=renderer.createApp(Workspace);app.mount(root)
  try {
    await tick();assert.equal(all(root,item=>hasClass(item,'session-item')).length,2)
    all(root,item=>hasClass(item,'session-delete'))[0].props.onClick();await tick()
    all(root,item=>item.tag==='button' && text(item)==='确认删除')[0].props.onClick();await tick()
    assert.equal(deleted.length,1);assert.match(deleted[0],/\/api\/sessions\/one\?user_id=/)
    assert.match(text(root),/SECOND HISTORY/);assert.doesNotMatch(text(root),/FIRST HISTORY/)
    app.unmount();app=renderer.createApp(Workspace);app.mount(root);await tick()
    assert.equal(all(root,item=>hasClass(item,'session-item')).length,1)
    assert.match(text(root),/SECOND HISTORY/)
  } finally {app.unmount();globalThis.fetch=original;globalThis.setInterval=interval}
})

test('an expired chat response switches to the replacement session instead of retaining stale history', async () => {
  const original=globalThis.fetch,interval=globalThis.setInterval
  globalThis.setInterval=()=>0
  globalThis.fetch=async(path,options={})=>{
    if(path.startsWith('/api/sessions'))return new Response('{"sessions":[{"session_id":"old","title":"old"},{"session_id":"new","title":"new"}],"current_session_id":"old"}')
    if(path.startsWith('/api/chat/history'))return new Response(JSON.stringify({messages:[{role:'bot',text:path.includes('session_id=new')?'NEW SESSION HISTORY':'STALE OLD HISTORY'}]}))
    if(path.startsWith('/api/networks'))return new Response('{"networks":[]}')
    if(path.startsWith('/api/jobs'))return new Response('{"jobs":[]}')
    if(path==='/api/chat')return chatResponse(JSON.parse(options.body),[{text:'replaced'}],'new')
    throw new Error(path)
  }
  const root=node('root'),app=renderer.createApp(Workspace);app.mount(root)
  try {
    await tick()
    all(root,item=>item.props.id==='message-input')[0].props.onInput({target:{value:'next'}});await tick()
    all(root,item=>item.tag==='form')[0].props.onSubmit({preventDefault(){}});await tick()
    assert.match(text(root),/NEW SESSION HISTORY/);assert.doesNotMatch(text(root),/STALE OLD HISTORY/)
  } finally {app.unmount();globalThis.fetch=original;globalThis.setInterval=interval}
})

test('pending deletion blocks composer sends until the selected session transition completes', async () => {
  const original=globalThis.fetch,interval=globalThis.setInterval
  let finishDelete,chats=0
  globalThis.setInterval=()=>0
  globalThis.fetch=async(path,options={})=>{
    if(options.method==='DELETE')return new Promise(resolve=>{finishDelete=resolve})
    if(path.startsWith('/api/sessions'))return new Response('{"sessions":[{"session_id":"one","title":"first"},{"session_id":"two","title":"second"}],"current_session_id":"one"}')
    if(path.startsWith('/api/chat/history'))return new Response('{"messages":[]}')
    if(path.startsWith('/api/networks'))return new Response('{"networks":[]}')
    if(path.startsWith('/api/jobs'))return new Response('{"jobs":[]}')
    if(path==='/api/chat'){chats++;return new Response('{"messages":[]}')}
    throw new Error(path)
  }
  const root=node('root'),app=renderer.createApp(Workspace);app.mount(root)
  try {
    await tick()
    const input=all(root,item=>item.props.id==='message-input')[0]
    input.props.onInput({target:{value:'draft before deletion'}});await tick()
    all(root,item=>hasClass(item,'session-delete'))[0].props.onClick();await tick()
    all(root,item=>item.tag==='button' && text(item)==='确认删除')[0].props.onClick();await tick()
    assert.equal(input.props.disabled,true)
    assert.equal(input.props.value,'draft before deletion')
    all(root,item=>item.tag==='form')[0].props.onSubmit({preventDefault(){}});await tick()
    assert.equal(chats,0)
    finishDelete(new Response('{"sessions":[{"session_id":"two","title":"second"}],"current_session_id":"two"}'));await tick()
    assert.equal(input.props.disabled,false)
  } finally {app.unmount();globalThis.fetch=original;globalThis.setInterval=interval}
})

test('visualization API forwards exact IDs and version bindings without submitting an edit', async () => {
  const original=globalThis.fetch,calls=[]
  globalThis.fetch=async(path,options)=>{calls.push({path,options});return new Response('{"edges":[],"selected_edges":["east"]}')}
  try {
    await api.visualizeNetwork('owner a','net',{operation:'edit_target',edge_ids:['east'],expected_source_sha256:'a'.repeat(64),
      task_id:'task',plan_fingerprint:'b'.repeat(64),plan:{operation:'delete_edges'},title:'preview'},undefined,'session-a')
    assert.equal(calls.length,1);assert.match(calls[0].path,/visualization\?user_id=owner%20a&session_id=session-a/)
    const body=JSON.parse(calls[0].options.body);assert.deepEqual(body.edge_ids,['east']);assert.equal(body.task_id,'task')
    assert.equal(body.plan_fingerprint,'b'.repeat(64));assert.equal(body.plan,undefined)
  } finally {globalThis.fetch=original}
})

test('edit confirmation preview button emits the server descriptor and does not confirm', async () => {
  const descriptor={network_id:'n1',operation:'edit_target',edge_ids:['east'],title:'查看修改目标与计划',stage:'planned'}
  const root=node('root'),events=[]
  const app=renderer.createApp(ChatPanel,{messages:[{id:'preview',role:'assistant',text:'请确认修改',visualization:descriptor}],draft:'',userId:'u1',onPreview:value=>events.push(value),onSend:()=>assert.fail('Viewing cannot authorize an edit')})
  app.mount(root);await tick()
  try {const button=all(root,item=>hasClass(item,'preview-button'))[0];assert.ok(button);button.props.onClick();assert.deepEqual(events,[descriptor])}
  finally {app.unmount()}
})

test('traffic API lists are scoped to the current user and session', async () => {
  const original=globalThis.fetch,calls=[]
  globalThis.fetch=async path=>{calls.push(path);return new Response('{}')}
  try {
    await api.getTraffic('owner a',undefined,'session-a');await api.getTrafficInputs('owner a',undefined,'session-a')
    assert.equal(calls.length,2)
    assert.match(calls[0],/\/api\/traffic\?user_id=owner%20a&session_id=session-a/)
    assert.match(calls[1],/\/api\/traffic-inputs\?user_id=owner%20a&session_id=session-a/)
  } finally {globalThis.fetch=original}
})

test('traffic tab renders generated demand and reusable inputs with send controls', async () => {
  const Panel=ResourcePanel
  const input={id:'input-one',type:'demand_input',filename:'counts.csv',role:'counts',records:2}
  const demand={id:'demand-one',type:'demand',filename:'traffic_test.rou.xml',artifacts:['routes'],metadata:{vehicle_count:5,begin:0,end:60}}
  const root=node('root'),sent=[]
  const app=renderer.createApp(Panel,{resources:[input,demand],categories:resources.RESOURCE_TYPES,onSend:value=>sent.push(value)})
  app.mount(root);await tick()
  try {
    all(root,item=>item.props.id==='tab-demand')[0].props.onClick();await tick()
    assert.match(text(root),/counts.csv/);assert.match(text(root),/traffic_test.rou.xml/)
    const buttons=all(root,item=>item.tag==='button' && /添加输入数据/.test(text(item)))
    assert.equal(buttons.length,1);buttons[0].props.onClick();assert.deepEqual(sent,[input])
    assert.equal(all(root,item=>item.tag==='button' && /下载简洁查看包/.test(text(item))).length,0)
  } finally {app.unmount()}
})

test('confirmation and job notifications do not control the composer',async()=>{
  const root=node('root'), app=renderer.createApp(ChatPanel,{messages:[
    {id:'p',role:'assistant',text:'核对',interaction:{id:'confirm',kind:'confirm'}},
    {id:'n',role:'assistant',text:'完成',interaction:{kind:'notification'}}],draft:'',userId:'u'})
  app.mount(root)
  try {
    assert.equal(uploadInputs(root).length,1)
    assert.ok(!uploadInputs(root)[0].props.disabled)
    assert.equal(all(root,n=>n.tag==='button' && /指定输出目录|确认执行|取消任务/.test(text(n))).length,0)
  } finally {app.unmount()}
})

test('all artifact download links include the active session', async t => {
  const requests = []
  t.mock.method(globalThis, 'fetch', async url => {
    requests.push(new URL(url, 'http://test'))
    return new Response('{"detail":"stop before saving file"}', {status:404})
  })
  for (const kind of ['network','routes','poly','log','metadata']) {
    await assert.rejects(api.downloadArtifact('user A','net',kind,undefined,'session B'),/stop before saving file/)
    const params = requests.at(-1).searchParams
    assert.equal(params.get('user_id'),'user A')
    assert.equal(params.get('session_id'),'session B')
  }
})

test('session label and timestamps use Shanghai time even when browser uses UTC', () => {
  const root=node('root'),started_at=Date.parse('2026-12-17T16:37:10Z')/1000
  const app=renderer.createApp(SessionPanel,{sessions:[{session_id:'x',label:'session_101',started_at,updated_at:started_at+60}]})
  app.mount(root)
  try {
    assert.match(text(root),/session_101 · 12-18 00:37/)
    const item=all(root,n=>n.props.class==='session-item')[0]
    assert.match(item.props.title,/2026-12-18 00:37:10.*00:38:10/s)
  } finally {app.unmount()}
})

test('real area methods and all demand generators have readable labels',()=>{
  for (const mode of ['place_area','bbox','coordinate_radius','polygon','od_extent','taz_extent']) {
    const method=resources.generationMethod({type:'network',parameters:{network_type:'real',area_mode:mode}})
    assert.ok(method.startsWith('真实路网_') && method.endsWith('（'+mode+'）'))
    if(mode==='bbox')assert.equal(method,'真实路网_边界框（bbox）')
  }
  for (const method of ['random','od_pair','geo_od','taz_od','turn_ratio','detector','gps']) {
    assert.match(resources.generationMethod({type:'demand',parameters:{method}}),/[一-龥]/)
  }
})

test('resource grouping uses scoped IDs, folds unused uploads, orders by completion and handles shared inputs',()=>{
  const input={id:'one',type:'demand_input',role:'counts',name:'same.csv',session_id:'s'}
  const old={id:'a',session_id:'s',type:'demand',parameters:{inputs:{counts:'one'}},resource_at:'2026-12-17T16:00:00Z'}
  const newer={...old,id:'b',created_at:'2025-01-01T00:00:00',resource_at:'2026-12-18T01:00:00Z'}
  const uploaded={...input,id:'rou',role:'source_demand',created_at:'2026-12-18T00:00:00Z'}
  const orphan={...input,id:'two'}
  const area={id:'polygon',type:'region_input',session_id:'s'}
  const net={id:'n',session_id:'s',type:'network',parameters:{upload_id:'polygon'}}
  const items=[old,newer,input,uploaded,orphan,area,net]
  const group=resources.groupResources(items,'demand')
  assert.deepEqual(group.cards.map(x=>x.id),['b','a'])
  assert.deepEqual(group.unlinked,[uploaded,orphan])
  for(const card of group.cards)assert.deepEqual(card.inputFiles,[input])
  assert.deepEqual(resources.groupResources(items,'network').cards[0].inputFiles,[area])
  assert.deepEqual(resources.groupResources([old,{...input,session_id:'other'}],'demand').cards[0].inputFiles,[])
})

test('network resource files keep area inputs reusable and bundle actions separate', async () => {
  const area={type:'region_input',name:'area.geojson',id:'file',session_id:'s'}
  const net={id:'n',type:'network',session_id:'s',filename:'area.net.xml',
    parameters:{network_type:'real',area_mode:'polygon',upload_id:'file'},artifacts:['network','taz','zones_geojson','poly']}
  const root=node('root'),sent=[],downloads=[],bundles=[]
  const app=renderer.createApp(ResourcePanel,{resources:[area,net],categories:resources.RESOURCE_TYPES,
    onSend:r=>sent.push(r.id),onDownload:(r,k)=>downloads.push([r.id,k]),onBundle:(r,k)=>bundles.push([r.id,k])})
  app.mount(root)
  try {
    await tick()
    assert.equal(all(root,n=>n.tag==='article').length,1)
    assert.match(text(root),/交通分区文件/)
    assert.doesNotMatch(text(root),/未关联/)
    const click=(label)=>all(root,n=>n.tag==='button' && text(n).includes(label))[0].props.onClick()
    click('添加输入数据')
    click('下载输入文件')
    click('交通分区 .taz.xml')
    click('下载背景查看包')
    assert.deepEqual(sent,['file'])
    assert.deepEqual(downloads,[['file','original'],['n','taz']])
    assert.deepEqual(bundles,[['n','context']])
  } finally {app.unmount()}
})

test('network uploads link across tabs by exact ID, not name, and generated sources keep their own cards',()=>{
  const local={type:'network',filename:'same.net.xml',session_id:'s',id:'local',parameters:{network_type:'uploaded'}}
  const real={...local,id:'real',parameters:{network_type:'real'}}
  const edit={...real,id:'edit',parameters:{network_type:'edited',parent_network_id:'local'}}
  const a={type:'demand',id:'a',session_id:'s',parameters:{network_id:'local'}}
  const b={...a,id:'b'}
  const c={...a,id:'c',parameters:{network_id:'real',inputs:{route_pool:'b'}}}
  const d={...a,id:'d',parameters:{parent_network_id:'edit',demand_id:'a',method:'edit'}}
  const group=(items)=>resources.groupResources(items,'network')
  assert.deepEqual(group([local,real]).unlinked,[local])
  assert.deepEqual(group([local,a]),{cards:[],unlinked:[]})
  assert.deepEqual(group([local,{...a,session_id:'other'}]).unlinked,[local])
  const items=[local,real,edit,a,b,c,d]
  const roads=group(items)
  assert.deepEqual(roads.cards.map(r=>r.id),['real','edit'])
  assert.deepEqual(roads.cards[1].inputFiles,[local])
  assert.deepEqual(roads.unlinked,[])
  const flows=resources.groupResources(items,'demand')
  assert.deepEqual(flows.cards.map(r=>[r.id,r.inputFiles.map(f=>f.id)]),
    [['d',['edit','a']],['c',['real','b']],['b',['local']],['a',['local']]])
  assert.equal(flows.cards[0].source_filename,'same.net.xml')
  assert.equal(local.inputFiles,undefined)
})

test('unattached and linked network inputs preserve preview, send and download actions', async()=>{
  const local={type:'network',filename:'test.net.xml',id:'n',session_id:'s',parameters:{network_type:'uploaded'},artifacts:['network']}
  const flow={type:'demand',id:'out',session_id:'s',parameters:{network_id:'n'}}
  const root=node('root'),sent=[],downloads=[],views=[],bundles=[],items=vue.ref([local])
  const app=renderer.createApp({render:()=>vue.h(ResourcePanel,{resources:items.value,categories:resources.RESOURCE_TYPES,
    onSend:r=>sent.push(r.id),onDownload:(r,k)=>downloads.push([r.id,k]),onPreview:d=>views.push(d.network_id),
    onBundle:(r,k)=>bundles.push([r.id,k])})})
  app.mount(root)
  try {
    const check=()=>{
      const files=all(root,n=>hasClass(n,'input-file'))
      assert.equal(files.length,1)
      for (const label of ['添加路网','查看路网','下载输入文件','下载简洁查看包']) {
        all(files[0],n=>n.tag==='button' && text(n)===label)[0].props.onClick()
      }
    }
    await tick()
    assert.equal(all(root,n=>n.tag==='article').length,0)
    assert.match(text(root),/未关联的输入文件（1）/)
    check()
    items.value=[local,flow]
    await tick()
    assert.doesNotMatch(text(root),/未关联/)
    assert.match(text(root),/对应车流的“资源文件”/)
    all(root,n=>n.props.id==='tab-demand')[0].props.onClick()
    await tick()
    assert.match(text(root),/源路网：test.net.xml/)
    check()
    assert.deepEqual(sent,['n','n'])
    assert.deepEqual(views,['n','n'])
    assert.deepEqual(bundles,[['n','simple'],['n','simple']])
    assert.deepEqual(downloads,[['n','network'],['n','network']])
  } finally {app.unmount()}
})

test('model Markdown keeps the selected order and escapes untrusted content', () => {
  const output = markdown.renderMarkdown('**选择**\n\n1. 简化\n2. 真实\n\n<script>alert(1)</script>\n![img](https://example.invalid/pixel)\n[x](javascript:foo)')
  assert.match(output, /<strong>选择<\/strong>/)
  assert.match(output, /<li>简化<\/li>\s*<li>真实<\/li>/)
  assert.doesNotMatch(output, /<script|<img|<a /)
  assert.match(markdown.renderMarkdown('|a|b|\n|---|---|\n|1|2|'), /<table>/)
})

test('chat never appends a server option list to the model response', () => {
  const root = node('root')
  const app = renderer.createApp(ChatPanel, {messages: [
    {id:'x', role:'assistant', text:'**仅正文**', interaction:{choices:['forbidden']}},
    {id:'y', role:'user', text:'**原文**'}
  ], draft:'',userId:'u'})
  app.mount(root)
  const all = n => [n,...n.children.flatMap(all)]
  assert.equal(all(root).filter(n => n.tag === 'ol').length,0)
  assert.ok(all(root).some(n => n.props.innerHTML?.includes('<strong>仅正文</strong>')))
  assert.ok(all(root).some(n => n.text === '**原文**'))
  app.unmount()
})

test('remote evaluation shows progress, server names, time and vehicle rates', async () => {
  const labels={custom_rl:'自研模型',fixed_time:'固定配时'}
  const evaluation={counts:{custom_rl:0,fixed_time:1},labels,per_algorithm:1,completed:1,total:2,messages:['已保存回放']}
  const experiment={id:'eval',strategies:Object.keys(labels),labels,begin:0,end:3600,primary:'completion',baseline:'fixed_time',
    ranking:'本次按完成率比较，自研模型最优。',best_by_metric:{completion:['custom_rl']},
    summary:[{strategy:'custom_rl',rank:1,completed_vehicles:4511,completion:1.253,completion_delta:0.5},
             {strategy:'fixed_time',rank:2,completed_vehicles:2711,completion:0.753,completion_delta:0}],seeds:[42],replay_seed:42,
    timing:{total_seconds:18.91,submit_seconds:1,wait_seconds:15,download_seconds:2.91,algorithm_seconds:{custom_rl:12}}}
  const messages=[{id:'one',role:'assistant',evaluation},{id:'two',role:'assistant',interaction:{experiment}}]
  const root=node('root'),app=renderer.createApp(ChatPanel,{messages,draft:'',userId:'u',sessionId:'s'})
  app.mount(root)
  try {
    await tick()
    const screen=text(root)
    assert.match(screen,/已保存回放/)
    assert.match(screen,/1\s*\/\s*2/)
    assert.match(screen,/本次按完成率比较，自研模型最优/)
    assert.match(screen,/种子 42/)
    assert.match(screen,/自研模型/)
    assert.match(screen,/18\.91/)
    assert.match(screen,/辆\/秒/)
    assert.doesNotMatch(screen,/百分点|1\.25%/)
  } finally {app.unmount()}
})
