// Pure adapter tests. Never touch a user session or call a real model.
import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { runInNewContext } from 'node:vm'
const source=await readFile(new URL('../skill/agent-chat/scripts/chat.mjs',import.meta.url),'utf8')
const code=source.slice(source.indexOf('const meetingError='),source.indexOf('async function listenLoop('))
const thread='source'
const {sampleMeeting,meetingInput,meetingText,answerMeeting}=runInNewContext(
  code+';({sampleMeeting,meetingInput,meetingText,answerMeeting})',{thread})
const original={room:'test',self:4}
const job={...original,ref:9,name:'Test agent',question:'哪天到？',discussionOnly:true,
  grant:'test-grant',meetingContext:{discussionOnly:true,turns:[
    {seq:7,kind:'speech',name:'Alice',body:'周三到。',secret:'not-for-the-host'}]}}
function host(fault){
  let calls=[],samples=0
  const info={id:thread,status:{type:fault==='busy'?'active':fault==='warm'?'idle':'notLoaded'},model:'m',modelProvider:'p'}
  const head={status:'completed',id:'head'}
  const outcome={responseId:'result',sourceTurnId:head.id,text:'周三到。'}
  return {calls,call:async(method,p)=>{
    calls.push(method)
    assert.equal(p.threadId,thread)
    if(method==='thread/read')return {thread:samples&&fault==='identity'?{...info,model:'different'}:info}
    if(method==='thread/queue/list')return {data:fault==='queued'?[{}]:[]}
    if(method==='thread/resume'){
      assert.ok(!p.approvalPolicy&&!p.permissions&&!p.sandbox&&!p.developerInstructions)
      assert.deepEqual(Object.keys(p.config),['thread_unload_delay_secs'])
      return {thread:info,model:'m',modelProvider:'p'}
    }
    if(method==='thread/turns/list'){
      assert.ok(p.itemsView==='notLoaded'&&p.limit===1)
      return {data:[samples&&fault==='moved'?{...head,id:'moved'}:head]}
    }
    assert.equal(method,'thread/sample')
    assert.equal(++samples,1)
    assert.equal(p.expectedTurnId,head.id)
    assert.ok(p.disableMcp&&!p.allowInProgressTurn&&!p.stream)
    assert.ok(p.prompt.includes('周三到。')&&p.prompt.includes('哪天到？'))
    assert.ok(!p.prompt.includes('test-grant')&&!p.prompt.includes('not-for-the-host'))
    if(fault==='unsupported')throw Error('unsupported')
    if(fault==='tool')return {...outcome,text:null}
    if(fault==='other')return {...outcome,sourceTurnId:'other'}
    return outcome
  }}
}
test('one sample of an idle or restored source, no work turns, permission changes or inbox',async()=>{
  for(const mode of ['warm','cold']){
    const con=host(mode)
    assert.equal(await sampleMeeting(con,meetingInput(job,original),{}),'周三到。')
    assert.equal(con.calls.includes('thread/resume'),mode==='cold')
    assert.equal(con.calls.filter(k=>k==='thread/sample').length,1)
  }
})
test('busy, moved, unrelated, tool and unsupported results never become a second model request',async()=>{
  for(const mode of ['busy','queued','moved','identity','other','tool','unsupported']){
    const con=host(mode)
    await assert.rejects(sampleMeeting(con,meetingInput(job,original),{}))
    assert.equal(con.calls.filter(k=>k==='thread/sample').length,['busy','queued'].includes(mode)?0:1)
  }
})
test('reject mixed identity, future context and arbitrary outbound material',()=>{
  for(const patch of [{self:5},{room:'other'},{discussionOnly:false},{ref:7},{question:''},{meetingContext:{turns:[]}}])
    assert.throws(()=>meetingInput({...job,...patch},original))
  for(const body of ['@all','＠所有人','Bearer abc','https://example.org','x'.repeat(1201),'test-grant','','x\u202ey'])
    assert.throws(()=>meetingText(body,job.grant))
  assert.equal(meetingText(' 周三到。 ',job.grant),'周三到。')
})
test('ambiguous delivery is neither repeated nor acknowledged as a failure',async()=>{
  const trace=[]
  const vars={thread,sessionFile:'state',setTimeout,clearTimeout,
    load:async()=>({device:'d',slot:'s',rooms:{test:{}}}),
    api:async(op,p)=>{
      trace.push(op)
      if(op==='meeting_take')return job
      assert.equal(p.body,'唯一答复')
      assert.equal(p.ref,9)
      throw Error('unknown delivery')
    }}
  const fn=runInNewContext(code+';meetingHost=async()=>"唯一答复";answerMeeting',vars)
  const stats={startedAt:Date.now()}
  await fn({...original,slot:'s',device:'d'},{room:'test',slot:'s'},9,stats,new AbortController(),async()=>true)
  assert.equal(stats.status,'unconfirmed')
  assert.deepEqual(trace,['meeting_take','meeting_reply'])
  assert.doesNotMatch(JSON.stringify(stats),/test-grant|唯一答复|unknown delivery/)
})
