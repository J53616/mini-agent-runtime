const $=s=>document.querySelector(s), base='/api/sessions', box=$('textarea')
let sid=sessionStorage.sid, generation=0, timer, poll=350, cursor=0, activeRun, trace=[]
const say=t=>$('#notice').textContent=t
async function api(path='',data){
  const res=await fetch(base+path,data?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)}:{})
  const body=await res.json()
  if(!res.ok)throw Error(body.error||'请求失败 '+res.status)
  return body
}
function put(parent,tag,text,cls=''){
  const el=document.createElement(tag)
  el.textContent=text
  el.className=cls
  $(parent).append(el)
  return el
}
async function list(){
  const data=await api()
  $('#mode').textContent=data.mode
  $('#model').textContent=data.model||data.mode
  poll=data.poll_ms||350
  $('progress').max=data.budget||6656
  $('#sessions').replaceChildren()
  for(const s of data.items)put('#sessions','button',s.title,s.id===sid?'active':'').onclick=()=>select(s.id)
  return data.items
}
async function create(){select((await api('',{})).id)}
function select(id){
  if(sid)sessionStorage['draft'+sid]=box.value
  sessionStorage.sid=sid=id
  box.value=sessionStorage['draft'+id]||''
  clearTimeout(timer)
  say('')
  cursor=0; activeRun=null; trace=[]
  $('#feed').replaceChildren()
  renderTrace(null)
  for(const key of ['memory','todos'])$('#'+key).textContent=''
  $('progress').value=0
  $('#send').disabled=true
  refresh(++generation).catch(e=>say(e.message))
}
const labels={completed:'已完成',running:'运行中',failed:'失败',interrupted:'已中断',reconciling:'待核对'}
function renderTrace(latest){
  const sum=key=>trace.reduce((v,e)=>v+(e.usage?.[key]||0),0)
  const total=sum('total_tokens')
  const duration=trace.find(e=>e.kind==='duration')
  $('#status').textContent=labels[latest?.status]||'就绪'
  $('#duration').textContent=duration?(duration.ms/1000).toFixed(2)+'s':'—'
  $('#calls').textContent=trace.filter(e=>e.kind==='tool').length
  $('#tokens').textContent=total||'—'
  $('#usage').textContent=total?'输入 '+sum('prompt_tokens')+' · 输出 '+sum('completion_tokens'):'尚无模型用量数据'
  const budget=trace.filter(e=>e.kind==='context').at(-1)
  $('progress').value=budget?.tokens||0
  $('#budget').textContent=budget?.tokens?budget.tokens+' / '+budget.budget:'等待输入'
  const list=$('#events')
  if(!trace.length)list.textContent='等待任务'
  for(const e of trace){
    if(['duration','context'].includes(e.kind)||list.querySelector('[data-id="'+e.seq+'"]'))continue
    if(!list.childElementCount)list.replaceChildren()
    const item=put('#events','details','')
    item.dataset.id=e.seq
    item.dataset.error=String(Boolean(e.status&&e.status!=='ok'))
    const title={model:'模型决策',compressed:'压缩历史',summary:'生成摘要',summary_fallback:'使用本地摘要',reconcile:'核对写入'}[e.kind]||e.name||e.kind
    const summary=document.createElement('summary')
    summary.textContent=e.step+' · '+title+(e.ms!=null?'  '+e.ms+' ms':'')
    item.append(summary)
    const detail=document.createElement('div')
    detail.textContent=[
      e.decision,
      e.status&&'状态 '+e.status,
      e.effect&&'执行 '+(e.effect==='read'?'只读':'写入检查'),
      e.preview,
      e.usage?.total_tokens&&e.usage.total_tokens+' tokens',
      e.retries!=null&&'重试 '+e.retries+' 次',
      e.before&&e.before+' → '+e.after+' 估算 tokens',
      e.category
    ].filter(Boolean).join('\n')||'已记录'
    item.append(detail)
  }
}
async function refresh(g){
  if(g!==generation)return
  const path='/'+sid
  const state=await api(path+'/state')
  if(g!==generation)return
  const latest=state.latest,busy=latest?.status==='running'
  if(activeRun!==latest?.id){
    activeRun=latest?.id
    trace=[]
    $('#events').replaceChildren()
  }
  const events=latest?await api(path+'/runs/'+latest.id+'/events?after='+(trace.at(-1)?.seq||0)):[]
  if(g!==generation)return
  trace.push(...events)
  const rows=[]
  let batch
  do{
    batch=await api(path+'/messages?after='+(rows.at(-1)?.seq||cursor))
    if(g!==generation)return
    rows.push(...batch)
  }while(batch.length===100)
  const feed=$('#feed')
  const pinned=feed.scrollHeight-feed.scrollTop-feed.clientHeight<80
  const initial=cursor===0
  if(initial)feed.replaceChildren()
  if(rows.length)cursor=rows.at(-1).seq

  if(!cursor){
    put('#feed','h1','从一个任务开始')
    put('#feed','p','试着提问，在运行详情中查看每一步工具调用。')
    for(const text of ['我叫小林，查一下广州今天的天气','广州明天天气如何？有雨就记一条带伞的待办','计算 (28 + 14) * 3','搜索 SQLite']){
      put('#feed','button',text).onclick=()=>{box.value=text; $('form').requestSubmit()}
    }
  }
  for(const m of rows){
    if(m.role==='tool'||!m.content)continue
    if(m.role==='assistant')put('#feed','small','MiniAgent')
    put('#feed','div',m.content,m.role)
  }
  if(initial||pinned)feed.scrollTop=feed.scrollHeight
  renderTrace(latest)
  $('#memory').textContent=Object.entries(state.memory).map(([k,v])=>k+' · '+(k==='近期请求'?v.map(a=>a[0]).join(' / '):v[0])).join('\n')||'尚未触发压缩'
  $('#todos').textContent=state.todos.map(t=>'○ '+t.title+' '+(t.due_date||'')).join('\n')||'暂无待办'
  $('#send').disabled=busy||latest?.status==='reconciling'
  say(busy?'执行中…':latest?.status==='reconciling'?'写入待核对':'')
  if(busy)timer=setTimeout(()=>refresh(g).catch(e=>{if(g===generation)say(e.message)}),poll)
  else await list()
}
$('form').onsubmit=async e=>{
  e.preventDefault()
  const text=box.value.trim(),id=sid,g=generation
  if(!text||$('#send').disabled)return
  $('#send').disabled=true
  const key='pending'+id, old=JSON.parse(sessionStorage[key]||'null')
  const data=old?.text===text?old:{text,request_id:crypto.randomUUID()}
  sessionStorage[key]=JSON.stringify(data)
  try{
    await api('/'+id+'/runs',data)
    delete sessionStorage[key]
    delete sessionStorage['draft'+id]
    if(g!==generation)return
    if(box.value.trim()===text)box.value=''
    await refresh(g)
  }catch(err){if(g===generation){say(err.message);$('#send').disabled=false}}
}
box.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('form').requestSubmit()}}
$('#new').onclick=()=>create().catch(e=>say(e.message))
async function boot(){
  const items=await list()
  const nav=performance.getEntriesByType('navigation')[0]
  if(['reload','back_forward'].includes(nav?.type)&&items.some(i=>i.id===sid))select(sid)
  else {sid=null;await create()}
}
boot().catch(e=>say(e.message))
