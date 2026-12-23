// Resource categories are independent of the chat layout. Add loaders when a skill is connected.
export const RESOURCE_TYPES = [
  { type: 'network', label: '路网', empty: '暂无路网资源', symbol: '▦', sendable: true },
  { type: 'demand', label: '车流', empty: '暂无车流资源', symbol: '⇄', sendable: true },
  { type: 'signal_control', label: '信号控制', empty: '暂无信号控制资源', symbol: '◉', sendable: false },
]
export const resourceLabel = (type) => RESOURCE_TYPES.find((item) => item.type === type)?.label ?? ({ job: '任务' }[type] || '资源')
export const resourceTitle = (item) => item.filename || item.title || item.name || item.parameters?.network_name || `${resourceLabel(item.type)} ${item.id}`

const areaLabels = {
  place_area: '地点名称', coordinate_radius: '中心坐标＋半径', bbox: '边界框',
  polygon: '多边形区域', od_extent: 'OD 数据范围', taz_extent: '交通分区范围',
}
const trafficLabels = {
  random: '随机车流', od_pair: '指定起终点（Edge ID）', geo_od: '经纬度 OD 数据',
  taz_od: '交通分区 OD 矩阵', turn_ratio: '交叉口转向比例', detector: '道路检测器流量',
  gps: 'GPS 车辆轨迹', edit: '车流修改',
}
const inputLabels = {
  edge_od: 'Edge OD 数据', od_data: '经纬度 OD 数据', zones: '交通分区', od_matrix: '分区 OD 矩阵',
  inflows: '入口流量', turns: '转向比例', detectors: '检测器位置映射', counts: '检测器计数',
  route_pool: '候选路线', gps: 'GPS 轨迹', source_demand: '源车流', stops: '公交站点',
}
export function inputLabel(input, parent) {
  if (input.type === 'network') return '源路网'
  if (input.type === 'demand') return parent?.parameters?.inputs?.route_pool === input.id ? '候选路线' : '源车流'
  return input.type === 'region_input' ? '路网范围' : inputLabels[input.role] || '输入数据'
}

export const isUpload = item => item.type === 'demand_input' || item.type === 'region_input' ||
  (item.type === 'network' && item.parameters?.network_type === 'uploaded')
export const isEdit = item => item.parameters?.network_type === 'edited' ||
  (item.metadata?.method ?? item.parameters?.method) === 'edit'
export const resourceAction = item => isUpload(item) ? '上传' : isEdit(item) ? '修改' : '生成'
export const networkPreview = item => ({
  network_id: item.id, operation: 'network', stage: 'actual', title: '查看路网',
})

export function generationMethod({ type, parameters = {}, metadata = {} }) {
  if (type === 'demand') return trafficLabels[metadata.method ?? parameters.method] || '—'
  if (parameters.network_type === 'simplified') return '简化路网'
  if (parameters.network_type === 'edited') return '路网修改'
  const mode = parameters.area_mode
  if (areaLabels[mode]) return `真实路网_${areaLabels[mode]}（${mode}）`
  return parameters.network_type === 'real' ? '真实路网' : '—'
}

const beijing = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
  hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})
function timestamp(value) {
  if (typeof value === 'number') return value * 1000
  if (!value) return NaN
  // The database stores UTC, including timestamps serialized without a zone.
  return Date.parse(/[Zz]|[+-]\d\d:\d\d$/.test(value) ? value : value + 'Z')
}
export function formatTime(value, compact = false) {
  const ms = timestamp(value)
  if (!Number.isFinite(ms)) return '—'
  const parts = Object.fromEntries(beijing.formatToParts(ms).map(({type, value}) => [type, value]))
  const short = `${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`
  return compact ? short : `${parts.year}-${short}:${parts.second}`
}

const createdAt = item => timestamp(item.created_at) || 0
const dateOf = item => timestamp(item.resource_at) || createdAt(item)
const newestFirst = (a, b) => dateOf(b) - dateOf(a) || createdAt(b) - createdAt(a) || b.id.localeCompare(a.id)

// Use direct references only. A generated source still has its own card and input history.
const resourceKey = (session, type, id) => JSON.stringify([session, type, id])
function inputsOf(item, index) {
  const params = item.parameters ?? {}
  const find = (type, id) => id && index.get(resourceKey(item.session_id, type, id))
  const upload = (role, id) => {
    const file = find('demand_input', id)
    return file?.role === role ? file : undefined
  }
  const files = []
  if (item.type === 'network') {
    files.push(find('network', params.parent_network_id), find('region_input', params.upload_id))
  } else if (item.type === 'demand' || item.type === 'signal_control') {
    files.push(find('network', params.network_id ?? params.parent_network_id))
    const demandId = params.demand_id ?? item.metadata?.source_demand_id
    files.push(find('demand', demandId) || upload('source_demand', demandId))
    if (item.type === 'signal_control') files.push(upload('stops', params.stops_id))
    for (const [role, id] of Object.entries(params.inputs ?? {})) {
      files.push(role === 'route_pool' ? find('demand', id) || upload(role, id) : upload(role, id))
    }
  }
  return [...new Set(files.filter(Boolean))]
}

export function groupResources(items, category) {
  const index = new Map(items.map(item => [resourceKey(item.session_id, item.type, item.id), item]))
  const cards = [], uploads = [], linked = new Set()
  // A network upload may belong exclusively to a result on the traffic tab.
  for (const item of items) {
    if (isUpload(item)) {
      const tab = item.type === 'demand_input' ? 'demand' : 'network'
      if (tab === category) uploads.push(item)
      continue
    }
    const inputFiles = inputsOf(item, index)
    for (const file of inputFiles) linked.add(file)
    if (item.type !== category) continue
    const card = { ...item, inputFiles }
    if (item.type === 'demand') card.source_filename = inputFiles.find(file => file.type === 'network')?.filename
    cards.push(card)
  }
  const unlinked = uploads.filter(item => !linked.has(item))
  return { cards: cards.sort(newestFirst), unlinked: unlinked.sort(newestFirst) }
}

export function trafficRoutePreview(id, params = {}) {
  if (!id || params.network_type !== 'traffic' || params.method !== 'edit' ||
      !params.route_plan_sha256 || !params.parent_network_id ||
      !['reroute', 'adjust_od'].includes(params.operation)) return null
  return {
    network_id: params.parent_network_id, demand_id: id, operation: 'traffic_routes',
    expected_source_sha256: params.source_sha256, stage: 'actual',
    title: params.operation === 'reroute' ? '查看实际绕行对比' : '查看实际 OD 路线'
  }
}
