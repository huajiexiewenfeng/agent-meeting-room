// Exercise the real player with a deterministic browser and local audio transport.
import assert from 'node:assert/strict'
import test from 'node:test'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
const script=readFileSync(new URL('../web/voice.js',import.meta.url),'utf8')
const tick=()=>new Promise(resolve=>setImmediate(resolve))
function fixture({count=3,hold=-1,fail=-1}={}){
  const requests=[],played=[],urls=new Set(),progress=[]
  let resume,element,ready=0
  const url={createObjectURL(x){urls.add(x);return x},revokeObjectURL(x){urls.delete(x)}}
  class Audio{
    constructor(src){this.src=src;element=this}
    async play(){played.push(this.src)}
    pause(){this.paused=true}
    removeAttribute(){}
    load(){}
  }
  async function fetch(path,opts){
    if(path==='/chat/health')return {json:async()=>({speech:{tts:true}})}
    assert.equal(path,'/chat/speech')
    const p=JSON.parse(opts.body)
    requests.push({...p,signal:opts.signal})
    if(p.part===hold)await new Promise(resolve=>{resume=resolve})
    if(p.part===fail)throw Error('fixture network failure')
    return {ok:true,headers:{get:()=>String(count)},blob:async()=>'clip'+p.id+'-'+p.part}
  }
  const dummy={addEventListener(){},querySelectorAll(){return []}}
  const ctrl=runInNewContext(script+'\nvoiceUI',{window:dummy,document:dummy,base:'/chat/',Audio,fetch,URL:url,AbortController})
  const play=(req,accept=true)=>ctrl.playFloor(req,()=>{ready++;return accept},(index,total)=>progress.push([index,total]))
  return {requests,played,progress,urls,ctrl,play,end:()=>element.onended(),ready:()=>ready,resume:()=>resume()}
}
const dm={question:13,id:14,scope:'dm',bot:17}
const floor={scope:'room',id:21,room:'room',call:'call',floor:'floor',access:'access'}
for(const req of [dm,floor]){
  test(req.scope+' plays every part in order, prefetches one, finishes only after the last',async()=>{
    const f=fixture()
    let done=false
    const p=f.play(req).then(()=>done=true)
    await tick()
    for(let i=0;i<3;i++){
      assert.equal(done,false)
      assert.equal(f.played[i],'clip'+req.id+'-'+i)
      assert.equal(f.requests.length,Math.min(3,i+2))
      for(const [k,v] of Object.entries(req))assert.equal(f.requests[i][k],v)
      assert.equal(f.urls.size,1)
      f.end()
      await tick()
    }
    await p
    assert.equal(f.ready(),1)
    assert.deepEqual(f.progress,[[1,3],[2,3],[3,3]])
    assert.equal(f.urls.size,0)
    assert.equal(f.ctrl.busy(),false)
  })
  test(req.scope+' interruption discards playing and prefetched clips, never resumes after a late response',async()=>{
    const f=fixture({hold:1})
    const p=f.play(req)
    await tick()
    assert.equal(f.requests.length,2)
    f.ctrl.stopPlayer()
    assert.equal(f.requests[1].signal.aborted,true)
    f.resume()
    await p
    assert.equal(f.played.length,1)
    assert.equal(f.urls.size,0)
    assert.equal(f.ctrl.busy(),false)
  })
}
test('switching turns during an outstanding fetch cannot stop or replace the new answer',async()=>{
  const f=fixture({count:2,hold:1})
  const p=f.play(dm)
  await tick()
  f.end()
  await tick()
  const next=f.play(floor)
  f.resume()
  await p
  await tick()
  assert.deepEqual(f.played,['clip14-0','clip21-0'])
  f.resume()
  f.end()
  await tick()
  f.end()
  await next
  assert.deepEqual(f.played,['clip14-0','clip21-0','clip21-1'])
  assert.equal(f.urls.size,0)
})
test('a declined first clip never starts prefetching and a later failure is not reported as a full read',async()=>{
  const f=fixture()
  await f.play(dm,false)
  assert.equal(f.requests.length,1)
  assert.deepEqual(f.played,[])
  const g=fixture({fail:1})
  const rejected=assert.rejects(g.play(dm),/network/)
  await tick()
  g.end()
  await rejected
  assert.equal(g.urls.size,0)
  assert.equal(g.ctrl.busy(),false)
})

test('manual local-device reading continues past 600 characters without a remote voice or automatic restart',async()=>{
  const body='请确认测试结果包含详细说明。'.repeat(60)+'最后一项。'
  const events={},played=[],requests=[]
  const voice={localService:true,lang:'zh-CN'}
  const speechSynthesis={
    getVoices:()=>[{localService:false,lang:'zh-CN'},voice],
    speak(u){assert.equal(u.voice,voice);played.push(u)},
    cancel(){}
  }
  const document={addEventListener(k,f){events[k]=f},querySelectorAll(){return []}}
  const window={speechSynthesis,addEventListener(){}}
  const btn={dataset:{speak:'dm/9/11'},closest:()=>({querySelector:()=>({
    cloneNode:()=>({querySelectorAll:()=>[],textContent:body})
  })})}
  const start=()=>events.click({target:{closest:()=>btn}})
  const ctrl=runInNewContext(script+'\nvoiceUI',{
    document,window,speechSynthesis,AbortController,toast:assert.fail,
    fetch:async path=>{requests.push(path);return {json:async()=>({speech:{tts:false}})}},
    SpeechSynthesisUtterance:class{constructor(text){this.text=text}}
  })
  await ctrl.ready
  start();await tick()
  for(let i=0;i<played.length;i++){
    assert.ok(i<100)
    assert.ok(played[i].text.length<=120)
    played[i].onend()
    await tick()
  }
  assert.equal(played.map(p=>p.text).join(''),body)
  assert.deepEqual(requests,['/chat/health'])
  start();await tick()
  const n=played.length
  ctrl.stopPlayer()
  played[n-1].onend()
  await tick()
  assert.equal(played.length,n)
})

// This replicates continuous private calls in which Chrome lets the first
// play() through but rejects a new media source in the middle of the answer.
function connectedPlayer(failure){
  const requests=[],heard=[],errors=[],pending=[],buffers=new Map()
  const document={addEventListener(){},querySelectorAll(){return []}}
  const window={addEventListener(){}}
  class Audio {
    async play(){
      if(heard.length)throw Object.assign(Error('no new user activation'),{name:'NotAllowedError'})
      heard.push(this.src)
      pending.push(()=>this.onended?.())
    }
    pause(){} removeAttribute(){} load(){}
  }
  const context={
    state:'running',destination:{},
    async decodeAudioData(bytes){
      const id=new Uint8Array(bytes)[0]
      if(id===255)throw Object.assign(Error('truncated audio'),{name:'EncodingError'})
      return {id}
    },
    createBufferSource(){
      return {connect(dest){assert.equal(dest,context.destination)},disconnect(){},stop(){this.stopped=true},
        start(){const id=this.buffer.id;heard.push(id);buffers.set(id,this);pending.push(()=>this.onended?.())}}
    }
  }
  const fetch=async(path,opts)=>{
    if(path==='/chat/health')return {json:async()=>({speech:{tts:true}})}
    const req=JSON.parse(opts.body)
    requests.push(req)
    const n=requests.filter(p=>p.part===req.part).length
    const bad=failure?.(req.part,n)
    if(bad){
      errors.push(bad)
      if(bad==='network')throw new TypeError('fetch failed')
      if(['empty','truncated'].includes(bad))return {ok:true,headers:{get:()=>'3'},
        blob:async()=>new Blob(bad==='empty'?[]:[Uint8Array.of(255)])}
      return {ok:false,status:bad,json:async()=>({error:'clip unavailable'})}
    }
    return {ok:true,headers:{get:()=>'3'},blob:async()=>new Blob([Uint8Array.of(req.part)])}
  }
  const ctrl=runInNewContext(script+'\nvoiceUI',{window,document,base:'/chat/',Audio,fetch,AbortController,Blob,
    URL:{createObjectURL(){return 0},revokeObjectURL(){}},setTimeout:fn=>setImmediate(fn),clearTimeout:clearImmediate})
  const play=async(progress)=>ctrl.playFloor(dm,()=>true,progress,context)
  const advance=async()=>{await tick();await tick();pending.shift()?.();await tick();await tick()}
  return {play,advance,requests,heard,errors,buffers,ctrl}
}
test('a private answer uses one already-unlocked output context to finish all three clips',async()=>{
  const f=connectedPlayer(),progress=[]
  const p=f.play((part,total)=>progress.push([part,total])).catch(err=>err)
  for(let j=0;j<3;j++)await f.advance()
  assert.deepEqual(f.heard,[0,1,2])
  assert.deepEqual(progress,[[1,3],[2,3],[3,3]])
  assert.equal(await p,undefined)
  assert.ok(!f.ctrl.busy())
})
test('temporary failure of the second audio request retries only that clip and never repeats the first',async()=>{
  for(const fault of [429,503,'network','empty','truncated']){
    const f=connectedPlayer((part,n)=>part===1&&n===1?fault:null)
    const p=f.play().catch(err=>err)
    for(let j=0;j<4;j++)await f.advance()
    assert.deepEqual(f.requests.map(r=>r.part),[0,1,1,2])
    assert.ok(f.requests.every(r=>r.id===14&&r.bot===17&&r.question===13))
    assert.deepEqual(f.heard,[0,1,2])
    assert.equal(await p,undefined)
  }
})
test('stopping during a decoded private clip also drops the prefetched clip',async()=>{
  const f=connectedPlayer()
  const p=f.play()
  await tick();await tick()
  f.ctrl.stopPlayer()
  await f.advance();await p
  assert.deepEqual(f.heard,[0])
  assert.equal(f.buffers.get(0)?.stopped,true)
})
test('revoked access on part two is final and is never retried',async()=>{
  const f=connectedPlayer(part=>part===1?403:0)
  const rejected=assert.rejects(f.play(),/clip unavailable/)
  await f.advance();await rejected
  assert.deepEqual(f.requests.map(r=>r.part),[0,1])
  assert.deepEqual(f.heard,[0])
})
test('a permanent outage reports the first unplayed part and cannot loop',async()=>{
  const f=connectedPlayer(part=>part===1?503:0)
  const rejected=assert.rejects(f.play(),e=>e.failedPart===2&&e.totalParts===3)
  for(let i=0;i<4;i++)await f.advance()
  await rejected
  assert.deepEqual(f.requests.map(r=>r.part),[0,1,1,1])
  assert.deepEqual(f.heard,[0])
})
test('meeting audio stays on the output unlocked at join, even for a muted listener',async()=>{
  const room=readFileSync(new URL('../web/call.js',import.meta.url),'utf8')
  const events=[],voiceUI={stopPlayer(){},async playFloor(req,ok,progress,ctx){
    assert.equal(req.scope,'room')
    if(ok())events.push(ctx===output?'same':'wrong')
  }}
  let output
  class AudioContext{
    constructor(){output=this;this.state='running'}
    async resume(){events.push('resume')}
    async close(){events.push('close')}
  }
  const actions=runInNewContext(room.replace('return {header,phone,leave,active:',`return {join,activeCall:()=>active,broadcast,stub(){
    renew=sync=poll=closeMic=updateHeader=()=>{}
  },header,phone,leave,active:`),{
    window:{addEventListener(){}},document:{addEventListener(){}},voiceUI,room:'a',data:{room:{},self:4},AudioContext,
    AbortController,clearTimeout,base:'/chat/',fetch:async()=>{},dismiss(){},$:()=>null,
    async api(op){if(op==='call_join'){events.push('join');return {members:[]}}}
  })
  actions.stub()
  await actions.join()
  const s=actions.activeCall()
  try{
    assert.ok(s.muted&&!s.mic)
    await actions.broadcast(s,s.floor={key:'test',id:9})
  }finally{actions.leave()}
  assert.deepEqual(events,['resume','join','same','close'])
})
