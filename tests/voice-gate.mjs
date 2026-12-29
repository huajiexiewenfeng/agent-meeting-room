// No browser, audio device or dependency required. Each packet represents 40 ms.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { runInNewContext } from 'node:vm'

const source=readFileSync(new URL('../web/voice-gate.js',import.meta.url),'utf8')
const voiceGate=runInNewContext(source+'\nvoiceGate')
function scenario(){
  const speech=[],turns=[]
  let lengthWarnings=0,n=0
  const gate=voiceGate({
    activity:value=>speech.push(value),
    complete:(data,rate)=>{assert.equal(rate,48000);turns.push(Array.from(data))},
    tooLong:()=>lengthWarnings++
  })
  function frames(count,voiced=true,permit=true){
    while(count--)gate.push(n++,48000,voiced ? .05 : .001,permit)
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
