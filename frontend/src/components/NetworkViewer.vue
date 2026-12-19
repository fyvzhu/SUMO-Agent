<script setup>
import { computed,nextTick,onMounted,onUnmounted,ref,watch } from 'vue'
import NativeMap from './NativeMap.vue'
import RouteInspector from './RouteInspector.vue'
const native=ref(true)
const props=defineProps({user:String,session:String,data:Object,descriptor:Object,loading:Boolean,error:String})
defineEmits(['close'])
const canvas=ref(null),host=ref(null),chosen=ref(''),mode=ref('overlay'),background=ref(true),lanes=ref(false),connections=ref(false)
const view={x:0,y:0,scale:1};let observer,drag,frame=0,moved=false
const routes=computed(()=>props.data?.route_view)
const routeIndex=ref(0)
const group=computed(()=>routes.value?.groups[routeIndex.value])
const edgeMap=computed(()=>new Map((props.data?.edges??[]).map(e=>[e.id,e])))
const selected=computed(()=>new Set([
  ...(group.value ? [...group.value.before,...group.value.after] : props.data?.selected_edges??[]),
  ...(chosen.value?[chosen.value]:[])
]))
const before=computed(()=>props.data?.before)
const currentEdges=computed(()=>mode.value==='before' && before.value ? before.value.edges : props.data?.edges??[])
const inspected=computed(()=>currentEdges.value.find(e=>e.id===chosen.value) || props.data?.edges?.find(e=>e.id===chosen.value) || before.value?.edges.find(e=>e.id===chosen.value))
const change=computed(()=>props.data?.changes?.changed_edges?.[chosen.value])
const plan=computed(()=>props.descriptor?.plan)
const planned=computed(()=>props.descriptor?.stage==='planned')
const permission=e=>e?.lanes?.map(l=>`${l.id}：允许 ${l.allow?.join('、')||'默认'}；禁止 ${l.disallow?.join('、')||'无'}`).join('\n')
async function locate(id){
  chosen.value=id
  native.value=false
  await nextTick()
  fit(true,id)
}
function fit(focus=false,only='') {
  const all=mode.value==='overlay' && before.value?[...currentEdges.value,...before.value.edges]:currentEdges.value
  const edges=focus?all.filter(e=>only?e.id===only:selected.value.has(e.id)):all
  const points=edges?.flatMap(e=>e.shape)??[]
  if(!points.length)return
  // Avoid argument spreading for city-sized networks.
  const bounds=points.reduce((b,p)=>[Math.min(b[0],p[0]),Math.min(b[1],p[1]),Math.max(b[2],p[0]),Math.max(b[3],p[1])],[Infinity,Infinity,-Infinity,-Infinity])
  view.x=(bounds[0]+bounds[2])/2;view.y=(bounds[1]+bounds[3])/2
  view.scale=Math.min((host.value.clientWidth-60)/Math.max(bounds[2]-bounds[0],20),(host.value.clientHeight-60)/Math.max(bounds[3]-bounds[1],20))
  schedule()
}
function screen(point) {return [(point[0]-view.x)*view.scale+host.value.clientWidth/2,host.value.clientHeight/2-(point[1]-view.y)*view.scale]}
function world(x,y) {return [view.x+(x-host.value.clientWidth/2)/view.scale,view.y-(y-host.value.clientHeight/2)/view.scale]}
function schedule(){cancelAnimationFrame(frame);frame=requestAnimationFrame(draw)}
function color(value){const parts=String(value).split(',').map(Number);return parts.length>=3 && parts.every(Number.isFinite)?`rgba(${parts.slice(0,3).map(v=>Math.round(v<=1?v*255:v)).join(',')},${parts[3]??1})`:'#d7e2cf'}
function draw(){
  if(!canvas.value || !host.value)return
  const ratio=devicePixelRatio||1,w=host.value.clientWidth,h=host.value.clientHeight
  canvas.value.width=w*ratio;canvas.value.height=h*ratio
  const ctx=canvas.value.getContext('2d');ctx.scale(ratio,ratio);ctx.fillStyle='#fcfdfc';ctx.fillRect(0,0,w,h)
  const path=(points,stroke,width=1,dash=[],fill=null)=>{
    if(!points?.length)return
    const bounds=points.reduce((b,p)=>[Math.min(b[0],p[0]),Math.min(b[1],p[1]),Math.max(b[2],p[0]),Math.max(b[3],p[1])],[Infinity,Infinity,-Infinity,-Infinity])
    const a=screen([bounds[0],bounds[3]]),b=screen([bounds[2],bounds[1]])
    if(b[0]<0 || a[0]>w || b[1]<0 || a[1]>h)return
    ctx.beginPath();points.forEach((p,i)=>{const s=screen(p);i?ctx.lineTo(...s):ctx.moveTo(...s)})
    if(fill){ctx.closePath();ctx.fillStyle=fill;ctx.fill()}
    ctx.strokeStyle=stroke;ctx.lineWidth=width;ctx.setLineDash(dash);ctx.stroke();ctx.setLineDash([])
  }
  const arrow=(shape,tint)=>{
    if(shape?.length<2)return
    const a=screen(shape[Math.max(0,Math.floor(shape.length/2)-1)]),b=screen(shape[Math.max(1,Math.floor(shape.length/2))])
    const x=(a[0]+b[0])/2,y=(a[1]+b[1])/2,angle=Math.atan2(b[1]-a[1],b[0]-a[0])
    ctx.beginPath();ctx.moveTo(x+Math.cos(angle)*5,y+Math.sin(angle)*5);ctx.lineTo(x+Math.cos(angle+2.5)*5,y+Math.sin(angle+2.5)*5);ctx.lineTo(x+Math.cos(angle-2.5)*5,y+Math.sin(angle-2.5)*5);ctx.closePath();ctx.fillStyle=tint;ctx.fill()
  }
  if(background.value && mode.value!=='before')for(const p of props.data?.background??[]){
    if(p.kind==='poi'){const point=screen(p.shape[0]);ctx.beginPath();ctx.arc(...point,3,0,Math.PI*2);ctx.fillStyle=color(p.color);ctx.fill()}
    else path(p.shape,color(p.color),.5,[],p.fill?color(p.color):null)
  }
  const changes=props.data?.changes,added=new Set(changes?.added_edges??[]),deleted=new Set(changes?.deleted_edges??[])
  if(mode.value==='overlay' && before.value)for(const e of before.value.edges)if(deleted.has(e.id))path(e.shape,'#d34545',3,[6,4])
  for(const e of currentEdges.value){
    const target=!group.value && selected.value.has(e.id)
    const tint=target?'#ab38b4':added.has(e.id)?'#15945b':changes?.changed_edges?.[e.id]?'#d88b16':'#83949b'
    path(e.shape,tint,target?3:Math.min(5,Math.max(1,e.num_lanes*.7)))
    if(target || view.scale>.7)arrow(e.shape,tint)
    if(lanes.value && selected.value.has(e.id))for(const lane of e.lanes??[])path(lane.shape,props.data?.selected_lanes?.includes(lane.id)?'#e52d78':'#287db5',1.3)
  }
  const net=mode.value==='before' && before.value ? before.value:props.data
  for(const j of net?.junctions??[])if(props.data?.selected_junctions?.includes(j.id)){
    const p=screen([j.x,j.y]);ctx.beginPath();ctx.arc(...p,5,0,Math.PI*2);ctx.fillStyle='#e02b80';ctx.fill()
  }
  if(connections.value)for(const c of net?.connections??[]){
    if(selected.value.size && !selected.value.has(c.from_edge) && !selected.value.has(c.to_edge))continue
    let shape=c.shape
    if(!shape?.length){const a=net.edges.find(e=>e.id===c.from_edge)?.lanes?.[Number(c.from_lane)],b=net.edges.find(e=>e.id===c.to_edge)?.lanes?.[Number(c.to_lane)];shape=a?.shape?.length&&b?.shape?.length?[a.shape.at(-1),b.shape[0]]:[]}
    path(shape,'#287db5',2);arrow(shape,'#287db5')
  }
  if(planned.value && plan.value?.new_edge){
    const e=plan.value.new_edge,j=props.data?.junctions??[]
    const a=j.find(n=>n.id===e.from_junction),b=j.find(n=>n.id===e.to_junction)
    const shape=Array.isArray(e.shape)?e.shape:typeof e.shape==='string'?e.shape.split(/\s+/).map(p=>p.split(',').map(Number)):a&&b?[[a.x,a.y],[b.x,b.y]]:[]
    path(shape,'#15945b',3,[5,4])
  }
  if(planned.value && plan.value?.bbox){const [x,y,r,t]=plan.value.bbox;path([[x,y],[r,y],[r,t],[x,t],[x,y]],'#15945b',2,[5,4])}
  if(group.value){
    const old=new Set(group.value.before),updated=new Set(group.value.after)
    const avoid=new Set(routes.value.matched_edges)
    for(const id of selected.value){
      const shape=edgeMap.value.get(id)?.shape
      if(!shape?.length)continue
      const tint=id===chosen.value?'#8626b0':avoid.has(id)?'#d57a00':!updated.has(id)?'#c13c4a':old.has(id)?'#1675b4':'#008454'
      path(shape,tint,4,!updated.has(id)&&!avoid.has(id)&&id!==chosen.value?[7,3]:[])
      arrow(shape,tint)
    }
    ctx.fillStyle='#263945';ctx.font='12px sans-serif'
    const label=chosen.value ? chosen.value+' · '+(inspected.value?.name || '未命名道路') : props.descriptor.title
    ctx.fillText(label,12,20)
    ctx.fillText('红虚线 原路线　绿 新路线　蓝 共用　橙 避让道路　紫 选中',12,h-12)
    return
  }
  ctx.fillStyle='#263945';ctx.font='12px sans-serif';ctx.fillText(planned.value?'修改目标与计划（尚未执行）':before.value?'实际路网版本对比':'SUMO 路网',12,20)
  ctx.font='11px sans-serif';ctx.fillText('紫色：选择目标　绿色：新增　橙色：变化　红虚线：已删除',12,h-12)
}
function zoom(factor){view.scale=Math.min(1000,Math.max(.00001,view.scale*factor));schedule()}
function wheel(event){event.preventDefault();const rect=canvas.value.getBoundingClientRect(),x=event.clientX-rect.left,y=event.clientY-rect.top,a=world(x,y);zoom(event.deltaY>0?.8:1.25);const b=world(x,y);view.x+=a[0]-b[0];view.y+=a[1]-b[1];schedule()}
function down(event){drag={x:event.clientX,y:event.clientY};moved=false;canvas.value.setPointerCapture(event.pointerId)}
function move(event){if(!drag)return;const dx=event.clientX-drag.x,dy=event.clientY-drag.y;if(Math.abs(dx)+Math.abs(dy)>1)moved=true;view.x-=dx/view.scale;view.y+=dy/view.scale;drag={x:event.clientX,y:event.clientY};schedule()}
function up(event){drag=null;if(moved)return;const rect=canvas.value.getBoundingClientRect(),px=event.clientX-rect.left,py=event.clientY-rect.top;let best=8,id=''
  const candidates=mode.value==='overlay' && before.value?[...currentEdges.value,...before.value.edges.filter(e=>props.data.changes.deleted_edges.includes(e.id))]:currentEdges.value
  for(const e of candidates)for(let i=1;i<e.shape.length;i++){const a=screen(e.shape[i-1]),b=screen(e.shape[i]),dx=b[0]-a[0],dy=b[1]-a[1],t=Math.max(0,Math.min(1,((px-a[0])*dx+(py-a[1])*dy)/(dx*dx+dy*dy||1)));const d=Math.hypot(px-a[0]-t*dx,py-a[1]-t*dy);if(d<best){best=d;id=e.id}}
  chosen.value=id;schedule()
}
function exportImage(){const link=document.createElement('a');link.download=`${props.data?.filename||'network'}.png`;link.href=canvas.value.toDataURL('image/png');link.click()}
watch(()=>props.data,async()=>{chosen.value='';mode.value=props.data?.before && !props.data.overlay_compatible?'after':'overlay';lanes.value=!!props.data?.selected_lanes?.length;await nextTick();fit()}, {immediate:true})
watch(native,async active=>{if(!active){await nextTick();fit(!!group.value,chosen.value)}})
watch(routeIndex,async()=>{chosen.value='';await nextTick();if(!native.value)fit(true)})
watch([mode,background,lanes,connections],()=>{if(mode.value==='before' || mode.value==='after')fit();else schedule()})
function key(event){if(event.key==='Escape')document.querySelector('.network-viewer-close')?.click()}
onMounted(()=>{observer=new ResizeObserver(()=>schedule());observer.observe(host.value);document.addEventListener('keydown',key)})
onUnmounted(()=>{observer?.disconnect();cancelAnimationFrame(frame);document.removeEventListener('keydown',key)})
</script>

<template>
  <div class="viewer-backdrop" @click.self="$emit('close')">
    <section class="network-viewer" role="dialog" aria-modal="true" aria-label="路网预览">
      <header class="viewer-header"><strong>{{ descriptor?.title || '路网预览' }}</strong><button class="network-viewer-close" type="button" aria-label="关闭路网预览" @click="$emit('close')">×</button></header>
      <div class="viewer-toolbar">
        <button :aria-pressed="native" @click="native=true">NetEdit 实时画面</button>
        <button :aria-pressed="!native" @click="native=false">属性与叠加对比</button>
        <span v-if="native">滚轮缩放，拖动平移{{ before || (group?.before.length && group?.after.length)?'，两侧同步显示':'' }}</span>
      </div>
      <div v-show="!native" class="viewer-toolbar"><button @click="zoom(1.3)">放大</button><button @click="zoom(.77)">缩小</button><button @click="fit()">全图</button><button @click="fit(true)">定位目标</button><button :disabled="!data" @click="exportImage">导出图片</button>
        <label><input v-model="background" type="checkbox" :disabled="!data?.background?.length" />背景</label><label><input v-model="lanes" type="checkbox" />目标车道</label><label><input v-model="connections" type="checkbox" />连接</label>
        <select v-if="before" v-model="mode" aria-label="对比显示模式"><option value="overlay" :disabled="!data?.overlay_compatible">叠加对比</option><option value="before">原版本</option><option value="after">新版本</option></select>
      </div>
      <p v-if="loading" class="viewer-notice">正在加载真实路网几何…</p><p v-if="error" class="error viewer-notice">{{ error }}</p>
      <div :class="native && !routes ? 'viewer-native-only' : 'viewer-body'">
        <template v-if="native && data">
          <p v-if="routes && !group?.before.length && !group?.after.length" class="viewer-notice">车流文件未记录完整路线，仅显示起终点。</p>
          <NativeMap v-else :key="routeIndex" v-bind="props" :route-index="routeIndex"/>
        </template>
        <div v-show="!native" ref="host" class="viewer-map"><canvas ref="canvas" aria-label="路网地图，可拖动缩放和点击道路" @wheel="wheel" @pointerdown="down" @pointermove="move" @pointerup="up" @pointercancel="drag=null"></canvas></div>
        <RouteInspector v-if="group" :view="routes" :index="routeIndex" :edges="edgeMap" :planned="planned" :chosen="chosen" @select="routeIndex=$event" @locate="locate"/>
        <aside v-else-if="!native" class="viewer-inspector"><p>{{ descriptor?.stage==='planned' ? '当前展示修改目标和计划，尚未执行修改。' : '展示实际路网文件。点击道路查看属性。' }}</p>
          <p v-if="data?.background_status?.reason">{{ data.background_status.reason }}</p>
          <p v-if="before && !data?.overlay_compatible">两个坐标框架无法可靠叠加，请分别查看原版和新版。</p>
          <p v-if="data?.changes">新增 {{ data.changes.added_edges.length }}；删除 {{ data.changes.deleted_edges.length }}；变化 {{ Object.keys(data.changes.changed_edges).length }} 条道路；新增连接 {{ data.changes.added_connections.length }}；删除连接 {{ data.changes.deleted_connections.length }}。</p>
          <details v-if="plan" open><summary>本次修改计划</summary><pre>{{ JSON.stringify(plan,null,2) }}</pre></details>
          <template v-if="inspected"><h3>{{ inspected.name || '未命名道路' }}</h3><code>{{ inspected.id }}</code><p>方向：{{ inspected.from }} → {{ inspected.to }}</p><p>限速：{{ inspected.speed_kmh?.toFixed(2) }} km/h</p><p>车道：{{ inspected.num_lanes }}；长度：{{ inspected.length_m?.toFixed(2) }} m</p><pre>{{ permission(inspected) }}</pre></template>
          <div v-if="change"><h3>实际属性对比</h3><p>限速：{{ change.before.speed_kmh?.toFixed(2) }} → {{ change.after.speed_kmh?.toFixed(2) }} km/h</p><p>车道：{{ change.before.num_lanes }} → {{ change.after.num_lanes }}</p><pre>原权限：{{ permission(change.before) }}
新权限：{{ permission(change.after) }}</pre></div>
        </aside>
      </div>
    </section>
  </div>
</template>
<style scoped>
.viewer-native-only{display:flex;flex:1;min-height:0}
</style>
