// Resource categories are independent of the chat layout. Add loaders when a skill is connected.
export const RESOURCE_TYPES = [
  { type: 'network', label: '路网', empty: '暂无路网资源', symbol: '▦', sendable: true },
  { type: 'demand', label: '车流', empty: '暂无车流资源', symbol: '⇄', sendable: false },
  { type: 'signal_control', label: '信号控制', empty: '暂无信号控制资源', symbol: '◉', sendable: false },
]
export const resourceLabel = (type) => RESOURCE_TYPES.find((item) => item.type === type)?.label ?? ({ job: '任务' }[type] || '资源')
export const resourceTitle = (item) => item.filename || item.title || item.name || item.parameters?.network_name || `${resourceLabel(item.type)} ${item.id}`
export const JOB_STATUSES = { PENDING: '等待中', RUNNING: '执行中', SUCCESS: '已完成', FAILED: '失败', CANCELED: '已取消' }
