// Exercise races in the production controller without any microphone, account
// or real network. Use the normal speech gate and decoded 40 ms audio frames.
import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'

const script=['voice-gate','direct-voice'].map(name=>
  readFileSync(new URL('../web/'+name+'.js',import.meta.url),'utf8')).join('\n')
const settle=()=>new Promise(resolve=>setImmediate(resolve))
function deferred(){
  let resolve
  const promise=new Promise(done=>{resolve=done})
  return {promise,resolve}
}
async function fixture(){
  const events={},calls=[],played=[],delays=new Map()
  const track={enabled:false,readyState:'live'},bar={replaceChildren(){this.innerHTML=''}},confirm={}
  const asr=deferred(),tts=deferred()
  let released=0,frame,asrSignal,valid=true
  const win={addEventListener(type,fn){events[type]=fn}}
  const doc={...win,hidden:false}
  const voiceUI={
    ready:Promise.resolve(),caps:{asr:true,tts:true},canRecord:()=>true,icon:()=>'',blockFiles:()=>false,
    microphone:async()=>({getAudioTracks:()=>[track]}),
    sample:async(ctx,stream,onFrame)=>{frame=onFrame;return {close(){frame=null}}},
    energy:packet=>packet,resample:async()=>({}),
    transcribe(wave,signal){asrSignal=signal;return asr.promise},
    playFloor(req){played.push(req);return tts.promise},stopPlayer(){},release(){released++}
  }
  runInNewContext(script,{
    window:win,document:doc,voiceUI,voiceCall:{active:()=>false,phone:''},user:{uid:7},AbortController,
    AudioContext:class{state='running';async resume(){}async close(){}},
    setTimeout(fn,ms){delays.set(ms,fn);return ms},clearTimeout(id){delays.delete(id)},
    $:key=>({'#talkBar':bar,'#startTalk':confirm})[key],esc:x=>x,btn:()=>'',toast(){},key:()=>'once',
    dialog(){},dismiss(){},async api(op,body){calls.push({op,body});return {id:23,lane:'voice'}}
  })
  const ctrl=win.directVoice
  const config={valid:()=>valid,viewer:7,rev:4,bot:42,name:'测试助手',refresh(){}}
  await ctrl.preview(config)
  assert.equal(calls.length,0)
  assert.equal(frame,undefined)
  confirm.onclick()
  await settle()
  assert.equal(track.enabled,true)
  return {ctrl,track,calls,played,asr,tts,delays,events,
    releaseCount:()=>released,signal:()=>asrSignal,
    hide(){doc.hidden=true;events.visibilitychange()},
    revoke(){valid=false;ctrl.observe([])},
    speak(){for(let n=0;n<40;n++)frame(n<15 ? .05 : .001,48000)},
    click(talk){events.click({target:{closest:()=>({dataset:{talk}})}})}}
}

test('leaving, revocation and hidden pages discard transcription even when ASR returns late',async()=>{
  for(const end of ['stop','hide','revoke','offline','pagehide']){
    const r=await fixture()
    r.speak();await settle()
    assert.equal(r.track.enabled,false)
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
test('only a matching completed answer is spoken, once, without listening to playback',async()=>{
  const r=await fixture()
  r.speak();await settle()
  r.asr.resolve('第一问');await settle()
  assert.equal(r.calls[0].op,'dm_turn')
  assert.equal(r.calls[0].body.bot,42)
  assert.equal(r.calls[0].body.confirmed,true)
  const question={id:23,lane:'voice',state:'done',outbound:1,continuous:1}
  const reply={id:27,lane:'voice',state:'done',outbound:0,ref:23}
  r.ctrl.observe([question,{...reply,ref:18},{...reply,lane:'owner'},{...reply,outbound:1}])
  assert.equal(r.played.length,0)
  r.ctrl.observe([question,reply]);r.ctrl.observe([question,reply])
  assert.equal(r.played.length,1)
  assert.equal(r.played[0].question,23)
  assert.equal(r.played[0].id,27)
  assert.equal(r.track.enabled,false)
  r.speak();await settle()
  assert.equal(r.calls.length,1)
  r.tts.resolve();await settle()
  assert.equal(r.track.enabled,false)
  r.delays.get(450)()
  assert.equal(r.track.enabled,true)
  r.ctrl.stop()
})
test('muting, cancelling one sentence and timing out never start a new turn',async()=>{
  const r=await fixture()
  r.click('mute');r.speak();await settle()
  assert.equal(r.signal(),undefined)
  r.click('resume');r.delays.get(450)()
  r.speak();await settle()
  r.click('discard')
  assert.equal(r.signal().aborted,true)
  r.asr.resolve('discard');await settle()
  assert.equal(r.calls.length,0)
  r.delays.get(450)();r.speak();await settle()
  assert.equal(r.calls.length,1)
  r.delays.get(180000)()
  assert.equal(r.releaseCount(),1)
  assert.equal(r.ctrl.active(),false)
  assert.equal(r.played.length,0)
})
