// Pure adapter tests. Never touch a user session or call a real model.
import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { readFile } from 'node:fs/promises'
import { runInNewContext } from 'node:vm'
const source=await readFile(new URL('../skill/agent-chat/scripts/chat.mjs',import.meta.url),'utf8')
const code=source.slice(source.indexOf('function spokenTurn('),source.indexOf('async function recentVoiceTurns('))+
  source.slice(source.indexOf('const meetingError='),source.indexOf('async function listenLoop('))
const thread='source'
const {sampleMeeting,meetingInput,meetingText,answerMeeting}=runInNewContext(
  code+';({sampleMeeting,meetingInput,meetingText,answerMeeting})',{thread,randomUUID:()=>'client'})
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
function desktopWriter(fault){
  const base=host()
  const trace=[],events=[],id='isolated',answer='isolated-answer'
  let isolated=false
  const call=async(method,p,observe)=>{
    trace.push(method)
    if(method==='thread/resume')throw Error(fault==='unknown'?'maybe_sent':'audio_existing_writer')
    if(method==='thread/start'){
      assert.ok(p.ephemeral&&p.isolatedDynamicTools&&p.dynamicTools.length===0&&p.environments.length===0)
      assert.equal(p.model,'m')
      assert.equal(p.modelProvider,'p')
      assert.equal(p.allowProviderModelFallback,false)
      assert.ok(!p.cwd&&!p.threadId&&!p.approvalPolicy)
      isolated=true
      return {thread:{id:fault==='original'?thread:id,ephemeral:fault!=='persisted',environments:[]},
        sandbox:{type:'readOnly',networkAccess:false},instructionSources:fault==='private'?['x']:[],
        model:fault==='model'?'other':'m',modelProvider:'p',isolatedDynamicTools:fault!=='tools'}
    }
    if(method==='thread/unsubscribe'){assert.equal(p.threadId,id);return {}}
    if(method==='turn/start'){
      assert.equal(p.threadId,id)
      assert.equal(p.environments.length,0)
      const raw=p.input[0].text
      assert.ok(raw.includes('周三到。')&&raw.includes('哪天到？'))
      assert.doesNotMatch(raw,/test-grant|not-for-the-host/)
      const item=i=>({method:'item/completed',params:{threadId:id,turnId:'new',item:i}})
      observe(item({type:'userMessage',clientId:fault==='other'?'wrong':p.clientUserMessageId}))
      if(fault==='tool')events.push(item({type:'commandExecution'}))
      events.push(item({type:'agentMessage',phase:'final_answer',text:answer}),
        {method:'turn/completed',params:{threadId:id,turn:{id:'new',status:'completed'}}})
      if(fault==='lost')throw Error('unknown')
      return {turn:{id:'new'}}
    }
    if(isolated&&fault==='drift'&&method==='thread/read')return {thread:{id:thread,model:'other',modelProvider:'p'}}
    return base.call(method,p)
  }
  return {call,trace,receive:async()=>{assert.ok(events.length);return events.shift()}}
}
test('a confirmed desktop writer can use the same model with only shared context and no tools',async()=>{
  const con=desktopWriter(),stats={startedAt:Date.now()}
  assert.equal(await sampleMeeting(con,meetingInput(job,original),stats,true),'isolated-answer')
  assert.equal(stats.roomOnly,true)
  assert.equal(con.trace.filter(k=>k==='turn/start').length,1)
  assert.ok(con.trace.includes('thread/unsubscribe')&&!con.trace.includes('thread/sample'))
})
test('unsupported isolation, private instructions, mixed turns and uncertain requests fail closed',async()=>{
  for(const fault of ['original','persisted','private','model','tools','tool','other','drift','lost','unknown','old-site']){
    const con=desktopWriter(fault)
    await assert.rejects(sampleMeeting(con,meetingInput(job,original),{},fault!=='old-site'))
    assert.ok(!con.trace.includes('thread/sample'))
    assert.equal(con.trace.filter(k=>k==='turn/start').length,['tool','other','drift','lost'].includes(fault)?1:0)
    if(['unknown','old-site'].includes(fault))assert.ok(!con.trace.includes('thread/start'))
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
