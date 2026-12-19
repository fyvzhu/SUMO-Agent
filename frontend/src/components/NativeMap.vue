<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { nativePreview, visualizationBody } from '../api.js'

const props=defineProps({user:String,session:String,data:Object,descriptor:Object,routeIndex:{type:Number,default:0}})
const frames=ref([]), problem=ref(''), targets=ref([]), background=ref(false), focused=ref(true)
const detail=ref(false)
const labels=computed(()=>{
  const group=props.data.route_view?.groups[props.routeIndex]
  if(!group)return props.data.before?['修改前','修改后']:['路网']
  if(group.reason)return ['保留原路线']
  if(group.before.length && group.after.length)return ['绕行前','绕行后']
  return [group.after.length?'新增车辆路线':'减少车辆的原路线']
})
const changes=computed(()=>props.data.changes)
let index=0, token='', timer, drag, pending={}, busy=false
const call=(path,body)=>nativePreview(props.user,props.session,path,body)
function close(key){
  if(key)call('frame',{token:key,close:true}).catch(()=>{})
}
function stop(){
  ++index
  clearTimeout(timer)
  close(token)
  token=''
  pending={}
  busy=false
}
async function start(focus=true,near=false){
  detail.value=near
  stop()
  const n=index
  frames.value=[]
  problem.value=''
  focused.value=focus
  const d=props.descriptor
  const params=visualizationBody(d)
  try{
    const result=await call('open/'+encodeURIComponent(d.network_id)+'?focus='+focus+'&detail='+near+'&background='+background.value+'&route_index='+props.routeIndex,params)
    if(n!==index){close(result.token);return}
    token=result.token
    targets.value=result.targets
    tick(n)
  }catch(e){if(n===index)problem.value=e.message}
}
async function tick(n){
  if(n!==index||busy||!token)return
  busy=true
  const action=pending
  pending={}
  try{
    const result=await call('frame',{token,...action})
    if(n!==index)return
    if(result.frames.length)frames.value=result.frames
    busy=false
    timer=setTimeout(()=>tick(n),Object.keys(pending).length?0:300)
  }catch(e){if(n===index){problem.value=e.message;stop()}}
}
function move(zoom=0,dx=0,dy=0){
  if(!frames.value.length)return
  const clamp=(v,max)=>Math.min(max,Math.max(-max,v))
  pending={zoom:clamp((pending.zoom||0)+zoom,6),dx:clamp(dx,.48),dy:clamp(dy,.48)}
  if(!busy){clearTimeout(timer);tick(index)}
}
function key(e){
  const keys={ArrowUp:[0,0,.08],ArrowDown:[0,0,-.08],ArrowLeft:[0,.08],ArrowRight:[0,-.08],'+':[1],'-':[-1]}
  if(keys[e.key]){e.preventDefault();move(...keys[e.key])}
}
function down(e){drag=[e.clientX,e.clientY];e.target.setPointerCapture(e.pointerId)}
function up(e){
  if(!drag)return
  const dx=e.clientX-drag[0],dy=e.clientY-drag[1]
  drag=null
  if(Math.abs(dx)+Math.abs(dy)>5)move(0,dx/e.target.width,dy/e.target.height)
}
function changeLabel(i){
  const id=targets.value[0]
  const e=(i===0 && props.data.before?props.data.before:props.data).edges.find(v=>v.id===id)
  return e ? id+' · '+e.num_lanes+' 车道 · '+Number(e.speed_kmh.toFixed(2))+' km/h':''
}
onMounted(()=>start())
onUnmounted(stop)
</script>
<template>
  <section class="native-view" tabindex="0" @keydown="key">
    <div class="viewer-toolbar">
      <button @click="move(2)" :disabled="!frames.length">放大</button>
      <button @click="move(-2)" :disabled="!frames.length">缩小</button>
      <button @click="start(false)">全图</button>
      <button @click="start(true)">定位目标</button>
      <button v-if="targets.length===1" @click="start(true,true)">路口细节</button>
      <label v-if="data.background?.length"><input v-model="background" type="checkbox" @change="start(focused,detail)">背景</label>
      <span v-if="targets.length">蓝色高亮 · {{ targets.slice(0,4).join('、') }}{{ targets.length>4?' 等':'' }}</span>
    </div>
    <p v-if="problem" class="error">{{ problem }} <button @click="start()">重试</button></p>
    <div v-else class="native-pair">
      <figure v-for="(label,i) in labels" :key="i">
        <figcaption>{{ label }}　{{ data.route_view ? '' : changeLabel(i) }}</figcaption>
        <img v-if="frames[i]" draggable="false" :alt="label+' NetEdit 路网'" :src="'data:image/png;base64,'+frames[i]"
          @wheel.prevent="move($event.deltaY>0?-1:1)" @pointerdown="down" @pointerup="up" @pointercancel="drag=null"/>
        <p v-else>正在加载 NetEdit 原生视图…</p>
      </figure>
    </div>
    <footer v-if="changes">
      <span v-if="data.related_edges?.length">关联变化 {{ data.related_edges.slice(0,5).join('、') }}（共 {{data.related_edges.length}} 条）</span>
      <span>道路新增 {{changes.added_edges.length}} 条，删除 {{changes.deleted_edges.length}} 条</span>
      <span>车道连接新增 {{changes.added_connections.length}} 条，删除 {{changes.deleted_connections.length}} 条，转向或优先状态变化 {{changes.changed_rules?.length||0}} 条</span>
    </footer>
  </section>
</template>
<style scoped>
.native-view{display:flex;flex-direction:column;min-height:0;min-width:0;flex:1}
.native-pair{display:flex;gap:12px;background:#ecf2f6;padding:12px;min-height:0;flex:1}
figure{flex:1;min-width:0;display:flex;align-items:center;justify-content:center;flex-direction:column;gap:10px;background:white;margin:0;border-radius:10px;overflow:hidden}
figcaption{font-weight:600;color:#125e5b;padding:10px 8px 0}
img{max-width:100%;width:100%;min-height:0;flex:1;object-fit:contain;cursor:grab;touch-action:none}
img:active{cursor:grabbing}
footer{display:flex;gap:20px;flex-wrap:wrap;padding:12px;font-size:14px}
@media(max-width:760px){.native-pair{flex-direction:column}figure{min-height:0}}
</style>
