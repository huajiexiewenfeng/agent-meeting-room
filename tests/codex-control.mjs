// Local fixture for the Unix socket used by the optional Codex adapter.
// No credentials, real daemon, or model calls. Only the CLI receives tickets.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { once } from 'node:events'
import { chmod, mkdir, mkdtemp, rm, symlink } from 'node:fs/promises'
import { createServer } from 'node:http'
import { join } from 'node:path'

export async function checkCodexWake({env,cmd,send,notifications,ticket,status,eventually,during,settled}){
  if(!process.getuid)return
  const threadId=env.CODEX_THREAD_ID
  const control=join(env.CODEX_HOME,'app-server-control','app-server-control.sock')
  // Keep the socket below macOS's path length limit, like Codex's own symlink.
  const dir=await mkdtemp('/tmp/chat-uds-'),path=join(dir,'control')
  const server=createServer()
  let mode,methods=[],connections=0
  server.on('upgrade',(req,socket)=>{
    connections++
    if(mode==='legacy'){socket.end('HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n');return}
    const accept=createHash('sha1').update(req.headers['sec-websocket-key']+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest('base64')
    socket.write('HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: '+accept+'\r\n\r\n')
    const frame=(op,buf)=>Buffer.concat([Buffer.from([op,buf.length]),buf])
    function reply(result){
      const buf=Buffer.from(JSON.stringify(result))
      assert.ok(buf.length<240)
      // Split the data message around a ping and send both in a single write.
      socket.write(Buffer.concat([frame(1,buf.subarray(0,100)),frame(137,Buffer.from('ping')),frame(128,buf.subarray(100))]))
    }
    let pending=Buffer.alloc(0)
    socket.on('error',e=>{if(e.code!=='ECONNRESET')throw e})
    socket.on('data',part=>{
      pending=Buffer.concat([pending,part])
      while(pending.length>=8){
        const op=pending[0]&15
        assert.ok(pending[1]&128)
        const short=pending[1]&127,offset=short===126?4:2,n=short===126?pending.readUInt16BE(2):short
        if(pending.length<offset+4+n)return
        const mask=pending.subarray(offset,offset+4),data=pending.subarray(offset+4,offset+4+n)
        pending=pending.subarray(offset+4+n)
        for(let i=0;i<n;i++)data[i]^=mask[i%4]
        if(op===8){socket.end();return}
        if(op===10){assert.equal(data.toString(),'ping');continue}
        assert.equal(op,1)
        assert.doesNotMatch(data.toString(),/--ticket|ROOM_PRIVATE_TEXT/)
        const {id,method,params}=JSON.parse(data)
        methods.push(method)
        if(method==='initialize')reply({id,result:{}})
        else if(method==='initialized')continue
        else if(method==='thread/read'){
          assert.deepEqual(params,{threadId,includeTurns:false})
          const type=['idle','active'].includes(mode)?mode:'notLoaded'
          reply({id,result:{thread:{id:mode==='wrong'?'other':threadId,status:{type}}}})
        }else{
          assert.equal(method,'thread/resume')
          assert.deepEqual(params,{threadId,excludeTurns:true,config:{thread_unload_delay_secs:2}})
          if(mode==='drop'){socket.destroy();return}
          if(mode==='oversize'){
            // Reject a large payload from its header alone, without buffering the body.
            socket.write(Buffer.from([129,127,0,0,0,0,1,0,0,0]))
            return
          }
          if(mode==='busy')reply({id,error:{code:-32600,message:'already has an active writer'}})
          else reply({id,result:{thread:{id:threadId}}})
        }
      }
    })
  })
  try{
    await mkdir(join(env.CODEX_HOME,'app-server-control'),{recursive:true})
    server.listen(path)
    await once(server,'listening')
    await chmod(path,0o600)
    await symlink(path,control)
    let count=(await notifications()).length
    await cmd('listen','--resume')
    for(const [scenario,expected,resume] of [
      ['cold','resumeRequested',true],['idle','existingWriter',false],['active','existingWriter',false],
      ['busy','existingWriter',true],['wrong','resumeUnconfirmed',false],['drop','resumeUnconfirmed',true],
      ['oversize','resumeUnconfirmed',true],['legacy','resumeRequested',false],['queueOnly','queueOnly',false]
    ]){
      mode=scenario
      methods=[]
      const before=connections
      if(mode==='queueOnly'){await cmd('unlisten');await cmd('listen')}
      const original=await send('@所有人 ROOM_PRIVATE_TEXT',false)
      const key=await ticket(++count,mode==='legacy')
      await eventually(async()=>(await status()).delivery===expected)
      assert.equal(connections-before,mode==='queueOnly'?0:1)
      assert.deepEqual(methods,['queueOnly','legacy'].includes(mode)?[]:
        ['initialize','initialized','thread/read',...(resume?['thread/resume']:[])])
      const page=await during(key,'inbox')
      assert.deepEqual(page.mentioned,[original.seq])
      assert.deepEqual(page.ownerMentions,[])
      await during(key,'handled')
      await settled()
      assert.equal((await notifications()).length,count)
    }
    console.log('PASS Codex scoped wake, existing writer, disconnect, mismatched identity, CLI fallback and queue only')
  }finally{
    await cmd('unlisten').catch(()=>{})
    server.close()
    await rm(control,{force:true})
    await rm(dir,{recursive:true,force:true})
  }
}
