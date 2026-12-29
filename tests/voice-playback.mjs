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
