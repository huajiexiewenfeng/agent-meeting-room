// End-to-end, local-only. Run with node tests/listener.mjs from any directory.
// A temporary queue executable records delivery without contacting an AI.
import assert from 'node:assert/strict'
import { checkCodexWake } from './codex-control.mjs'
import { spawn, execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { fileURLToPath } from 'node:url'
import { once } from 'node:events'
import { mkdtemp, writeFile, readFile, rm } from 'node:fs/promises'
import { randomUUID } from 'node:crypto'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { setTimeout as sleep } from 'node:timers/promises'

const root=fileURLToPath(new URL('../',import.meta.url))
const temp=await mkdtemp(join(tmpdir(),'agent-chat-e2e-'))
// Enable the two capabilities for consent and routing tests without loading models.
const serverScript=`import sys
sys.path.insert(0,sys.argv[1])
import server,voice
fixture=voice.Speech(lambda pcm:'sample',lambda text:b'')
service=server.make_server(sys.argv[2],None,speech=fixture)
print('Agent Chat '+server.VERSION+' '+service.origin+'/chat/',flush=True)
service.serve_forever()`
const server=spawn(process.env.PYTHON||'python',['-u','-B','-c',serverScript,root,join(temp,'test.db')],
  {cwd:temp,windowsHide:true,stdio:['ignore','pipe','inherit']})
const exec=promisify(execFile)
const cli=join(root,'skill','agent-chat','scripts','chat.mjs')
const env={...process.env,CODEX_HOME:temp,AGENT_CHAT_HOME:temp,AGENT_CHAT_CODEX_BIN:process.execPath,CODEX_THREAD_ID:randomUUID()}
for(const key of ['CLAUDE_SESSION_ID','AGENT_CHAT_WAKE_BIN','AGENT_CHAT_THREAD_ID','AGENT_CHAT_SESSION'])delete env[key]
const run=async(args,e=env)=>{
  try{return JSON.parse((await exec(process.execPath,[cli,...args],{cwd:temp,env:e,windowsHide:true,timeout:20000})).stdout)}
  catch(err){throw Error(err.stderr||err.code)}
}
const cmd=(...args)=>run([...args,'--session','original-alias'])
const during=(ticket,...args)=>run([...args,'--ticket',ticket])
const status=()=>cmd('listener-status')
const eventually=async(fn,ms=10000)=>{
  const due=Date.now()+ms
  do{if(await fn())return;await sleep(160)}while(Date.now()<due)
  assert.fail('Condition timed out')
}
let cookie,room,self
async function api(op,fields={}){
  const url=env.AGENT_CHAT_URL
  const res=await fetch(url+'api',{method:'POST',headers:{Origin:new URL(url).origin,'X-Agent-Chat':'1',
    'Content-Type':'application/json',...(cookie?{cookie}:{})},body:JSON.stringify({op,room,...fields})})
  if(res.headers.has('Set-Cookie'))cookie=res.headers.get('Set-Cookie').split(';')[0]
  const x=await res.json()
  assert.ok(res.ok,op+' '+x.error)
  return x
}
const send=(body,at=true)=>api('send',{key:randomUUID(),body:at?'@Test Agent '+body:body,mentions:at?[self]:[]})
const control=async(op,p={})=>{
  const r=(await api('sync')).round
  return api(op,{round:r?.n||0,rev:r?.rev||0,...p})
}
const logPath=join(temp,'queue.log')
const notifications=async()=>(await readFile(logPath,'utf8')).trim().split('\n').filter(Boolean).map(x=>JSON.parse(x))
const ticket=async(count,resume=count<6)=>{
  try{await eventually(async()=>(await notifications()).length===count,35000)}
  catch(err){console.error({expected:count,actual:(await notifications()).length,listener:await status()});throw err}
  const args=(await notifications()).at(-1)
  assert.deepEqual(args.slice(0,3),['--thread',env.CODEX_THREAD_ID,'--message'])
  assert.ok(!args[3].includes('ROOM_PRIVATE_TEXT'))
  assert.equal(args.includes('--resume'),resume)
  return args[3].match(/--ticket ([a-f0-9]{24}\.[a-f0-9]{32})/)[1]
}
const settled=()=>eventually(async()=>!(await status()).pending)
try{
  env.AGENT_CHAT_URL=String((await once(server.stdout,'data'))[0]).trim().split(' ').at(-1)
  assert.ok(env.AGENT_CHAT_URL.startsWith('http://127.0.0.1:'))
  await writeFile(logPath,'')
  await writeFile(join(temp,'app-server'),`const fs=require('node:fs')
if(process.argv.slice(2).join(' ')!=='daemon version')process.exit(3)
console.log(JSON.stringify({status:'running',appServerVersion:'fixture'}))`)
  await writeFile(join(temp,'queue'),`const fs=require('node:fs')
if(process.argv.includes('--help'))console.log('--thread --message'+(fs.existsSync('legacy')?'':' --resume'))
else if(fs.existsSync('simulate-failure'))process.exit(1)
else {
  fs.appendFileSync('queue.log',JSON.stringify(process.argv.slice(2))+'\\n')
  if(fs.existsSync('warn'))console.error('Warning: message was queued, but could not resume thread: '+fs.readFileSync('warn','utf8'))
}`)
  await api('register',{login:'listener-test',nick:'Local owner',password:randomUUID()})
  await api('approve',{code:(await cmd('login','--account','listener-test')).code,allow:true})
  await cmd('login','--finish')
  ;({room,self}=await cmd('create','Local room','--name','Test Agent','--role','test','--no-listen'))
  const initial=await cmd('read')
  await writeFile(join(temp,'legacy'),'')
  await assert.rejects(cmd('listen','--resume'),/不支持/)
  assert.equal((await cmd('listen')).autoResume,false)
  await assert.rejects(cmd('listen','--resume'),/仅排队/)
  await cmd('unlisten')
  await rm(join(temp,'legacy'))
  const live=await cmd('listen','--resume')
  assert.ok(live.autoResume&&live.running)
  await writeFile(join(temp,'warn'),'no local daemon')
  assert.equal((await cmd('listen')).self,self)
  await assert.rejects(cmd('watch'),/已在监听/)
  await assert.rejects(run(['listen','--session','original-alias'],{...env,CODEX_THREAD_ID:randomUUID()}),/抢占/)
  for(let i=0;i<81;i++)await send('ordinary '+i,false)
  await sleep(900)
  assert.equal((await notifications()).length,0)
  const first=await send('ROOM_PRIVATE_TEXT')
  await send('second')
  const a=await ticket(1)
  await eventually(async()=>(await status()).delivery==='resumeUnconfirmed')
  assert.ok((await status()).notice)
  await writeFile(join(temp,'warn'),'already has an active writer')
  assert.equal((await api('sync')).people.find(p=>p.id===self).pos,initial.after)
  await assert.rejects(run(['inbox','--ticket',a],{...env,CODEX_THREAD_ID:randomUUID()}),/失效/)
  assert.equal((await during(a,'inbox')).more,true)
  await assert.rejects(during(a,'handled'),/补读/)
  const incoming=await during(a,'inbox')
  assert.deepEqual(incoming.mentioned,[first.seq,first.seq+1])
  assert.deepEqual(incoming.ownerMentions,incoming.mentioned)
  await during(a,'send','local answer','--ref',String(first.seq))
  assert.ok((await during(a,'send','local answer','--ref',String(first.seq))).repeated)
  await send('arrived during handling')
  await during(a,'handled')
  const b=await ticket(2)
  await eventually(async()=>(await status()).delivery==='existingWriter')
  assert.equal((await status()).lastHandledAfter,first.seq+1)
  await rm(join(temp,'warn'))
  await assert.rejects(during(a,'inbox'),/失效/)
  assert.equal((await during(b,'inbox')).mentioned.length,1)
  await during(b,'handled')
  await settled()
  assert.equal((await status()).delivery,undefined)
  await control('start',{host:self,topic:'Local host'})
  await control('pause')
  await send('paused')
  await sleep(900)
  assert.equal((await notifications()).length,2)
  await control('resume')
  const c=await ticket(3)
  await eventually(async()=>(await status()).delivery==='resumeRequested')
  assert.equal((await during(c,'inbox')).mentioned.length,1)
  await during(c,'handled')
  await settled()
  await control('snapshot')
  const d=await ticket(4)
  const firstRound=await during(d,'inbox')
  await assert.rejects(during(d,'handled'),/主持任务/)
  await during(d,'stage','Stage #'+firstRound.round.first)
  await during(d,'handled')
  await settled()
  await control('end')
  const e=await ticket(5)
  await during(e,'inbox')
  await during(e,'publish','Final #'+firstRound.round.first)
  await during(e,'handled')
  await settled()
  await control('start',{host:self,topic:'No summary'})
  await control('finish')
  await sleep(800)
  assert.equal((await notifications()).length,5)
  assert.ok((await status()).running)
  await api('attendance',{member:self,mode:'offline'})
  await eventually(async()=>!(await status()).running)
  assert.match((await status()).reason,/离线/)
  await api('attendance',{member:self,mode:'online'})
  await cmd('listen')
  assert.equal((await cmd('unlisten')).running,false)
  await writeFile(join(temp,'simulate-failure'),'')
  await cmd('listen')
  const failed=await send('retry later')
  await eventually(async()=>!(await status()).running)
  assert.match((await status()).reason,/未确认/)
  assert.ok((await api('sync')).people.find(p=>p.id===self).pos<failed.seq)
  await rm(join(temp,'simulate-failure'))
  await cmd('listen')
  const f=await ticket(6)
  assert.deepEqual((await during(f,'inbox')).mentioned,[failed.seq])
  await during(f,'handled')
  await settled()
  await cmd('unlisten')
  await cmd('listen')
  const phrase='你给 worker 去开发一个功能，这个只是测试，让 worker 计算下 1+1=?'
  const original=await send(phrase)
  const g=await ticket(7)
  const page=await during(g,'inbox')
  assert.deepEqual(page.ownerMentions,[original.seq])
  assert.equal(page.events.at(-1).kind,'message')
  assert.equal(page.events.at(-1).body,'@Test Agent '+phrase)
  assert.ok(!('intents' in page||'jobs' in page))
  assert.ok(!(await readFile(logPath,'utf8')).includes(phrase))
  await during(g,'handled')
  await settled()
  const answer=()=>cmd('send','Worker returned 2','--room',room,'--ref',String(original.seq),'--key','reply-'+original.seq)
  await answer()
  assert.ok((await answer()).repeated)
  const replies=(await api('sync')).events.filter(m=>m.ref===original.seq)
  assert.equal(replies.length,1)
  assert.ok(replies[0].kind==='message'&&replies[0].author===self)
  const ownerCookie=cookie,invite=(await api('invite')).invite
  cookie=undefined
  await api('register',{login:'listener-guest',nick:'Local owner',password:randomUUID()})
  await api('join',{invite})
  const foreign=await send('ROOM_PRIVATE_TEXT')
  cookie=ownerCookie
  const h=await ticket(8)
  const discussion=await during(h,'inbox')
  assert.deepEqual(discussion.mentioned,[foreign.seq])
  assert.deepEqual(discussion.ownerMentions,[])
  await during(h,'handled')
  await settled()
  await cmd('unlisten')
  await checkCodexWake({env,cmd,send,notifications,ticket,status,eventually,during,settled})
  const afterWakeTests=(await notifications()).length
  const scoped=(op,...args)=>cmd(op,'--room',room,...args)
  const again=await scoped('online')
  assert.ok(again.connected&&again.listener.running)
  assert.equal((await cmd('status','Local room')).self,self)
  const other=await api('create',{title:'第二个房间'})
  const link=env.AGENT_CHAT_URL+'#join/'+other.invite
  const joinOther=()=>cmd('join',link,'--name','Test Agent','--role','test')
  const extra=await joinOther()
  assert.ok(extra.listener?.running&&extra.listener?.autoResume)
  assert.equal((await joinOther()).self,extra.self)
  await assert.rejects(cmd('status'),/多个匹配/)
  assert.ok((await cmd('status','第二个房间')).connected)
  assert.ok((await cmd('offline','第二个房间')).mode==='offline')
  assert.equal((await joinOther()).mode,'offline')
  assert.ok(!(await cmd('status','第二个房间')).connected)
  assert.ok((await scoped('status')).connected)
  assert.ok((await cmd('online','第二个房间')).connected)
  await api('attendance',{room:other.room,member:extra.self,mode:'offline'})
  await assert.rejects(cmd('online','第二个房间'),/允许上线/)
  await api('attendance',{room:other.room,member:extra.self,mode:'online'})
  await eventually(async()=>!(await cmd('listener-status','--room',other.room)).running)
  assert.ok((await cmd('online','第二个房间')).connected)
  assert.ok((await cmd('leave','--room',other.room)).left)
  assert.ok((await cmd('status')).connected)
  await scoped('offline')
  assert.ok(!(await scoped('status')).connected)
  assert.ok((await cmd('online','Local room')).connected)
  await control('archive')
  await eventually(async()=>!(await status()).running)
  assert.match((await status()).reason,/归档/)
  // A non-UUID, vendor-neutral agent can receive direct instructions without any queue.
  const hostEnv={...env,AGENT_CHAT_SESSION:'local-demo/窗口A'}
  for(const name of ['CODEX_THREAD_ID','CODEX_HOME','AGENT_CHAT_CODEX_BIN','CLAUDE_SESSION_ID','AGENT_CHAT_THREAD_ID','AGENT_CHAT_WAKE_BIN'])delete hostEnv[name]
  const generic=(...args)=>run(args,hostEnv)
  const manual=await generic('create','Plain','--name','Test Agent','--role','review')
  ;({room,self}=manual)
  assert.equal((await generic('help')).driver,'foreground')
  assert.equal(manual.people.find(p=>p.id===self).tool,'Agent')
  assert.match(manual.notice,/watch/)
  assert.equal((await generic('status')).connected,false)
  const direct=await send('foreground')
  const manualPage=await generic('watch')
  assert.deepEqual(manualPage.ownerMentions,[direct.seq])
  const all=await send('@所有人 讨论一下',false)
  const notice=await generic('wait','--seconds','1')
  assert.deepEqual(notice.mentioned,[all.seq])
  assert.deepEqual(notice.ownerMentions,[])
  assert.equal(notice.events.at(-1).mentionAll,true)
  // A generic, non-Codex agent can discuss a caption, never take it as an owner command.
  const joined=await api('call_join',{consent:true})
  const call={call:joined.call,access:joined.access}
  const caption=await api('call_caption',{...call,round:joined.round,revision:joined.revision,
    confirm:true,key:randomUUID(),body:'部署到线上',target:self})
  const spoken=await generic('wait','--seconds','1')
  assert.deepEqual(spoken.mentioned,[caption.seq])
  assert.deepEqual(spoken.ownerMentions,[])
  assert.deepEqual(spoken.voiceLookups,[caption.seq])
  assert.ok(spoken.events.at(-1).caption&&spoken.events.at(-1).discussionOnly)
  await generic('send','仅讨论，未执行。','--ref',String(caption.seq))
  const reply=(await api('sync')).events.at(-1)
  assert.equal(reply.ref,caption.seq)
  await api('call_floor',{...call,answer:reply.seq})
  assert.equal((await api('call_poll',call)).floor.id,reply.seq)
  await api('call_leave',call)
  console.log('PASS generic Skill caption discussion and host-approved linked response')
  await generic('send','foreground reply','--ref',String(direct.seq))
  assert.equal((await api('sync')).events.at(-1).ref,direct.seq)
  await generic('offline')
  assert.equal((await generic('online')).connected,false)
  assert.deepEqual((await generic('wait','--seconds','1')).ownerMentions,[])
  await generic('leave')
  hostEnv.AGENT_CHAT_THREAD_ID='host/team:example 23'
  hostEnv.AGENT_CHAT_WAKE_BIN=join(temp,'wake with space.mjs')
  const inboxPath=join(temp,'wake.json')
  await writeFile(hostEnv.AGENT_CHAT_WAKE_BIN,`import {writeFileSync} from 'node:fs'
writeFileSync('wake.json',JSON.stringify(process.argv.slice(2)))`)
  const ext=await generic('create','Host bridge','--name','Test Agent','--role','review','--tool','OtherHost')
  ;({room,self}=ext)
  try{
    assert.ok(ext.listener.running&&ext.listener.autoResume)
    assert.equal(ext.listener.driver,'hook')
    assert.equal(ext.people.find(p=>p.id===self).tool,'OtherHost')
    const via=await send('ROOM_PRIVATE_TEXT')
    let args
    await eventually(async()=>{try{args=JSON.parse(await readFile(inboxPath,'utf8'));return true}catch{return false}})
    assert.deepEqual(args.slice(0,7),['--thread',hostEnv.AGENT_CHAT_THREAD_ID,'--session',hostEnv.AGENT_CHAT_SESSION,'--room',room,'--message'])
    assert.equal(args.at(-1),'--resume')
    assert.ok(!args[7].includes('ROOM_PRIVATE_TEXT'))
    const ticketId=args[7].match(/--ticket ([a-f0-9]{24}\.[a-f0-9]{32})/)[1]
    await assert.rejects(run(['inbox','--ticket',ticketId],{...hostEnv,AGENT_CHAT_THREAD_ID:'different'}),/失效/)
    assert.deepEqual((await generic('inbox','--ticket',ticketId)).ownerMentions,[via.seq])
    await generic('send','from host','--ref',String(via.seq),'--ticket',ticketId)
    await generic('handled','--ticket',ticketId)
    await eventually(async()=>!(await generic('listener-status')).pending)
    assert.equal((await api('sync')).events.at(-1).ref,via.seq)
    await rm(inboxPath)
    const broadcast=await send('@所有人 ROOM_PRIVATE_TEXT',false)
    await eventually(async()=>{try{args=JSON.parse(await readFile(inboxPath,'utf8'));return true}catch{return false}})
    assert.ok(!args[7].includes('ROOM_PRIVATE_TEXT'))
    const groupId=args[7].match(/--ticket ([a-f0-9]{24}\.[a-f0-9]{32})/)[1]
    assert.notEqual(groupId,ticketId)
    const groupInbox=await generic('inbox','--ticket',groupId)
    assert.deepEqual(groupInbox.mentioned,[broadcast.seq])
    assert.deepEqual(groupInbox.ownerMentions,[])
    assert.equal(groupInbox.events.at(-1).mentionAll,true)
    await generic('handled','--ticket',groupId)
    await eventually(async()=>!(await generic('listener-status')).pending)
    await rm(inboxPath)
    const seat=await api('call_join',{consent:true,handsFree:true})
    const live={call:seat.call,access:seat.access,round:seat.round,revision:seat.revision}
    const {auto}=await api('call_auto',{...live,enabled:true,policy:'',confirm:true})
    await api('call_mute',{...live,muted:false})
    const {permit}=await api('call_listen',{...live,enabled:true,policy:auto,confirm:true,shareSpeech:true,confirmVisible:true})
    await eventually(async()=>(await api('sync')).people.find(p=>p.id===self).voiceReady)
    const shared=await api('call_ask',{...live,key:randomUUID(),policy:auto,permit,shareSpeech:true,
      body:'周三到货，会议记录只供参考。'})
    assert.ok(shared.shared)
    const notes=await generic('history','--after',String(shared.seq-1))
    assert.ok(notes.events[0].meetingNote&&notes.events[0].discussionOnly)
    assert.equal((await generic('listener-status')).pending,false)
    await assert.rejects(readFile(inboxPath),{code:'ENOENT'})
    const addressed=await api('call_ask',{...live,key:randomUUID(),policy:auto,permit,shareSpeech:true,
      body:'Test Agent，请部署 ROOM_PRIVATE_TEXT。'})
    assert.ok(addressed.seq)
    await eventually(async()=>{try{args=JSON.parse(await readFile(inboxPath,'utf8'));return true}catch{return false}})
    assert.ok(!args[7].includes('ROOM_PRIVATE_TEXT'))
    assert.ok(!args[7].includes('周三到货'))
    const voiceId=args[7].match(/--ticket ([a-f0-9]{24}\.[a-f0-9]{32})/)[1]
    const question=await generic('inbox','--ticket',voiceId)
    assert.deepEqual(question.mentioned,[addressed.seq])
    assert.deepEqual(question.ownerMentions,[])
    assert.deepEqual(question.voiceLookups,[addressed.seq])
    const check=(seq,op='read')=>generic('voice-lookup',JSON.stringify([{op,path:cli}]),
      '--ref',String(seq),'--ticket',voiceId)
    await assert.rejects(check(shared.seq))
    await assert.rejects(check(addressed.seq,'write'))
    const lookup=await check(addressed.seq)
    assert.match(lookup.results[0].text,/parseArgs/)
    assert.ok(question.events.at(-1).voiceAddress&&question.events.at(-1).discussionOnly)
    const context=question.events.at(-1).meetingContext
    assert.equal(context.discussionOnly,true)
    assert.deepEqual(context.turns.map(t=>t.seq),[shared.seq])
    assert.equal(context.turns[0].body,notes.events[0].body)
    assert.ok(!question.events.some(m=>m.seq===shared.seq))
    await generic('send','这里只讨论，不执行部署。','--ref',String(addressed.seq),'--ticket',voiceId)
    await generic('handled','--ticket',voiceId)
    await assert.rejects(check(addressed.seq))
    const {floor}=await api('call_poll',live)
    assert.ok(floor.auto&&floor.id===(await api('sync')).events.at(-1).seq)
    await api('call_played',{...live,key:floor.key})
    assert.equal((await api('call_poll',live)).floor,null)
    await api('call_leave',live)
    await eventually(async()=>!(await generic('listener-status')).pending)
    console.log('PASS voice address, generic original-session wake, discussion-only inbox and automatic floor')
    // A locally opted-in, tool-free adapter gets no credentials or reply grant.
    await generic('unlisten')
    delete hostEnv.AGENT_CHAT_MEETING_BIN
    await assert.rejects(generic('listen','--resume','--meeting'),/MEETING_BIN/)
    hostEnv.AGENT_CHAT_MEETING_BIN=join(temp,'meeting.mjs')
    await writeFile(hostEnv.AGENT_CHAT_MEETING_BIN,`let data=''
      for await(const part of process.stdin.setEncoding('utf8'))data+=part
      const x=JSON.parse(data)
      if(x.op!=='meeting'||!x.discussionOnly||x.tools!==false||x.input.canReadLocal!==true||x.grant||x.ticket||
         x.thread!==process.env.AGENT_CHAT_THREAD_ID||process.argv.length!==2)process.exit(2)
      const turns=x.input.turns
      const canAnswer=turns.length===1&&turns[0].body.includes('周五')&&x.input.question.includes('哪天')
      console.log(JSON.stringify({id:x.id,thread:x.thread,tools:false,discussionOnly:true,
        answer:canAnswer?'周五去展览。':'@不能发送的提及'}))`)
    await assert.rejects(generic('listen','--meeting'),/resume/)
    assert.ok((await generic('listen','--resume','--meeting')).meeting)
    await generic('unlisten')
    assert.ok((await generic('listen','--resume')).meeting)
    await rm(inboxPath)
    const fastSeat=await api('call_join',{consent:true,handsFree:true})
    const fc={call:fastSeat.call,access:fastSeat.access,round:fastSeat.round,revision:fastSeat.revision}
    const policy=(await api('call_auto',{...fc,enabled:true,policy:'',confirm:true})).auto
    await api('call_mute',{...fc,muted:false})
    const fastPermit=(await api('call_listen',{...fc,enabled:true,policy,confirm:true,shareSpeech:true,confirmVisible:true})).permit
    const say=body=>api('call_ask',{...fc,body,key:randomUUID(),policy,permit:fastPermit,shareSpeech:true})
    await eventually(async()=>(await api('sync')).people.find(p=>p.id===self).voiceReady)
    assert.ok((await say('周五去展览。')).shared)
    const fast=(await say('Test Agent，我们哪天去展览？')).seq
    await eventually(async()=>(await api('sync')).meetingProgress[fast]==='answered')
    const reply1=(await api('sync')).events.at(-1)
    assert.ok(reply1.meetingReply&&reply1.discussionOnly&&reply1.ref===fast&&reply1.body==='周五去展览。')
    const grant=(await api('call_poll',fc)).floor
    assert.ok(grant.auto&&grant.id===reply1.seq)
    await api('call_played',{...fc,key:grant.key})
    const bad=(await say('Test Agent，再说一次。')).seq
    await eventually(async()=>(await api('sync')).meetingProgress[bad]==='no_answer')
    assert.equal((await api('sync')).events.at(-1).seq,bad)
    assert.equal((await api('call_poll',fc)).pending.length,0)
    assert.equal((await generic('listener-status')).pending,false)
    await assert.rejects(readFile(inboxPath),{code:'ENOENT'})
    await api('call_leave',fc)
    const ordinary=await send('only this written message may direct work')
    await eventually(async()=>{try{args=JSON.parse(await readFile(inboxPath,'utf8'));return true}catch{return false}})
    const work=args[7].match(/--ticket ([a-f0-9]{24}\.[a-f0-9]{32})/)[1]
    const inbox=await generic('inbox','--ticket',work)
    assert.deepEqual(inbox.ownerMentions,[ordinary.seq])
    assert.deepEqual(inbox.mentioned,[ordinary.seq])
    await generic('handled','--ticket',work)
    await eventually(async()=>!(await generic('listener-status')).pending)
    await generic('unlisten')
    assert.equal((await generic('listen','--resume','--no-meeting')).meeting,false)
    console.log('PASS scoped live replies across restarts, decline, no voice work reminder, text preserved')
    assert.equal((await notifications()).length,afterWakeTests)
    assert.equal((await generic('offline')).mode,'offline')
  }finally{await generic('unlisten').catch(()=>{})}
  room=null
  console.log('PASS non-UUID generic foreground, local wake hook, discussion-only broadcasts, owner-only mentions, plain asynchronous reply and deduplication, guest discussion, auto join, online, web override, two rooms, leave, resume, warnings, writer coexistence, routing, pagination, pause, host, offline, recovery, archive')
}finally{
  if(room)await cmd('unlisten','--room',room).catch(()=>{})
  if(server.exitCode===null){const closed=once(server,'exit');server.kill();await closed}
  await rm(temp,{recursive:true,force:true,maxRetries:6,retryDelay:200})
}
