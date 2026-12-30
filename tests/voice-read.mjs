// No live session, repository, model, credentials or network.
import {test} from 'node:test'
import {strict as assert} from 'node:assert'
import {runInNewContext} from 'node:vm'
import {constants as fsFlags,existsSync} from 'node:fs'
import {mkdtemp,mkdir,writeFile,readFile,rm,realpath,lstat,open,opendir,symlink,link,stat} from 'node:fs/promises'
import {basename,dirname,isAbsolute,delimiter,join,parse,resolve,relative,sep} from 'node:path'
import {tmpdir} from 'node:os'
import {execFile} from 'node:child_process'
import {promisify} from 'node:util'
import {randomUUID} from 'node:crypto'
const execute=promisify(execFile)
const source=await readFile(new URL('../skill/agent-chat/scripts/chat.mjs',import.meta.url),'utf8')
const part=(from,to)=>source.slice(source.indexOf(from),source.indexOf(to,source.indexOf(from)+1))
const code=part('// Local voice evidence','function spokenTurn(')+part('function spokenTurn(','async function nativeAudio(')+
  part('const meetingError=','async function listenLoop(')
function adapters(custom={}){
  return runInNewContext(code+';({voiceEvidence,voiceDialogue,desktopAudio,sampleMeeting,meetingInput})',{
    fsFlags,existsSync,lstat,realpath,open,opendir,basename,dirname,isAbsolute,delimiter,join,parse,resolve,relative,sep,
    Buffer,TextDecoder,execute,env:process.env,process,randomUUID,hash:()=>'route',thread:'original',session:'test',
    dir:join(tmpdir(),'no-agent-data','site'),delay:async()=>{},...custom
  })
}
async function fixture(t){
  const root=await realpath(await mkdtemp(join(tmpdir(),'voice-check-')))
  t.after(()=>rm(root,{recursive:true,force:true}))
  const cwd=join(root,'work')
  await mkdir(join(cwd,'src'),{recursive:true})
  await writeFile(join(cwd,'src','cost.js'),'// test\nexport const freeShippingLimit = 37\n')
  await writeFile(join(root,'another.md'),'第二个仓库的验收标准是四件。')
  return {root,cwd}
}
test('read a file by line, find a symbol and inspect a document outside the current project',async t=>{
  const {root,cwd}=await fixture(t)
  const {voiceEvidence}=adapters()
  const lookup=async q=>JSON.stringify(await voiceEvidence(cwd,[q]))
  assert.match(await lookup({op:'list',path:'.'}),/src/)
  assert.match(await lookup({op:'search',term:'freeShippingLimit'}),/cost.js/)
  assert.match(await lookup({op:'read',path:'src/cost.js',line:2}),/freeShippingLimit = 37/)
  assert.match(await lookup({op:'read',path:join(root,'another.md')}),/四件/)
  assert.doesNotMatch(await lookup({op:'read',path:join(root,'another.md')}),/voice-check-/)
})
test('no commands, credential material, links, devices, unrestricted recursion or writes',async t=>{
  const {root,cwd}=await fixture(t)
  const {voiceEvidence}=adapters({execute:async()=>assert.fail('unexpected command')})
  for(const name of ['.env.local','id_ed25519','auth.json','prod.key','credentials.json','.npmrc']){
    await writeFile(join(cwd,name),'EXCLUDED')
  }
  await writeFile(join(cwd,'code.txt'),'ok\npassword=EXCLUDED\nAuthorization: Bearer EXCLUDED\nOK')
  await writeFile(join(cwd,'binary.bin'),'\0EXCLUDED')
  await mkdir(join(root,'other'))
  await writeFile(join(root,'other','record.txt'),'EXCLUDED')
  await symlink(join(root,'other'),join(cwd,'shortcut'),'junction')
  await link(join(cwd,'auth.json'),join(cwd,'copy.txt'))
  for(const path of ['.env.local','id_ed25519','auth.json','prod.key','credentials.json','.npmrc',
    'code.txt','binary.bin','shortcut/record.txt','copy.txt','/dev/null','//remote/share/test','thing:stream']){
    const data=await voiceEvidence(cwd,[{op:'read',path}])
    assert.doesNotMatch(JSON.stringify(data),/EXCLUDED|voice-check-/)
  }
  assert.doesNotMatch(JSON.stringify(await voiceEvidence(cwd,[{op:'search',term:'EXCLUDED'}])),/EXCLUDED/)
  for(const bad of [{op:'run',path:'test'},{op:'write',path:'a'},{op:'git',args:['push']},{op:'search',term:''},
    {op:'read',path:'src/cost.js',line:-1},{op:'list',path:'.',shell:'x'}]){
    await assert.rejects(voiceEvidence(cwd,[bad]))
  }
  await assert.rejects(voiceEvidence(cwd,Array(10).fill({op:'list'})))
  assert.equal((await readFile(join(cwd,'src/cost.js'),'utf8')).trim(),'// test\nexport const freeShippingLimit = 37')
})
test('incomplete lines, protected and sensitive contents never turn into a complete answer',async t=>{
  const {cwd}=await fixture(t)
  const {voiceEvidence}=adapters()
  await writeFile(join(cwd,'big.txt'),'z'.repeat(1200))
  await writeFile(join(cwd,'guarded.txt'),'%ABC-Header-placeholder')
  await writeFile(join(cwd,'mixed.txt'),'-----BEGIN EXAMPLE PRIVATE KEY-----\nNEVER_RETURN_THIS\n-----END EXAMPLE PRIVATE KEY-----')
  const [big,guarded,mixed]=await voiceEvidence(cwd,['big.txt','guarded.txt','mixed.txt'].map(path=>({op:'read',path})))
  assert.ok(big.partial&&big.text.length<1000)
  assert.ok(guarded.unavailable&&guarded.reason.includes('受保护'))
  assert.ok(mixed.unavailable)
  assert.doesNotMatch(JSON.stringify(await voiceEvidence(cwd,[{op:'search',term:'NEVER_RETURN_THIS'}])),/NEVER_RETURN_THIS/)
})
test('simple questions take one round, lookups can search then read, no stale requests or raw room dumps',async t=>{
  const {cwd}=await fixture(t)
  const {voiceDialogue}=adapters()
  let calls=0,checks=0
  const verify=async()=>{checks++}
  const question='What is the threshold?'
  assert.equal(await voiceDialogue(cwd,question,async()=>{calls++;return 'Hello'},verify),'Hello')
  assert.equal(calls,1);assert.equal(checks,0)
  const seen=[]
  const request=(prompt,query)=>{
    const id=prompt.match(/"voiceRead":"([a-f0-9-]+)"/)?.[1]
    assert.ok(id&&!seen.includes(id))
    seen.push(id)
    return JSON.stringify({voiceRead:id,queries:[query]})
  }
  const ask=async prompt=>{
    if(!seen.length)return request(prompt,{op:'search',term:'freeShippingLimit'})
    assert.ok(prompt.includes('cost.js'))
    if(seen.length===1)return request(prompt,{op:'read',path:'src/cost.js'})
    assert.ok(prompt.includes('freeShippingLimit = 37'))
    return 'It is 37.'
  }
  assert.equal(await voiceDialogue(cwd,question,ask,verify,true),'It is 37.')
  assert.equal(checks,4)
  await assert.rejects(voiceDialogue(cwd,question,async(p,first)=>first?
    request(p,{op:'read',path:'src/cost.js'}):'export const freeShippingLimit = 37',verify,true))
  await assert.rejects(voiceDialogue(cwd,question,async()=>JSON.stringify({voiceRead:seen[0],queries:[{op:'git'}]}),verify))
})
test('status reports local changes and the cached upstream without fetching or refreshing the index',async t=>{
  const {cwd,root}=await fixture(t)
  const git=(...args)=>execute('git',args,{cwd,env:{...process.env,GIT_CONFIG_NOSYSTEM:'1',GIT_CONFIG_GLOBAL:join(root,'empty')},windowsHide:true})
  await git('init','-b','main')
  const commit=()=>git('-c','user.name=Test','-c','user.email=test@example.invalid','commit','-am','first')
  await git('add','src/cost.js')
  await commit()
  await git('remote','add','origin','https://example.invalid/repo')
  await git('update-ref','refs/remotes/origin/main','HEAD')
  await git('branch','--set-upstream-to=origin/main','main')
  await writeFile(join(cwd,'src','cost.js'),'const limit=39\n')
  await commit()
  await writeFile(join(cwd,'src','cost.js'),'const limit=400\n')
  const index=join(cwd,'.git','index'),mtime=(await stat(index)).mtimeMs
  let commands=[]
  const {voiceEvidence}=adapters({execute:async(file,args,opts)=>{
    assert.ok(isAbsolute(file))
    assert.equal(opts.shell,false)
    assert.ok(args.includes('config')||args.includes('status'))
    commands.push(args)
    return execute(file,args,opts)
  }})
  const result=JSON.stringify(await voiceEvidence(cwd,[{op:'git'}]))
  assert.match(result,/origin\/main/)
  assert.match(result,/\+1 -0/)
  assert.match(result,/src\/cost.js/)
  assert.doesNotMatch(result,/https?:|voice-check-/)
  assert.equal((await stat(index)).mtimeMs,mtime)
  await git('config','filter.sample.clean','invalid')
  commands=[]
  const blocked=JSON.stringify(await voiceEvidence(cwd,[{op:'git'}]))
  assert.doesNotMatch(blocked,/src\/cost.js/)
  assert.ok(commands.every(args=>!args.includes('status')))
})

function original(cwd,{writer=false,drift=false,tool=false,wrong=false}={}){
  const info={id:'original',model:'example',modelProvider:'test',cwd,status:{type:writer?'notLoaded':'idle'}}
  const sent=[],turns=[{id:'initial',status:'completed'}],rows=new Map(),samples=[],packets=[]
  function reply(prompt,index){
    const marker=prompt.match(/"voiceRead":"([a-f0-9-]+)"/)?.[1]
    if(index===1){
      assert.ok(marker,'owner voice has a read protocol')
      return JSON.stringify({voiceRead:wrong?'mismatched':marker,queries:[{op:'read',path:'src/cost.js'}]})
    }
    assert.equal(index,2)
    assert.match(prompt,/freeShippingLimit = 37/)
    return '本地代码里的门槛是三十七。'
  }
  const con={close(){},async receive(){return packets.shift()},async call(method,p){
    if(method!=='model/list')assert.equal(p.threadId,'original')
    if(method==='thread/read')return {thread:drift&&sent.length?{...info,model:'changed'}:info}
    if(method==='thread/resume')throw Error('audio_existing_writer')
    if(method==='model/list')return {data:[{model:'example',inputModalities:['audio']}]}
    if(method==='thread/queue/list')return {data:[]}
    if(method==='thread/turns/list')return {data:turns.slice(0,p.limit)}
    if(method==='thread/items/list')return {data:rows.get(p.turnId).slice(0,p.limit)}
    if(method==='thread/sample'){
      samples.push(p.prompt)
      assert.equal(p.expectedTurnId,'initial')
      assert.equal(p.disableMcp,true)
      assert.doesNotMatch(p.prompt,/fake-grant/)
      return {responseId:randomUUID(),sourceTurnId:'initial',text:reply(p.prompt,samples.length)}
    }
    assert.equal(method,'thread/queue/add')
    sent.push(p.input)
    assert.equal(p.input[0].type,'text')
    const text=reply(p.input[0].text,sent.length)
    const turn={id:randomUUID(),status:'completed'}
    turns.unshift(turn)
    const events=[{type:'userMessage',clientId:p.clientUserMessageId},
      ...(tool?[{type:'commandExecution'}]:[]),{type:'agentMessage',phase:'final_answer',text}]
      .map(item=>({turnId:turn.id,item,threadId:'original'}))
    rows.set(turn.id,events)
    for(const params of events)packets.push({method:'item/completed',params})
    packets.push({method:'turn/completed',params:{threadId:'original',turn}})
    return {queuedSubmission:{clientUserMessageId:p.clientUserMessageId}}
  }}
  if(!writer){
    const call=con.call
    con.call=async(method,p)=>method==='thread/resume'?{thread:info,model:info.model,modelProvider:info.modelProvider}:call(method,p)
  }
  return {con,sent,samples}
}
const job={audio:'UklGRg==',audioRoute:'route',canReadLocal:true,mine:true,discussionOnly:true,continuous:true,voice:true,lane:'voice'}
test('raw voice keeps the original, sends audio once and uses only a text follow-up for the lookup',async t=>{
  const {cwd}=await fixture(t)
  for(const writer of [false,true]){
    const {con,sent}=original(cwd,{writer})
    const a=adapters({audioControl:async()=>con})
    let checks=0
    const result=await a.desktopAudio({...job,checkRead:async()=>{checks++}},new AbortController().signal)
    assert.equal(result,'本地代码里的门槛是三十七。')
    assert.equal(sent.length,2)
    assert.equal(sent.flat().filter(i=>i.type==='audio').length,1)
    assert.ok(checks>=2)
  }
})
test('no lookup or answer from an uncorrelated request, changed identity, expired question or tool turn',async t=>{
  const {cwd}=await fixture(t)
  for(const fault of ['drift','wrong','revoked','tool']){
    const {con,sent}=original(cwd,{writer:true,[fault]:true})
    const a=adapters({audioControl:async()=>con})
    const checkRead=async()=>{if(fault==='revoked')throw Error('expired')}
    await assert.rejects(a.desktopAudio({...job,checkRead},new AbortController().signal))
    assert.equal(sent.length,1)
  }
})
test('a new original turn or queued work prevents evidence from entering an unrelated conversation',async t=>{
  const {cwd}=await fixture(t)
  for(const writer of [false,true]){
    const {con,sent,samples}=original(cwd,{writer})
    const call=con.call
    let moved=false
    con.call=async(method,...args)=>{
      if(moved&&method==='thread/turns/list'&&!writer)return {data:[{id:'later',status:'completed'}]}
      if(moved&&method==='thread/queue/list'&&writer)return {data:[{id:'other'}]}
      return call(method,...args)
    }
    const input={name:'a',turns:[],question:'check the project',canReadLocal:true}
    const a=adapters()
    await assert.rejects(a.sampleMeeting(con,input,{},true,new AbortController().signal,async()=>{
      if(sent.length||samples.length)moved=true
    }))
    assert.equal(sent.length+samples.length,1)
  }
})
test('only owner questions may look up facts in the original meeting context, never the room-only fallback',async t=>{
  const {cwd}=await fixture(t)
  const me={room:'example',self:7}
  const x={...me,canReadLocal:true,ref:12,grant:'fake-grant',name:'A',discussionOnly:true,
    question:'请核对本地代码，门槛是多少？',meetingContext:{discussionOnly:true,turns:[]}}
  const a=adapters()
  assert.ok(!a.meetingInput({...x,canReadLocal:'true'},me).canReadLocal)
  for(const writer of [false,true]){
    let checks=0
    const {con,sent,samples}=original(cwd,{writer})
    const stats={startedAt:Date.now()}
    const result=await a.sampleMeeting(con,a.meetingInput(x,me),stats,true,new AbortController().signal,async()=>{checks++})
    assert.equal(result,'本地代码里的门槛是三十七。')
    assert.ok(!stats.roomOnly&&checks>=2)
    assert.equal(samples.length,writer?0:2)
    assert.equal(sent.length,writer?2:0)
    assert.doesNotMatch(JSON.stringify(sent),/fake-grant/)
  }
})
