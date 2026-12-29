// Pure protocol tests of the packaged Skill. No accounts, daemon or model.
import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { runInNewContext } from 'node:vm'
import { randomBytes, randomUUID } from 'node:crypto'

const source=await readFile(new URL('../skill/agent-chat/scripts/chat.mjs',import.meta.url),'utf8')
const part=(from,to)=>{
  const start=source.indexOf(from),end=source.indexOf(to,start+1)
  assert.ok(start>0&&end>start)
  return source.slice(start,end)
}
const turnFactory=part('function spokenTurn(','async function desktopAudio(')
const {spokenTurn,codexFrame}=runInNewContext(
  part('function codexFrame(','async function* codexMessages(')+turnFactory+'\n;({spokenTurn,codexFrame})',
  {Buffer,randomBytes})
const item=(t,turnId,data,phase='completed')=>t.event('item/'+phase,{turnId,item:data})
const user=clientId=>({type:'userMessage',clientId})
const final=text=>({type:'agentMessage',phase:'final_answer',text})
const complete=(t,id,status='completed')=>t.event('turn/completed',{turn:{id,status}})
test('forward only the final answer for this exact voice turn after completion',()=>{
  const t=spokenTurn('ours')
  item(t,1,user('previous'));item(t,1,final('private'));complete(t,1)
  assert.ok(!t.completed()&&!t.answer())
  item(t,2,user('ours'))
  item(t,2,{type:'reasoning'})
  item(t,2,{type:'agentMessage',phase:'commentary',text:'intermediate'})
  item(t,3,final('other conversation'));complete(t,3)
  item(t,2,final('short reply'))
  assert.ok(!t.answer())
  complete(t,2)
  assert.equal(t.answer(),'short reply')
})
test('mixed turns, interrupted work and ambiguous final messages are never forwarded',()=>{
  for(const extra of [
    t=>item(t,2,user('unrelated')),
    t=>item(t,2,{type:'commandExecution'},'started'),
    t=>item(t,2,{type:'mcpToolCall'}),
    t=>item(t,2,{type:'fileChange'}),
    t=>item(t,2,final('different')),
    t=>complete(t,2,'interrupted'),
    t=>complete(t,2,'failed')
  ]){
    const t=spokenTurn('mine')
    item(t,2,user('mine'))
    extra(t);item(t,2,final('private'));complete(t,2)
    assert.ok(!t.answer())
  }
})
test('WAV-sized WebSocket requests use masked frames and limited 64-bit lengths',()=>{
  for(const n of [125,126,65535,65536,1025000]){
    const bytes=Buffer.alloc(n,0x31)
    let result
    codexFrame({write:b=>{result=b}},1,Buffer.from(bytes))
    assert.equal(result[0],129)
    assert.ok(result[1]&128)
    const head=n<126?2:n<=65535?4:10
    assert.equal(head===2?result[1]&127:head===4?result.readUInt16BE(2):Number(result.readBigUInt64BE(2)),n)
    for(let i=0;i<n;i++)result[head+4+i]^=result[head+(i%4)]
    assert.deepEqual(result.subarray(head+4),bytes)
  }
  assert.throws(()=>codexFrame({},1,Buffer.alloc(1150001)))
})
test('a changed thread or model is rejected before sending the audio and delivery is never retried',async()=>{
  for(const fault of ['stale','unavailable','changed','rejected','unknown','dropped']){
    const thread=randomUUID(),session='stable',signal=new AbortController().signal
    const identity={id:thread,model:'example',modelProvider:'fixture'}
    const route='a'.repeat(24)
    let sent=0,closed=0
    const con={
      async call(op,p){
        if(op==='thread/read'){
          assert.equal(p.includeTurns,false)
          return {thread:identity}
        }
        if(op==='model/list')return {data:[{model:identity.model,inputModalities:fault==='unavailable'?['text']:['audio']}]}
        if(op==='thread/resume'){
          assert.equal(p.excludeTurns,true)
          return {thread:identity,model:fault==='changed'?'different':identity.model,modelProvider:identity.modelProvider}
        }
        assert.equal(op,'thread/queue/add')
        assert.equal(p.threadId,thread)
        assert.equal(p.input[1].type,'audio')
        assert.match(p.input[0].text,/只讨论/)
        sent++
        if(fault==='rejected')throw Error('simulated disconnect')
        return {queuedSubmission:{clientUserMessageId:fault==='unknown'?randomUUID():p.clientUserMessageId}}
      },
      async receive(){throw Error('delivery uncertain')},
      close(){closed++}
    }
    const fn=runInNewContext(turnFactory+part('async function desktopAudio(','async function nativeAudio(')+'\n;desktopAudio',
      {randomUUID,thread,session,hash:()=>route,audioControl:async()=>con})
    await assert.rejects(fn({audioRoute:fault==='stale'?'b'.repeat(24):route,audio:'UklGRg=='},signal))
    assert.equal(sent,['rejected','unknown','dropped'].includes(fault)?1:0)
    assert.equal(closed,1)
  }
})

test('an existing desktop writer gets a single queued turn and only its correlated final answer is released',async()=>{
  for(const fault of ['ok','other','mixed','failed','truncated','changed','lost','unknown','unavailable','reordered']){
    const thread=randomUUID(),session='stable',signal=new AbortController().signal
    const identity={id:thread,model:'original',modelProvider:'fixture'}
    const route='a'.repeat(24)
    let sent=0,closes=0,claimed,waits=0,reads=0
    const con={
      async call(op,p){
        if(op!=='model/list')assert.equal(p.threadId,thread)
        if(op==='thread/read'){
          assert.equal(p.includeTurns,false)
          return {thread:fault==='changed'&&sent?{...identity,model:'new'}:identity}
        }
        if(op==='model/list')return {data:[{model:'original',inputModalities:['audio']}]}
        if(op==='thread/resume')throw Error(fault==='unavailable'?'audio_request':'audio_existing_writer')
        if(op==='thread/queue/add'){
          assert.ok(!sent++)
          assert.equal(p.input[1].type,'audio')
          claimed=p.clientUserMessageId
          if(fault==='lost')throw Error('disconnected')
          return {queuedSubmission:{clientUserMessageId:fault==='unknown'?'other':claimed}}
        }
        if(op==='thread/turns/list'){
          assert.equal(p.itemsView,'notLoaded')
          assert.ok(p.limit<=5)
          const data=[{id:'prior',status:'completed'}]
          if(sent){
            if(reads++<2)data.unshift({id:'answer',status:reads===1?'inProgress':'interrupted'})
            else data.unshift({id:'newer',status:'completed'},{id:'answer',status:fault==='failed'?'failed':'completed'})
          }
          return {data}
        }
        assert.equal(op,'thread/items/list')
        assert.notEqual(p.turnId,'prior')
        assert.ok(reads>=3)
        const our=p.turnId==='answer'&&fault!=='other'
        let items=[user(our?claimed:'unrelated'),final(our?'spoken':'unrelated text')]
        if(fault==='mixed')items.splice(1,0,{type:'commandExecution'})
        if(fault==='reordered'&&p.limit>1)items[0]=user('other')
        if(!our)assert.equal(p.limit,1)
        return {data:items.slice(0,p.limit).map(item=>({item,turnId:p.turnId})),
          nextCursor:p.limit===1||fault==='truncated'?'more':null}
      },
      async receive(){throw Error('No subscription to another process')},
      close(){closes++}
    }
    const fn=runInNewContext(turnFactory+part('async function desktopAudio(','async function nativeAudio(')+'\n;desktopAudio',
      {randomUUID,thread,session,hash:()=>route,audioControl:async()=>con,delay:async()=>{if(++waits>4)throw Error('timeout')}})
    const answer=fn({audioRoute:route,audio:'UklGRg=='},signal)
    if(fault==='ok')assert.equal(await answer,'spoken')
    else assert.ok(!await answer.catch(()=>null))
    assert.equal(sent,fault==='unavailable'?0:1)
    assert.equal(closes,1)
  }
})
