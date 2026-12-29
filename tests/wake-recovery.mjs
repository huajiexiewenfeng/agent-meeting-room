// Exercise the packaged CLI's exact adapter functions without any live credentials,
// daemon, desktop installation or messages. Windows paths are modeled on every OS.
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { win32 } from 'node:path'
import { runInNewContext } from 'node:vm'
import { EventEmitter } from 'node:events'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { randomUUID } from 'node:crypto'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const source=await readFile(new URL('../skill/agent-chat/scripts/chat.mjs',import.meta.url),'utf8')
const segment=(a,b)=>{
  const i=source.indexOf(a),j=source.indexOf(b,i+1)
  assert.ok(i>=0&&j>i)
  return source.slice(i,j)
}
const functions=segment('function storeCLI(','// Share Codex')+
  segment('async function enqueueOnce(','function wakeMessage(')
const thread=randomUUID(),ticket=randomUUID().replaceAll('-','')
const app=version=>'C:\\Program Files\\WindowsApps\\OpenAI.Codex_'+version+'_x64__2p2nqsd0c76g0'
const cli=root=>win32.join(root,'app','resources','codex.exe')
const old=cli(app('1.2.3.0')),current=cli(app('1.2.4.0'))
const move=Object.assign(Error('not found'),{code:'ENOENT'})
const message={thread,autoResume:true,session:'bound',pending:ticket,room:'direct',discussion:true}

function mock(mode='normal',pinned=false){
  const env={SystemRoot:'C:\\Windows',ProgramFiles:'C:\\Program Files',AGENT_CHAT_STORE_CLI:old,
    PATH:'C:\\untrusted\\bin',...(pinned?{AGENT_CHAT_CODEX_BIN:old}:{})}
  let lookups=0,checks=0,daemons=0,queues=[],delivered=[],resumes=0
  function execute(bin,args,opts){
    assert.ok(opts.windowsHide)
    if(bin.endsWith('powershell.exe')){
      lookups++
      assert.ok(!args.join(' ').includes(ticket)&&!args.join(' ').includes(thread))
      assert.equal(opts.shell,false)
      assert.ok(args.at(-1).includes("SignatureKind -eq 'Store'"))
      assert.ok(args.at(-1).includes("PackageFamilyName -eq 'OpenAI.Codex_2p2nqsd0c76g0'"))
      return Promise.resolve({stdout:mode==='foreign'?'C:\\Downloads\\Codex':
        mode==='duplicate'?app('1.2.4.0')+'\n'+app('1.2.5.0'):app('1.2.4.0')})
    }
    if(args[1]==='--help'){
      checks++
      assert.equal(bin,current)
      return Promise.resolve({stdout:mode==='wrong-flag'?'--thread-id --message --resume-later':'--thread --message'+(mode==='no-resume'?'':' --resume')})
    }
    queues.push({bin,args})
    const child=new EventEmitter()
    const pending=new Promise((resolve,reject)=>{
      queueMicrotask(()=>{
        const unknown=['started','timeout','error-after-queue'].includes(mode)
        if(unknown||bin===current&&mode!=='again'){
          child.pid=120
          child.emit('spawn')
          delivered.push(args)
          if(!unknown)return resolve({stdout:mode==='queued'?'queued, but could not resume':'',stderr:''})
        }
        reject(Object.assign(Error('never log '+ticket),{path:bin,syscall:'spawn '+bin,
          code:mode==='error-after-queue'?1:mode==='denied'?'EACCES':'ENOENT',killed:mode==='timeout'}))
      })
    })
    return Object.assign(pending,{child})
  }
  const ctx={cmd:'_private',env,v:{resume:false},process:{platform:'win32',cwd:()=> 'C:\\work'},
    join:win32.join,dirname:win32.dirname,isAbsolute:win32.isAbsolute,resolve:win32.resolve,delimiter:';',
    existsSync:b=>b!==old,lstat:async b=>{if(b===old&&mode!=='present')throw move;return {}},
    thread,uuid:/^[0-9a-f-]{36}$/,driver:'codex',fail:s=>{throw Error(s)},execute,
    wakeMessage:b=>{assert.equal(b.pending,ticket);return 'opaque-'+b.pending},
    codexChannel:async()=>mode==='socket'?{close(){}}:null,
    resumeQueued:async()=>{resumes++;return 'resumeUnconfirmed'},hasWriter:()=>false,
    ensureDaemon:async b=>{daemons++;assert.equal(b,current);if(mode==='daemon')throw Error('offline')}}
  const api=runInNewContext(functions+'\n;({postReminder,listenerEnv,recordDeliveryError,deliveryNotice,storeCLI,readyCLI})',ctx)
  return {api,stats:()=>({lookups,checks,daemons,queues,delivered,resumes})}
}

// A genuinely missing executable must have no PID or spawn event. Never run a real CLI.
const unavailable=join(tmpdir(),'missing-test-'+randomUUID(),'codex.exe')
const before=promisify(execFile)(unavailable,['queue','--help'],{windowsHide:true})
let started=false
before.child.once('spawn',()=>started=true)
await assert.rejects(before,e=>e.code==='ENOENT'&&e.syscall==='spawn '+unavailable&&e.path===unavailable)
assert.ok(!started&&!before.child.pid)

const normal=mock()
assert.equal(normal.api.listenerEnv(old).AGENT_CHAT_STORE_CLI,old)
assert.ok(!normal.api.listenerEnv(old).AGENT_CHAT_CODEX_BIN)
assert.ok(!normal.api.storeCLI(old.replace('2p2nqsd0c76g0','anotherPublisher')))
assert.equal(await normal.api.postReminder(message),'resumeRequested')
assert.equal(await normal.api.postReminder({...message,room:'room'}),'resumeRequested')
let s=normal.stats()
assert.equal(s.lookups,1)
assert.equal(s.checks,1)
assert.equal(s.daemons,1)
assert.deepEqual(s.queues.map(q=>q.bin),[old,current,current])
assert.equal(s.delivered.length,2)
assert.equal(s.queues[0].args.join('|'),s.queues[1].args.join('|'))
for(const args of s.delivered){
  assert.equal(args[2],thread)
  assert.equal(args[4],'opaque-'+ticket)
  assert.equal(args.at(-1),'--resume')
}
for(const [mode,issue,calls,lookups] of [
  ['pinned','executable_missing',1,0],['present','executable_missing',1,0],
  ['foreign','store_unavailable',1,1],['duplicate','store_unavailable',1,1],
  ['no-resume','queue_unsupported',1,1],['wrong-flag','queue_unsupported',1,1],['daemon','daemon_unavailable',1,1],
  ['again','executable_missing',2,1],['timeout','timeout_unknown',1,0],
  ['denied','queue_unknown',1,0],['started','queue_unknown',1,0],['error-after-queue','queue_unknown',1,0]
]){
  const t=mock(mode,mode==='pinned')
  let info={}
  await assert.rejects(t.api.postReminder(message),e=>{
    t.api.recordDeliveryError(info,e)
    return info.deliveryIssue===issue
  })
  assert.ok(!JSON.stringify(info).includes(ticket))
  assert.match(t.api.deliveryNotice(info),/提醒/)
  assert.equal(t.stats().queues.length,calls,mode)
  assert.equal(t.stats().lookups,lookups,mode)
  assert.ok(t.stats().delivered.length<=1)
}
const info={}
normal.api.recordDeliveryError(info,{wakeIssue:ticket,notStarted:true})
assert.equal(info.deliveryIssue,'delivery_unknown')
assert.equal(info.delivery,'unconfirmed')
const cold=mock()
assert.equal(await cold.api.readyCLI(true,true),current)
assert.equal(cold.stats().checks,1)
assert.equal(cold.stats().queues.length,0)
const unconfirmed=mock('queued')
assert.equal(await unconfirmed.api.postReminder(message),'resumeUnconfirmed')
assert.equal(unconfirmed.stats().delivered.length,1)
const socket=mock('socket')
assert.equal(await socket.api.postReminder(message),'resumeUnconfirmed')
assert.equal(socket.stats().resumes,1)
assert.equal(socket.stats().delivered.length,1)
assert.ok(!socket.stats().delivered[0].includes('--resume'))
const q=mock('no-resume')
assert.equal(await q.api.postReminder({...message,autoResume:false}),'queueOnly')
assert.equal(q.stats().daemons,0)
console.log('PASS Windows Store wake recovery, original identity, explicit pin, redaction and at-most-once enqueue')
