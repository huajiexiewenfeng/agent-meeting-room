// No browser, audio device or dependency required. Each packet represents 40 ms.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {packet,energy} from './voice-samples.mjs'
import { runInNewContext } from 'node:vm'

const source=readFileSync(new URL('../web/voice-gate.js',import.meta.url),'utf8')
const voiceGate=runInNewContext(source+'\nvoiceGate')
function scenario(options={}){
  const speech=[],turns=[]
  let lengthWarnings=0,n=0
  const gate=voiceGate({
    activity:value=>speech.push(value),
    complete:(data,rate)=>{assert.equal(rate,48000);turns.push(Array.from(data,p=>p.index))},
    tooLong:()=>lengthWarnings++,
    ...options
  })
  function frames(count,voiced=true,permit=true){
    while(count--){
      const frame=packet(n++,voiced?'speech':'quiet')
      gate.push(frame,48000,energy(frame),permit)
    }
  }
  return {frames,reset:gate.reset,turns,speech,warnings:()=>lengthWarnings}
}

test('an unarmed mic reports activity, never retains pre-consent audio',()=>{
  const s=scenario()
  s.frames(9,true,false)
  s.frames(20)
  s.frames(25,false)
  assert.deepEqual(s.speech,[true,true,false]) // includes one periodic speaking heartbeat
  assert.deepEqual(s.turns,[])
  s.frames(12);s.frames(21,false)
  assert.equal(s.turns.length,1)
  assert.ok(s.turns[0][0]>=30)
})
test('ignore clicks and keep a natural mid-sentence pause',()=>{
  const s=scenario()
  s.frames(2);s.frames(24,false)
  assert.deepEqual(s.speech,[])
  s.frames(8);s.frames(15,false);s.frames(9);s.frames(20,false)
  assert.deepEqual(s.turns,[])
  s.frames(1,false)
  assert.equal(s.turns.length,1)
  assert.ok(s.turns[0].includes(26))
  assert.ok(s.turns[0].includes(57))
  s.frames(10);s.frames(21,false)
  assert.equal(s.turns.length,2)
})
test('mute, withdrawal or playback mid-turn discard the entire question',()=>{
  const s=scenario()
  s.frames(35);s.reset();s.frames(25,false)
  s.frames(10);s.frames(1,true,false);s.frames(30,false)
  assert.deepEqual(s.turns,[])
  assert.deepEqual(s.speech,[true,false,true,false])
})
test('hold the floor, discard an overlong utterance and resume on the next one',()=>{
  const s=scenario()
  s.frames(720);s.frames(25,false)
  assert.equal(s.warnings(),1)
  assert.ok(s.speech.filter(Boolean).length>15)
  assert.equal(s.speech.at(-1),false)
  assert.equal(s.turns.length,0)
  s.frames(8);s.frames(21,false)
  assert.equal(s.turns.length,1)
  assert.ok(s.turns[0][0]>720)
})
test('shared meeting speech fits a longer turn without posting fragments or changing the default',()=>{
  const s=scenario({maxSeconds:()=>58})
  s.frames(1375);s.frames(22,false)
  assert.equal(s.turns.length,1)
  assert.equal(s.turns[0][0],0)
  assert.ok(s.turns[0].includes(1374))
  s.frames(1480);s.frames(22,false)
  assert.equal(s.warnings(),1)
  assert.equal(s.turns.length,1)
  s.frames(50);s.reset();s.frames(25,false)
  assert.equal(s.turns.length,1)
})

test('bursts, keyboard clicks, continuous fan noise and stationary tones cannot send or interrupt',()=>{
  for(const rate of [16000,44100,48000]){
    for(const kind of ['noise','burst','click','hum']){
      const events=[]
      const g=voiceGate({activity:value=>events.push(value),complete:()=>events.push('turn'),tooLong:()=>events.push('limit')})
      function feed(n,type,barge=false){
        for(let i=0;i<n;i++){
          const x=packet(i,type,rate)
          g.push(x,rate,energy(x),true,barge)
        }
      }
      feed(15,kind,true);feed(25,'quiet')
      feed(100,kind);feed(25,'quiet')
      feed(3,'speech');feed(26,'quiet')
      assert.deepEqual(events,[],kind+' '+rate)
      feed(15,'speech');feed(24,'quiet')
      assert.deepEqual(events,[true,false,'turn'])
    }
  }
})

test('steady background after a question cannot monopolize the channel',()=>{
  for(const background of ['hum','noise','click']){
    const events=[]
    const g=voiceGate({activity:yes=>events.push(yes),complete:()=>events.push('turn'),tooLong:()=>events.push('timeout')})
    for(let i=0;i<55;i++){
      const p=packet(i,i<13?'speech':background)
      g.push(p,48000,energy(p),true)
    }
    assert.deepEqual(events,[true,false,'turn'],background)
  }
})

test('ignore only isolated ASR noise labels, not a question mentioning a cough',()=>{
  const filter=runInNewContext(source+'\nvoiceTranscript')
  for(const text of ['[咳嗽声]','清嗓子',' [COUGHING] ','（噪音）','…','嗯，呃。',null])assert.equal(filter(text),false)
  for(const text of ['请继续。','咳嗽为什么会发送？','背景音会影响识别吗？','好'])assert.equal(filter(text),true)
})

test('steady loud background must not join separate short bursts into a spoken turn',()=>{
  for(const rate of [16000,44100,48000]){
    for(const playback of [false,true]){
      const events=[]
      const g=voiceGate({activity:yes=>events.push(yes),complete:()=>events.push('turn'),tooLong:()=>events.push('timeout')})
      let i=0
      function push(count,tone){
        for(let n=0;n<count;n++){
          const p=packet(i++,'quiet',rate)
          const v=tone?packet(i,'speech',rate):null
          for(let j=0;j<p.length;j++)p[j]=p[j]*26+(v?v[j]:0)
          g.push(p,rate,energy(p),true,playback)
        }
      }
      push(30,false)
      push(2,true);push(4,false);push(2,true);push(25,false)
      assert.deepEqual(events,[])
      push(18,true);push(27,false)
      assert.deepEqual(events,[true,false,'turn'])
    }
  }
})
