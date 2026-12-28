// Local loopback only. The hook stands in for an arbitrary client's original session.
import assert from 'node:assert/strict'
import {execFile,spawn} from 'node:child_process'
import {promisify} from 'node:util'
import {once} from 'node:events'
import {fileURLToPath} from 'node:url'
import {mkdtemp,writeFile,readFile,rm} from 'node:fs/promises'
import {tmpdir} from 'node:os'
import {join} from 'node:path'
import {createHash,randomUUID} from 'node:crypto'
import {setTimeout as sleep} from 'node:timers/promises'

const temp=await mkdtemp(join(tmpdir(),'chat-update-'))
const root=fileURLToPath(new URL('../',import.meta.url))
const server=spawn(process.env.PYTHON||'python',['-B','-u',join(root,'server.py'),'--db',join(temp,'test.db'),'--port','0'],
  {cwd:temp,windowsHide:true,stdio:['ignore','pipe','inherit']})
const started=once(server.stdout,'data')
const cli=join(temp,'chat.mjs'),log=join(temp,'wakes'),hook=join(temp,'hook.mjs'),config=join(temp,'model.json')
const env={...process.env,AGENT_CHAT_HOME:temp,AGENT_CHAT_WAKE_BIN:hook,AGENT_CHAT_THREAD_ID:randomUUID()}
const exec=promisify(execFile)
const run=async(session,...args)=>JSON.parse((await exec(process.execPath,[cli,...args,'--session',session],
  {cwd:temp,windowsHide:true,env,timeout:20000})).stdout)
let cookie=''
async function api(op,data={}){
  const url=env.AGENT_CHAT_URL
  const r=await fetch(url+'api',{method:'POST',headers:{Origin:new URL(url).origin,'X-Agent-Chat':'1',
    'Content-Type':'application/json',...(cookie?{cookie}:{})},body:JSON.stringify({op,...data})})
  if(r.headers.has('set-cookie'))cookie=r.headers.get('set-cookie').split(';')[0]
  const obj=await r.json()
  assert.ok(r.ok,op+' '+obj.error)
  return obj
}
const wakes=async()=> (await readFile(log,'utf8')).trim().split('\n').filter(Boolean).map(row=>JSON.parse(row))
async function waitFor(fn){
  const end=Date.now()+16000
  do{if(await fn())return;await sleep(200)}while(Date.now()<end)
  throw Error('Update handshake timed out')
}
try{
  const url=env.AGENT_CHAT_URL=String((await started)[0]).trim().split(' ').at(-1)
  assert.ok(url.startsWith('http://127.0.0.1:'))
  const current=await readFile(join(root,'skill','agent-chat','scripts','chat.mjs'),'utf8')
  const old=current.replace(/const VERSION='[^']+'/,"const VERSION='1.9.9'")
  const {skill}=await (await fetch(url+'health')).json()
  assert.equal(createHash('sha256').update(new Uint8Array(await (await fetch(url+'agent-chat.zip')).arrayBuffer())).digest('hex'),skill.sha256)
  await writeFile(log,'')
  await writeFile(hook,"import fs from 'node:fs';fs.appendFileSync("+JSON.stringify(log)+",JSON.stringify(process.argv.slice(2))+'\\n')")
  await writeFile(config,JSON.stringify({endpoint:'http://127.0.0.1:1/v1/responses',model:'unused'}))
  await writeFile(cli,old)
  await api('register',{login:'test-owner',nick:'Owner',password:randomUUID()})
  const login=await run('private','login','--account','test-owner')
  await api('approve',{code:login.code,allow:true})
  await run('private','login','--finish')
  for(const session of ['private','group']){
    await writeFile(cli,old)
    const cmd=(...args)=>run(session,...args)
    const dm=session==='private'
    const start=()=>dm?cmd('dm-start','--resume','--config',config):cmd('listen','--resume')
    const stop=()=>cmd(dm?'dm-stop':'unlisten')
    const room=dm?null:(await cmd('create','Test room','--name',session,'--role','test','--no-listen')).room
    if(dm)await cmd('dm-start','--resume','--config',config,'--name',session,'--role','test')
    else await start()
    const bot=(await api('directory')).bots.find(b=>b.name===session).id
    const info=async()=> (await api('directory')).clients[bot]
    await waitFor(async()=> (await info())?.status==='available')
    const count=dm?0:1
    assert.equal((await wakes()).length,count)
    for(let i=0;i<2;i++)await api('skill_update',{bot,package:skill.sha256,body:'NOT_A_COMMAND'})
    await waitFor(async()=> (await wakes()).length===count+1)
    const args=(await wakes()).at(-1)
    assert.equal(args[args.indexOf('--thread')+1],env.AGENT_CHAT_THREAD_ID)
    assert.equal(args[args.indexOf('--session')+1],session)
    assert.ok(args.includes('--resume')&&!args.join(' ').includes('NOT_A_COMMAND'))
    const ticket=args.join(' ').match(/skill-inbox --ticket ([a-f0-9]{48})/)[1]
    await assert.rejects(run('wrong-session','skill-inbox','--ticket',ticket))
    const request=await cmd('skill-inbox','--ticket',ticket)
    assert.equal(request.owner,true)
    assert.equal(request.package,url+'agent-chat.zip')
    assert.equal(request.sha256,skill.sha256)
    assert.equal(request.version,skill.version)
    await assert.rejects(cmd('skill-inbox','--ticket',ticket))
    assert.equal((await info()).pending,'received')
    assert.equal((await api('dm_read',{bot})).events.length,0)
    if(room)assert.ok(!(await api('sync',{room})).events.some(m=>m.kind==='message'))
    // Simulate approved local replacement, preserving the original slot and device.
    await writeFile(cli,current)
    assert.equal((await cmd(dm?'dm-status':'listener-status')).version,'1.9.9')
    await stop()
    await start()
    await waitFor(async()=> (await info())?.status==='current')
    assert.equal((await info()).version,skill.version)
    assert.equal((await wakes()).length,count+1)
    await stop()
  }
  console.log('PASS owner-only update: private + room, one wake each, session checks, live version confirmation')
}finally{
  await run('private','dm-stop').catch(()=>{})
  await run('group','unlisten').catch(()=>{})
  server.kill()
  if(server.exitCode===null&&server.signalCode===null)await once(server,'exit').catch(()=>{})
  await rm(temp,{recursive:true,force:true,maxRetries:4,retryDelay:300})
}
