// Simulated UI, production voice gate and controller. No accounts or microphone.
import assert from 'node:assert/strict'
import test from 'node:test'
import {packet,energy} from './voice-samples.mjs'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'
const script=['voice-gate','direct-voice'].map(name=>
  readFileSync(new URL('../web/'+name+'.js',import.meta.url),'utf8')).join('\n')
const settle=()=>new Promise(resolve=>setImmediate(resolve))
function deferred(){
  let resolve,reject
  const promise=new Promise((yes,no)=>{resolve=yes;reject=no})
  return {promise,resolve,reject}
}
async function fixture({native=false,barge=false,guest=false,aloud=true,stallFirst=false}={}){
  const events={},calls=[],played=[],delays=new Map(),raw=[]
  const track={enabled:false,readyState:'live'},bar={replaceChildren(){this.innerHTML=''}},confirm={}
  const asr=deferred(),tts=deferred(),next=deferred()
  const route=native?'a'.repeat(24):null
  let released=0,frame,asrSignal,valid=true,index=0,stopped=0
  const win={addEventListener(type,fn){events[type]=fn}}
  const doc={...win,hidden:false}
  function reply(id){
    return [{id,lane:guest?'consult':'voice',state:'done',outbound:1,continuous:1},
      {id:id+123,lane:guest?'consult':'voice',state:'done',outbound:0,ref:id}]
  }
  const voiceUI={
    ready:Promise.resolve(),caps:{asr:true,tts:true},canRecord:()=>true,icon:()=>'',blockFiles:()=>false,
    microphone:async()=>({getAudioTracks:()=>[track]}),
    sample:async(ctx,stream,onFrame)=>{frame=onFrame;return {close(){frame=null}}},
    energy,resample:async chunks=>({length:chunks.length}),
    transcribe(wave,signal){asrSignal=signal;return asr.promise},
    sendAudio:async(wav,meta,signal)=>{raw.push({wav,meta,signal});return {id:22+raw.length,lane:'voice'}},
    playFloor(req,ready){
      if(stallFirst&&!played.length){played.push(req);return tts.promise}
      if(!ready())return
      played.push(req)
      return (played.length===1?tts:next).promise
    },
    stopPlayer(){stopped++},release(){released++}
  }
  const check={checked:false}
  runInNewContext(script,{
    window:win,document:doc,voiceUI,voiceCall:{active:()=>false,phone:''},user:{uid:7},AbortController,
    AudioContext:class{state='running';async resume(){}async close(){}},
    setTimeout(fn,ms){delays.set(ms,fn);return ms},clearTimeout(id){delays.delete(id)},
    $:key=>({'#talkBar':bar,'#startTalk':confirm,'#rawVoice':native&&!guest?check:null,
      '#voiceBarge':{checked:barge},'#replyAloud':{checked:aloud}})[key],esc:x=>x,btn:()=>'',toast(){},key:()=>String(++index),
    dialog(){},dismiss(){},async api(op,body){calls.push({op,body});return {id:22+calls.length,lane:guest?'consult':'voice'}}
  })
  const ctrl=win.directVoice
  const config={valid:()=>valid,viewer:7,rev:4,bot:42,name:'测试助手',guest,route,refresh(){}}
  await ctrl.preview(config)
  assert.equal(calls.length,0)
  assert.equal(frame,undefined)
  if(native&&!guest){check.checked=true;check.onchange()}
  confirm.onclick()
  await settle()
  assert.equal(track.enabled,true)
  return {ctrl,track,calls,played,asr,tts,next,delays,events,raw,bar,reply,
    releaseCount:()=>released,signal:()=>asrSignal,stopped:()=>stopped,
    hide(){doc.hidden=true;events.visibilitychange()},
    revoke(){valid=false;ctrl.observe([])},
    speak(kind='speech'){for(let n=0;n<40;n++)frame(packet(n,n<15?kind:'quiet'),48000)},
    click(talk){events.click({target:{closest:()=>({dataset:{talk}})}})}}
}
test('leaving and revocation discard every queued sentence even when ASR returns late',async()=>{
  for(const end of ['stop','hide','revoke','offline','pagehide']){
    const r=await fixture()
    r.speak();r.speak();await settle()
    assert.equal(r.track.enabled,true)
    if(end==='stop')r.ctrl.stop()
    else if(r.events[end])r.events[end]()
    else r[end]()
    assert.equal(r.signal().aborted,true)
    r.asr.resolve('late')
    await settle()
    assert.equal(r.calls.length,0)
    assert.equal(r.ctrl.active(),false)
    assert.equal(r.releaseCount(),1)
  }
})
test('ASR, waiting for answers and text follow-up do not close the microphone',async()=>{
  const r=await fixture()
  r.speak();r.speak();await settle()
  assert.equal(r.track.enabled,true)
  r.asr.resolve('第一问');await settle()
  assert.equal(r.calls.length,2)
  assert.notEqual(r.calls[0].body.key,r.calls[1].body.key)
  assert.match(r.bar.innerHTML,/2 条待回复/)
  await r.ctrl.sendText('说简单点','typed')
  assert.equal(r.calls[2].body.typed,true)
  assert.equal(r.track.enabled,true)
  for(const m of r.calls){
    assert.equal(m.op,'dm_turn')
    assert.equal(m.body.bot,42)
    assert.equal(m.body.confirmed,true)
    assert.equal(m.body.viewer,7)
  }
  const [q,a]=r.reply(23)
  r.ctrl.observe([q,{...a,ref:18},{...a,lane:'owner'},{...a,outbound:1},...r.reply(48)])
  assert.equal(r.played.length,0)
  for(let i=0;i<2;i++)r.ctrl.observe([q,a,...r.reply(24)])
  assert.equal(r.played.length,1)
  assert.equal(r.played[0].question,23)
  assert.equal(r.track.enabled,false)
  r.speak();await settle()
  assert.equal(r.calls.length,3)
  r.tts.resolve();await settle()
  r.delays.get(450)()
  assert.equal(r.played[1].question,24)
  r.next.resolve();await settle();r.delays.get(450)()
  assert.equal(r.track.enabled,true)
  r.ctrl.stop()
})
test('muting, cancelling one transcription and timing out never submit an unintended turn',async()=>{
  const r=await fixture()
  r.click('mute');r.speak();await settle()
  assert.equal(r.signal(),undefined)
  r.click('resume')
  r.speak();await settle()
  r.click('discard')
  assert.equal(r.signal().aborted,true)
  r.asr.resolve('discard');await settle()
  assert.equal(r.calls.length,0)
  r.speak();await settle()
  assert.equal(r.calls.length,1)
  r.delays.get(180000)()
  assert.equal(r.releaseCount(),1)
  assert.equal(r.ctrl.active(),false)
  assert.equal(r.played.length,0)
})
test('original audio bypasses transcription and is never sent as an owner action',async()=>{
  const r=await fixture({native:true})
  r.speak();r.speak();await settle()
  assert.equal(r.raw.length,2)
  assert.equal(r.raw[0].meta.originalAudio,true)
  assert.equal(r.raw[0].meta.audioRoute,'a'.repeat(24))
  assert.equal(r.calls.length,0)
  assert.equal(r.signal(),undefined)
  r.ctrl.stop()
  const guest=await fixture({native:true,guest:true})
  guest.speak();guest.asr.resolve('你好');await settle()
  assert.equal(guest.raw.length,0)
  assert.equal(guest.calls[0].body.shareConsult,true)
  guest.ctrl.stop()
})
test('text mode skips audio, including answers that arrive in the background',async()=>{
  const r=await fixture({aloud:false})
  await r.ctrl.sendText('第一问','u')
  r.ctrl.observe(r.reply(23))
  r.click('output')
  await r.ctrl.sendText('下一问','v')
  r.ctrl.observe([...r.reply(23),...r.reply(24)])
  assert.deepEqual(r.played.map(x=>x.question),[24])
  r.click('output')
  r.tts.resolve();await settle()
  r.delays.get(450)()
  assert.equal(r.track.enabled,true)
  r.ctrl.stop()
})
test('bursts never reach the transcriber, native adapter or a busy conversation',async()=>{
  for(const native of [true,false]){
    const r=await fixture({native,barge:true})
    r.speak('burst');r.speak('noise');await settle()
    assert.equal(r.signal(),undefined)
    assert.equal(r.calls.length+r.raw.length,0)
    await r.ctrl.sendText('请说下一项','typed')
    r.ctrl.observe(r.reply(23));await settle()
    const before=r.stopped()
    r.speak('burst');await settle()
    assert.equal(r.stopped(),before)
    assert.equal(r.calls.length+r.raw.length,1)
    r.ctrl.stop()
  }
})
test('headphone barge-in stops speech and delivers the new sentence once',async()=>{
  const r=await fixture({barge:true})
  await r.ctrl.sendText('问题','x')
  r.ctrl.observe(r.reply(23))
  assert.equal(r.track.enabled,true)
  r.speak()
  r.asr.resolve('不是这个意思')
  r.tts.resolve()
  await settle()
  assert.equal(r.stopped(),2)
  assert.equal(r.calls.length,2)
  assert.equal(r.calls[1].body.body,'不是这个意思')
  assert.equal(r.track.enabled,true)
  r.ctrl.stop()
})
test('interrupting one answer does not swallow the next one',async()=>{
  const r=await fixture()
  await r.ctrl.sendText('第一句','one')
  await r.ctrl.sendText('第二句','two')
  r.ctrl.observe([...r.reply(23),...r.reply(24)])
  assert.deepEqual(r.played.map(x=>x.question),[23])
  r.click('interrupt')
  r.delays.get(450)()
  r.tts.resolve();await settle()
  assert.deepEqual(r.played.map(x=>x.question),[23,24])
  r.next.resolve();await settle()
  r.ctrl.stop()
})
test('six accepted turns cap the queue without blocking mute or text mode',async()=>{
  const r=await fixture({native:true})
  for(let i=0;i<7;i++){r.speak();await settle()}
  assert.equal(r.raw.length,6)
  await assert.rejects(r.ctrl.sendText('不能丢掉草稿','two'),/6 条/)
  r.click('mute')
  assert.equal(r.track.enabled,false)
  r.click('output')
  r.ctrl.observe(r.reply(23));await settle()
  assert.equal(r.played.length,0)
  r.click('resume')
  r.speak();await settle()
  assert.equal(r.raw.length,7)
  r.ctrl.stop()
})
test('failed and delayed answers cannot cross conversations or be played twice',async()=>{
  const r=await fixture()
  await r.ctrl.sendText('测试','one')
  r.ctrl.observe([{...r.reply(23)[0],state:'failed'}])
  r.ctrl.observe(r.reply(23))
  assert.equal(r.played.length,0)
  assert.equal(r.track.enabled,true)
  await r.ctrl.sendText('测试','two')
  r.ctrl.observe(r.reply(24));r.ctrl.stop()
  r.tts.resolve();await settle()
  assert.equal(r.releaseCount(),1)
  assert.equal(r.ctrl.active(),false)
})

test('an ASR cough label cannot wake the original conversation or suppress typed questions',async()=>{
  const r=await fixture()
  r.speak();await settle()
  r.asr.resolve('[咳嗽声]');await settle()
  assert.equal(r.calls.length,0)
  await r.ctrl.sendText('咳嗽声','typed')
  assert.equal(r.calls.length,1)
})
test('muted private calls with headphone interruption keep all queued answers and never reopen the microphone',async()=>{
  const r=await fixture({native:true,barge:true})
  r.speak();r.speak();await settle()
  assert.equal(r.raw.length,2)
  r.click('mute')
  r.ctrl.observe([...r.reply(23),...r.reply(24)])
  const stops=r.stopped()
  r.speak();await settle()
  assert.equal(r.stopped(),stops)
  assert.equal(r.track.enabled,false)
  assert.equal(r.raw.length,2)
  r.tts.resolve();await settle()
  assert.deepEqual(r.played.map(p=>p.question),[23,24])
  r.next.resolve();await settle()
  assert.equal(r.track.enabled,false)
  assert.match(r.bar.innerHTML,/麦克风已静音/)
  r.ctrl.stop()
})
test('stall before first sound does not strand queued replies when muted',async()=>{
  const r=await fixture({native:true,barge:true,stallFirst:true})
  r.speak();r.speak();await settle()
  r.click('mute')
  r.ctrl.observe([...r.reply(23),...r.reply(24)])
  r.delays.get(60000)()
  assert.deepEqual(r.played.map(p=>p.question),[23,24])
  assert.ok(!r.track.enabled)
  r.tts.resolve();r.next.resolve();await settle()
  r.ctrl.stop()
})
test('a single broken answer does not switch the call to text or discard following answers',async()=>{
  const r=await fixture({native:true,barge:true})
  r.speak();r.speak();await settle()
  r.click('mute')
  r.ctrl.observe([...r.reply(23),...r.reply(24)])
  r.tts.reject(Error('unreadable clip'));await settle()
  assert.deepEqual(r.played.map(p=>p.question),[23,24])
  r.next.resolve();await settle()
  assert.equal(r.track.enabled,false)
  r.ctrl.stop()
})
