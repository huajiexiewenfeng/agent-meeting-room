// Small trusted-room WebRTC mesh. No third-party STUN, TURN, transcription or TTS.
window.voiceCall=(()=>{
  let active=null,joining=null
  const phone=`<svg aria-hidden="true" width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"><path d="M6 3H4a2 2 0 0 0-2 2c1 9 8 16 17 17a2 2 0 0 0 2-2v-3a2 2 0 0 0-1-2l-4-1-2 2a16 16 0 0 1-6-6l2-2-1-4a2 2 0 0 0-3-1Z"/></svg>`
  const tool=(action,label,cl='')=>`<button type="button" data-call="${action}" class="callTool ${cl}">${label}</button>`
  const alive=s=>active===s&&s.room===room
  const params=s=>({room:s.room,access:s.access,call:s.call})
  const send=(s,op,more={})=>api('call_'+op,{...params(s),...more})
  const memberName=id=>choose(id)?.name||'成员 '+id
  function header(){
    const count=active?.members.length||data.callCount
    const title=active?'语音通话中':count?'加入语音通话':'语音通话'
    return `<button class="btn callButton ${count?'inCall':''}" type="button" title="${title}" aria-label="${title}" data-call="open">${phone}<span>${count?count+' 人通话':'语音'}</span></button>`
  }
  function updateHeader(){
    const btn=$('.callButton')
    if(btn&&data)btn.outerHTML=header()
  }
  function preview(){
    if(active)return
    if(!window.isSecureContext||!window.RTCPeerConnection)return toast('语音通话需要 HTTPS 或 localhost 及支持 WebRTC 的浏览器')
    if(voiceUI.recording)return toast('请先完成或取消语音录制')
    dialog('加入语音通话',`<p>${esc(data.room.title)} · 最多 4 位真人同时通话，AI 不占名额。</p>
     <p>加入后先听，点「开麦」才会使用麦克风。浏览器之间直连，可能向参会者显示网络地址，建议仅在可信网络中使用。</p>
     <p>通话不保存原音。你可以手动转写并确认发布，或在主持人开启 AI 自动发言后，自愿开启语音点名。${data.room.discussion?'独自通话时可以开麦后选择一位 AI 免点名对话。':''}只有主动选择转写或语音问答，自己的声音才会送到本服务器转写。</p>
     <p>自动发言期间开麦会报告是否正在说话。点名问题全房间可见，AI 回答可在通话中播放，任何人都能打断。建议佩戴耳机。</p>`,
     btn('取消','close')+tool('join','静音加入','primary'))
  }
  async function join(){
    if(active||joining||!room||data.room.archived)return
    const attempt=joining={room}
    dismiss()
    voiceUI.stopPlayer()
    try{
      const x=await api('call_join',{room,consent:true,handsFree:true})
      if(joining!==attempt||room!==attempt.room){
        send({...x,room:attempt.room},'leave').catch(()=>{})
        return
      }
      const s=active={...x,room,self:data.self,links:new Map(),controller:new AbortController(),muted:true,
                      floor:null,caption:null,stage:'',retries:0,last:Date.now(),mic:null,loading:false,
                      armed:'',serial:0,cooldown:0,turns:[],working:null}
      try{
        renew(s)
        sync(s,x)
        poll(s)
      }catch(err){leave();throw err}
    }finally{if(joining===attempt)joining=null}
  }
  function discard(s,link){
    if(!link)return
    clearTimeout(link.timer)
    link.pc.ontrack=link.pc.onconnectionstatechange=null
    link.pc.close();link.audio.pause();link.audio.srcObject=null;link.audio.remove()
    s.links.delete(link.id)
  }
  function leave(){
    joining=null
    const s=active
    if(!s)return
    active=null
    clearTimeout(s.expiry)
    s.controller.abort()
    s.transcription?.abort()
    closeMic(s)
    if(s.floor)voiceUI.stopPlayer()
    for(const link of s.links.values())discard(s,link)
    if($('#callBar'))$('#callBar').replaceChildren()
    if(data&&room===s.room)data.callCount=Math.max(0,s.members.length-1)
    updateHeader()
    fetch(base+'api',{method:'POST',credentials:'same-origin',keepalive:true,
      headers:{'Content-Type':'application/json','X-Agent-Chat':'1'},body:JSON.stringify({op:'call_leave',...params(s)})}).catch(()=>{})
  }
  window.addEventListener('pagehide',leave)
  // A peer connection can keep sending audio after HTTP has stalled. Do not
  // wait for a rejected fetch or for the remote peer to notice an expired seat.
  function lost(s){
    if(!alive(s))return
    leave()
    toast('语音通话已断开，麦克风已关闭')
  }
  function renew(s){
    clearTimeout(s.expiry)
    s.last=Date.now()
    s.expiry=setTimeout(()=>lost(s),12000)
  }
  window.addEventListener('offline',()=>{if(active)lost(active)})
  async function poll(s){
    while(alive(s)){
      try{
        const x=await api('call_poll',{...params(s),rev:s.rev},s.controller.signal)
        if(!alive(s))return
        const restored=s.retries>0
        if(Date.now()-s.last>12000)return lost(s)
        renew(s);s.retries=0
        if(restored&&x.members.some(m=>m.id===s.self&&!m.muted)){
          await send(s,'mute',{muted:true})
          if(!alive(s))return
        }
        if(x.rev>s.rev||restored)sync(s,x)
      }catch(err){
        if(!alive(s))return
        s.retries++
        if(s.retries>3||Date.now()-s.last>12000||/已断开|已结束|归档|请先|无权/.test(err.message)){
          return lost(s)
        }
        closeMic(s);status(s)
        await new Promise(resolve=>setTimeout(resolve,800))
      }
    }
  }
  function sync(s,x){
    if(!alive(s)||x.rev<s.rev)return
    if(s.solo!==x.solo&&$('#confirmFocus')){
      dismiss();toast('通话成员已变化，请重新选择')
    }
    if(s.auto!==x.auto||s.permit!==x.permit){
      const wasFocused=s.focus&&s.armed&&s.armed===s.permit&&s.mic&&!s.retries
      disarm(s)
      s.auto=x.auto;s.permit=x.permit
      if(wasFocused&&!x.focus&&x.permit&&x.auto){
        s.armed=x.permit
        s.cooldown=performance.now()+900
        s.hint='已退回点名，请先说 AI 名字'
        toast('另一位成员已加入通话，免点名已关闭')
      }else if(wasFocused&&!x.focus)toast('免点名已停止，未发送的语音已丢弃')
    }
    s.focus=x.focus||0;s.solo=x.solo
    s.handsFree=x.handsFree
    s.pending=x.pending||[];s.queue=x.queue||[]
    s.members=x.members;s.rev=x.rev;s.host=x.host;s.round=x.round;s.revision=x.revision;s.first=x.first
    for(const link of s.links.values()){
      if(!x.members.some(m=>m.id===link.id&&m.epoch===link.epoch))discard(s,link)
    }
    for(const m of x.members){
      if(m.id===s.self)continue
      const link=s.links.get(m.id)||connect(s,m)
      const signal=x.signals.find(sig=>sig.id===m.id&&sig.epoch===m.epoch)
      if(signal&&signal.key!==link.seen){
        link.seen=signal.key
        link.task=link.task.then(()=>receive(s,link,signal)).catch(()=>retry(s,link))
      }
    }
    if(s.floor?.key!==x.floor?.key){
      // Keep a local interrupter's first syllables only when they had opted
      // in to addressed questions. Other mics discard the tail of the speaker.
      const continuing=s.auto&&s.floor?.byVoice&&!x.floor
      if(s.floor){voiceUI.stopPlayer();s.cooldown=continuing?0:performance.now()+500}
      if(s.focus&&s.floor&&!x.floor)s.hint='可以继续提问，停顿后自动发送'
      if(!continuing)s.mic?.gate.reset()
      s.floor=x.floor
      if(s.floor)broadcast(s,s.floor)
    }
    status(s)
  }
  function live(s,link){return alive(s)&&s.links.get(link.id)===link}
  function connect(s,m){
    const pc=new RTCPeerConnection({iceServers:[]})
    const audio=new Audio()
    audio.autoplay=true;audio.hidden=true
    document.body.appendChild(audio)
    const link={id:m.id,epoch:m.epoch,pc,audio,task:Promise.resolve(),tries:0}
    s.links.set(m.id,link)
    pc.ontrack=e=>{
      if(!live(s,link)||e.track.kind!=='audio')return
      audio.srcObject=new MediaStream([e.track])
      audio.play().catch(()=>{if(live(s,link)){link.blocked=true;status(s)}})
    }
    pc.onconnectionstatechange=()=>{
      if(!live(s,link))return
      if(pc.connectionState==='connected'){clearTimeout(link.timer);link.timer=null;link.tries=0;link.error=false}
      if(pc.connectionState==='failed'||pc.connectionState==='disconnected')retry(s,link)
      status(s)
    }
    if(s.self<m.id){
      link.transceiver=pc.addTransceiver('audio',{direction:'sendrecv'})
      link.task=negotiate(s,link).catch(()=>retry(s,link))
    }
    return link
  }
  // Only the smaller member id originates offers. A fresh join gets a fresh epoch.
  function retry(s,link){
    if(!live(s,link)||link.pc.connectionState==='closed')return
    link.error=true;status(s)
    if(s.self>link.id||link.tries>=3||link.timer)return
    link.timer=setTimeout(()=>{
      link.timer=null
      if(!live(s,link)||link.pc.connectionState==='connected')return
      link.tries++
      link.task=link.task.then(()=>negotiate(s,link,true)).catch(()=>retry(s,link))
    },2200)
  }
  async function gathered(pc){
    if(pc.iceGatheringState==='complete')return
    await new Promise(resolve=>{
      const done=()=>{clearTimeout(timer);pc.removeEventListener('icegatheringstatechange',changed);resolve()}
      const changed=()=>{if(pc.iceGatheringState==='complete')done()}
      const timer=setTimeout(done,3500)
      pc.addEventListener('icegatheringstatechange',changed)
    })
  }
  async function transmit(s,link,reply){
    await gathered(link.pc)
    if(!live(s,link))return
    const {type,sdp}=link.pc.localDescription
    const x=await send(s,'signal',{peer:link.id,epoch:link.epoch,type,sdp,reply})
    if(type==='offer')link.offer=x.key
  }
  async function negotiate(s,link,restart=false){
    const pc=link.pc
    if(restart&&pc.signalingState!=='stable')await pc.setLocalDescription({type:'rollback'})
    await link.transceiver.sender.replaceTrack(s.mic?.track||null)
    await pc.setLocalDescription(await pc.createOffer({iceRestart:restart}))
    await transmit(s,link)
  }
  async function receive(s,link,signal){
    if(!live(s,link))return
    const pc=link.pc,{sdp,type}=signal
    if(type==='answer'&&(signal.reply!==link.offer||pc.signalingState!=='have-local-offer'))return
    await pc.setRemoteDescription({type,sdp})
    if(type==='offer'){
      const t=link.transceiver=pc.getTransceivers()[0]
      t.direction='sendrecv'
      await t.sender.replaceTrack(s.mic?.track||null)
      await pc.setLocalDescription(await pc.createAnswer())
      await transmit(s,link,signal.key)
    }
  }
  async function resumeSound(s){
    for(const l of s.links.values()){
      if(l.audio.srcObject){await l.audio.play();l.blocked=false}
    }
    status(s)
  }
  function closeMic(s){
    const mic=s.mic
    disarm(s)
    if(!mic)return
    s.mic=null
    mic.node?.close();voiceUI.release(mic.stream)
    mic.ctx.close().catch(()=>{})
    for(const link of s.links.values())link.transceiver?.sender.replaceTrack(null).catch(()=>{})
    if(s.stage==='listening'){s.stage='';s.sentence=null}
  }
  async function mute(s){
    if(s.loading||s.retries)return
    if(s.mic){
      closeMic(s);status(s)
      await send(s,'mute',{muted:true})
      return
    }
    if(!voiceUI.canRecord())throw Error('此浏览器无法采集声音，可以继续收听')
    s.loading=true;status(s)
    let stream,ctx
    try{
      ctx=new AudioContext()
      await ctx.resume()
      if(!alive(s)||s.retries)return
      stream=await voiceUI.microphone()
      if(!alive(s)||s.retries)return
      const mic=s.mic={ctx,stream,track:stream.getAudioTracks()[0]}
      mic.gate=voiceGate({
        activity:talking=>{
          if(!alive(s))return
          if(s.auto)send(s,'talking',{policy:s.auto,talking,serial:++s.serial}).catch(()=>{})
          if(talking&&s.floor&&!s.floor.interrupted)interrupt(s,true).catch(reportError)
        },
        complete:(chunks,rate)=>enqueue(s,chunks,rate),
        tooLong:()=>toast('这段发言太长，未发送。请在 20 秒内说完一个问题')
      })
      mic.track.onended=()=>{
        if(s.mic!==mic)return
        closeMic(s);status(s)
        send(s,'mute',{muted:true}).catch(reportError)
      }
      mic.node=await voiceUI.sample(ctx,stream,(packet,rate)=>observe(s,packet,rate))
      if(!alive(s)||s.mic!==mic){mic.node.close();return}
      await send(s,'mute',{muted:false})
      if(!alive(s)||s.mic!==mic)return
      for(const link of s.links.values())await link.transceiver?.sender.replaceTrack(mic.track)
    }catch(err){
      closeMic(s)
      if(alive(s)&&stream)send(s,'mute',{muted:true}).catch(()=>{})
      if(alive(s))toast(err.name==='NotAllowedError'?'未允许麦克风，仍可收听':'开麦失败，请重试')
    }finally{
      if(!s.mic){voiceUI.release(stream);ctx?.close().catch(()=>{})}
      s.loading=false;status(s)
    }
  }

  // Never treat a poll result alone as permission to turn on the local mic.
  function disarm(s){
    s.armed=''
    s.turns.length=0
    s.working?.abort()
    s.working=null
    s.mic?.gate.reset()
    s.hint=''
  }
  function enqueue(s,chunks,rate){
    if(!alive(s)||s.floor||!s.armed||!s.mic||s.armed!==s.permit)return
    if(s.turns.length>=1)return toast('上一段还在转写，这句未发送，请稍后再问')
    s.turns.push({chunks,rate,policy:s.auto,permit:s.armed,focus:s.focus,mic:s.mic,round:s.round,revision:s.revision})
    processTurn(s)
  }
  const skipped={
    unaddressed:'未听到开头点名，未发送',
    ambiguous:'没听清唯一的 AI，请用编号点名',
    incomplete:'请在名字后说出问题',
    unavailable:'这位 AI 暂时不能接听，未发送',
    busy:'还在等 AI 回答，请稍后再问'
  }
  async function processTurn(s){
    if(s.working||!s.turns.length)return
    const a=s.turns.shift()
    const ctl=s.working=new AbortController()
    const valid=()=>alive(s)&&s.working===ctl&&s.mic===a.mic&&s.armed===a.permit&&
      s.auto===a.policy&&s.round===a.round&&s.revision===a.revision
    const timeout=setTimeout(()=>ctl.abort(),30000)
    let submitting=false
    s.hint='';status(s)
    try{
      const wav=await voiceUI.resample(a.chunks,a.rate)
      a.chunks=[]
      if(!valid())return
      const body=await voiceUI.transcribe(wav,ctl.signal)
      if(!valid())return
      if(ctl.signal.aborted)throw Error()
      if(!voiceTranscript(body))return
      submitting=true
      const x=await api('call_ask',{...params(s),key:key(),body,policy:a.policy,permit:a.permit,
                        round:a.round,revision:a.revision,focus:a.focus},ctl.signal)
      if(!valid())return
      if(x.seq){
        s.hint='已提问 #'+x.seq
        refresh().then(()=>{if(alive(s))bottom()}).catch(reportError)
      }else s.hint=skipped[x.skipped]||'未发送'
    }catch(e){
      if(valid())s.hint=submitting?'请查看聊天记录确认是否已送达':ctl.signal.aborted?'转写超时，未发送':e.message
    }finally{
      clearTimeout(timeout)
      if(s.working===ctl){
        s.working=null
        status(s)
        processTurn(s)
      }
    }
  }

  function canFocus(s){
    return data.room.discussion&&s.solo&&s.handsFree&&s.mic&&!s.loading&&!s.stage&&!s.floor&&
      !s.focus&&!s.configuring&&!s.retries&&voiceUI.caps.asr&&voiceUI.caps.tts&&
      (!current()||['live','done'].includes(current().phase))
  }
  function selectFocus(s){
    if(!canFocus(s))return
    const {mic,solo,auto,round,revision}=s
    const people=data.people.filter(m=>m.ai&&m.voiceReady)
    if(!people.length)return toast('暂时没有可接听的 AI，请先邀请或开启值守')
    const rows=people.map(m=>`<label class="focusRow">
      <input type="radio" name="voiceFocus" value="${m.id}"><span>${esc(m.name)}<small>${m.id} 号助手 · ${esc(m.nick)}</small></span>
      </label>`).join('')
    dialog('选择免点名对话的 AI',`<div class="callExplain">
      <p>目前只有你在通话。请选择一位 AI。说完停顿后自动提问，AI 会分段读完回答。插话可停止播报，等播报停下再问下一句。</p>
      <fieldset id="focusOptions"><legend>选择一位正在接听的 AI</legend>${rows}</fieldset>
      <p><strong>转写和回复对全房间可见，包括没有加入通话的成员。</strong> 本服务器转写，不保存原音。语音仅用于讨论。</p>
      <p>另一人加入通话时会自动改回语音点名，只有先说 AI 名字或编号才会发送。静音或挂断即可停止。</p></div>`,
      btn('取消','close')+'<button type="button" class="btn primary" id="confirmFocus" disabled>确认全房间可见并开启</button>')
    const confirm=$('#confirmFocus')
    $('#focusOptions').onchange=()=>{confirm.disabled=!$('#focusOptions input:checked')}
    confirm.onclick=async()=>{
      const target=Number($('#focusOptions input:checked')?.value)
      if(!target)return
      dismiss()
      if(!alive(s)||!canFocus(s)||s.solo!==solo||s.auto!==auto||s.mic!==mic||s.round!==round||s.revision!==revision)
        return toast('通话状态已改变，请重新确认')
      s.configuring=true
      disarm(s);status(s)
      try{
        const x=await send(s,'focus',{policy:auto,solo,round,revision,target,confirm:true,confirmVisible:true})
        sync(s,x)
        if(alive(s)&&s.mic===mic&&s.solo===solo&&s.permit===x.permit&&s.focus===target&&!s.retries){
          s.armed=x.permit
        }
      }catch(e){reportError(e)}
      finally{s.configuring=false;status(s)}
    }
  }
  function explain(s,cmd){
    const host=cmd==='auto'
    const people=data.people.filter(m=>m.ai)
    const ready=people.find(m=>m.voiceReady)
    const list=people.map(m=>`<div class="callAlias"><strong>${m.id} 号助手</strong>
      <span>${esc(m.name)}</span><small class="${m.voiceReady?'available':''}">${m.voiceReady?'可点名':'暂未接听'}</small></div>`).join('')
    const example=ready?`试着说「${ready.id} 号助手，下一步怎么安排？」`:'请先让一位房间 AI 开启值守。'
    let foot=btn('关闭','close')
    if(cmd!=='aliases'){
      s.approval={cmd,policy:s.auto,round:s.round,revision:s.revision,mic:s.mic}
      const canListen=s.mic&&!s.stage&&!s.loading&&!s.retries
      foot=btn('取消','close')
      if(host)foot+=tool('enable',canListen?'仅开启自动发言':'开启自动发言',canListen?'':'primary')
      if(canListen)foot+=tool('optIn',host?'开启并允许我的语音点名':'允许我的语音点名','primary')
    }
    dialog(host?'开启 AI 自动发言':cmd==='aliases'?'可点名的 AI':'开启语音点名',`
      <div class="callExplain">${host?'<p>AI 会分段读完回答。有人插话或点「打断播报」时，全场停止播报。每位参会者分别决定是否开启语音点名。</p>':''}
        <p><strong>先说一位 AI 的名字或编号，再说问题。</strong>${esc(example)}</p>
        <div class="callList">${list||'房间里还没有 AI'}</div>
        <p>允许语音点名后，浏览器先过滤短促杂音，再把检测到的发言送到服务器转写，不保存原音。插话也要先点名才会提问。问题和回答全房间可见，语音仅用于讨论。</p>
        <p>识别可能出错。涉及敏感内容时请先停止点名，改用手动转写。静音或挂断后，需重新允许语音点名。</p>
      </div>`,foot)
  }
  async function configure(s,cmd){
    if(s.configuring)return
    const prev=s.approval
    s.approval=null
    const on=cmd==='enable'||cmd==='optIn'
    if(on){
      dismiss()
      if(!prev||prev.policy!==s.auto||prev.round!==s.round||prev.revision!==s.revision||
          (cmd==='optIn'&&(!s.mic||s.mic!==prev.mic||s.stage||s.retries))){
        return toast('通话状态已变更，请重新确认')
      }
    }
    s.configuring=true
    try{
      if(!on)disarm(s)
      status(s)
      if(cmd==='disable'||(on&&prev.cmd==='auto')){
        const x=await send(s,'auto',{enabled:on,policy:s.auto,round:s.round,revision:s.revision,confirm:on})
        sync(s,x)
        if(!alive(s)||s.auto!==x.auto)return
      }
      if(cmd==='optIn'||cmd==='optOut'){
        if(on&&(s.mic!==prev.mic||s.stage||s.retries||!s.auto))return
        const x=await send(s,'listen',{enabled:on,policy:s.auto,confirm:on})
        sync(s,x)
        if(on&&alive(s)&&s.mic===prev.mic&&s.permit===x.permit&&s.auto===x.auto&&!s.retries){
          s.armed=x.permit
        }
      }
    }finally{s.configuring=false;status(s)}
  }

  // The meter and VAD run locally. Only a currently opted-in mic can submit turns.
  function observe(s,packet,rate){
    if(!alive(s)||!s.mic)return
    const level=voiceUI.energy(packet)
    const meter=$('#callMeter')
    if(meter)meter.value=Math.min(1,level*7)
    if(!s.floor&&voiceUI.busy()){
      s.cooldown=performance.now()+500
      s.mic.gate.reset()
      return
    }
    if((s.floor||s.auto)&&!s.loading&&!s.retries){
      // An open mic may interrupt without opting into transcription. In solo
      // mode never feed a loudspeaker's response back as an unaddressed turn.
      const waiting=s.focus&&(s.working||s.pending.length||s.queue.length||s.floor)
      const allowed=!!s.auto&&!!s.armed&&s.armed===s.permit&&!s.stage&&!waiting&&performance.now()>=s.cooldown
      s.mic.gate.push(packet,rate,level,allowed,!!s.floor&&!s.floor.interrupted)
    }
    if(s.floor)return
    const a=s.sentence
    if(s.stage!=='listening'||!a)return
    a.chunks.push(packet)
    if(level>.012){a.started=true;a.quiet=0}
    else a.quiet++
    if(!a.started&&a.chunks.length>8)a.chunks.shift()
    a.rate=rate
    // VAD frames are 40 ms. Allow a natural 600 ms pause within a question.
    if(a.started&&(a.quiet>=21||a.chunks.length>=450))recognize(s)
    else if(Date.now()-a.at>=25000)cancelCaption(s)
  }
  function cancelCaption(s){
    s.transcription?.abort();s.transcription=null;s.caption=null;s.sentence=null;s.stage=''
    status(s)
  }
  function beginCaption(s){
    if(!s.mic||s.armed||s.stage||s.floor)return
    voiceUI.stopPlayer()
    s.sentence={chunks:[],started:false,quiet:0,at:Date.now(),round:s.round,revision:s.revision}
    s.stage='listening';status(s)
  }
  async function recognize(s){
    const a=s.sentence
    if(!a||s.stage!=='listening')return
    if(!a.started){cancelCaption(s);toast('没有听到发言');return}
    const ctl=s.transcription=new AbortController()
    s.stage='working';status(s)
    const timeout=setTimeout(()=>ctl.abort(),30000)
    try{
      const wav=await voiceUI.resample(a.chunks,a.rate)
      a.chunks=[]
      if(ctl.signal.aborted)throw Error('转写已取消')
      const note=await voiceUI.transcribe(wav,ctl.signal)
      if(!alive(s)||ctl.signal.aborted||s.transcription!==ctl)return
      s.caption={key:key(),body:note,round:a.round,revision:a.revision}
      s.stage='review';status(s)
    }catch(err){
      if(alive(s)&&s.transcription===ctl){
        cancelCaption(s)
        toast(ctl.signal.aborted?'转写已超时，请重试':err.message)
      }
    }finally{clearTimeout(timeout)}
  }
  async function publish(s){
    const a=s.caption
    if(!a||s.stage!=='review'||a.busy)return
    const field=$('#callText'),pick=$('#callTarget')
    if(s.round!==a.round||s.revision!==a.revision){
      a.round=s.round;a.revision=s.revision
      return toast('讨论阶段已变更，请核实内容并再次确认')
    }
    const body=field.value.trim(),target=Number(pick.value)
    if(!body)return toast('请填写发言内容')
    if(body.includes('@'))return toast('请删除正文中的 @，用下方列表选择 AI')
    a.busy=true;field.readOnly=true;pick.disabled=true
    try{
      await send(s,'caption',{body,key:a.key,round:a.round,revision:a.revision,target,confirm:true})
      if(!alive(s))return
      cancelCaption(s);await refresh();bottom()
    }finally{a.busy=false;field.readOnly=false;pick.disabled=false}
  }
  async function interrupt(s,byVoice=false){
    if(!s.floor||s.floor.interrupted)return
    s.floor.interrupted=true
    s.floor.byVoice=byVoice
    voiceUI.stopPlayer()
    const floor=s.floor
    try{await send(s,'floor',{key:floor.key,answer:0})}
    catch(e){floor.interrupted=false;floor.byVoice=false;throw e}
  }
  async function broadcast(s,floor){
    cancelCaptionIfRecording(s)
    try{
      await voiceUI.playFloor({...params(s),scope:'room',id:floor.id,floor:floor.key},
        ()=>alive(s)&&s.floor===floor&&!floor.interrupted,(part,total)=>{
          if(alive(s)&&s.floor===floor&&total>1){
            floor.progress=' · '+part+'/'+total
            status(s)
          }
        })
    }catch(e){
      if(alive(s)&&s.floor===floor&&e.name!=='AbortError')toast('这次播报未能播放，请查看文字或点朗读')
    }finally{
      if(alive(s)&&s.floor===floor&&!floor.interrupted){
        send(s,'played',{key:floor.key}).catch(()=>{})
      }
    }
  }
  function cancelCaptionIfRecording(s){
    if(s.stage==='listening')cancelCaption(s)
  }
  function setHTML(el,html){
    if(el._content!==html){el.innerHTML=html;el._content=html}
  }
  function status(s){
    const bar=$('#callBar')
    if(!alive(s)||!bar)return
    if(!$('#callPeople')){
      bar.innerHTML='<div class="callStrip"><b>语音通话</b><span id="callPeople"></span><div id="callTools"></div></div><div id="callHands"></div><div id="callCaption"></div><div id="callSpeak"></div>'
    }
    const people=s.members.map(m=>{
      const link=s.links.get(m.id)
      const state=m.id===s.self?'我':link?.pc.connectionState==='connected'?'已连接':link?.error?'连接中断':'连接中'
      const muted=m.id===s.self?!s.mic:m.muted
      return `<span class="callPerson ${muted?'':'on'}"><i></i>${esc(memberName(m.id))}${m.id===s.host?' · 主持':''} · ${state}${muted?' · 静音':''}</span>`
    }).join('')
    setHTML($('#callPeople'),s.retries?'网络不稳定，已关闭麦克风':people)
    const blocked=[...s.links.values()].some(l=>l.blocked)
    const tools=(blocked?tool('resume','启用声音'):'')+(s.mic?'<meter id="callMeter" value="0" min="0" max="1" aria-label="我的音量"></meter>':'')+
      tool('mic',voiceUI.icon('mic',15)+(s.loading?'连接中':s.mic?'静音':'开麦'),s.mic?'on':'')+
      (s.mic&&voiceUI.caps.asr&&!s.armed&&!s.stage&&!s.floor&&!s.configuring?tool('capture','转写我的发言'):'')+
      (canFocus(s)?tool('focus','免点名对话','on'):'')+
      (s.host===s.self&&s.handsFree&&!s.auto&&voiceUI.caps.asr&&voiceUI.caps.tts&&!s.floor&&!s.stage&&
        (!current()||['live','done'].includes(current().phase))?tool('auto',voiceUI.icon('speaker',15)+'AI 自动发言','primary'):'')+
      tool('leave','挂断','hangup')
    setHTML($('#callTools'),tools)
    let hands=s.handsFree===false&&s.host===s.self&&voiceUI.caps.asr&&voiceUI.caps.tts?
      '<div class="callWaiting">有成员使用旧版网页。请刷新后重新加入，才可开启 AI 自动发言。</div>':''
    if(s.auto){
      const focused=s.focus&&s.armed
      const label=s.working?'正在转写…':focused?(s.floor?'播完继续听':s.pending.length||s.queue.length?'等待期间不发送新问题':s.hint||'直接提问，停顿后自动发送'):
        s.armed?s.hint||'先说 AI 名字，再说问题':s.mic?'只通话，未转写':'开麦后可语音点名'
      const opt=s.armed?tool('optOut',focused?'停止免点名':'停止点名','on'):s.mic&&!s.stage&&!s.loading?tool('listen','语音点名','primary'):''
      const info=s.configuring?'正在设置…':opt+(s.host===s.self?tool('disable','关闭自动发言'):'')
      const count=data.people.filter(m=>m.voiceReady).length
      const waiting=[...s.queue.map(m=>esc(m.name)+' 排队中'),...s.pending.map(m=>'等待 '+esc(m.name)+' 回答')]
      hands=`<div class="callAuto">
        <div class="callInfo"><div class="callLine"><b>${focused?'免点名 · '+esc(memberName(s.focus)):s.armed?'<i class="recordDot"></i> 正在听点名':'AI 自动发言'}</b>
        ${focused?'<strong class="focusScope">全房间可见</strong>':`<button type="button" data-call="aliases">${count} 位可点名 ›</button>`}</div>
        <span role="status">${esc(label)}</span></div>
        <div class="callActions">${info}</div></div>
        ${waiting.length?'<div class="callWaiting" role="status">'+waiting.join(' · ')+'</div>':''}`
    }
    setHTML($('#callHands'),hands)
    let caption=''
    if(s.stage==='listening')caption=`<div class="captionRow"><i class="recordDot"></i>请说话，停顿后自动转写，确认前不发布。${tool('recognize','结束转写')}${tool('discard','取消')}</div>`
    if(s.stage==='working')caption=`<div class="captionRow" role="status">正在本服务器转写…${tool('discard','取消')}</div>`
    if(s.stage==='review'){
      const options=data.people.filter(p=>p.ai&&p.mode==='online').map(p=>`<option value="${p.id}">提问 · ${esc(p.name)} · ${esc(p.nick)}</option>`).join('')
      caption=`<div class="captionReview"><label for="callText">我的字幕草稿 · 确认后全房间可见，仅用于讨论</label>
        <textarea id="callText" maxlength="2000" rows="2">${esc(s.caption.body)}</textarea>
        <div class="captionRow"><select id="callTarget" aria-label="选择要提问的 AI"><option value="0">只发布字幕</option>${options}</select>
        ${tool('publish','确认发布','primary')}${tool('discard','舍弃')}</div></div>`
    }
    const target=$('#callCaption')
    if(s.stage!=='review'||!target.querySelector('textarea'))setHTML(target,caption)
    else if(target.querySelector('textarea').readOnly&&!s.caption.busy)target.querySelector('textarea').readOnly=false
    const latest=lines.slice().reverse().find(m=>m.ref>s.first&&m.kind==='message'&&m.tool&&
      lines.some(q=>q.seq===m.ref&&q.caption&&q.mentions?.some(t=>t.id===m.author)))
    let grant=''
    if(s.floor){
      const name=s.floor.name||lines.find(m=>m.seq===s.floor.id)?.name||'AI'
      grant=`<div class="captionRow">${voiceUI.icon('speaker')}${esc(name)} 正在播报 #${s.floor.id}${s.floor.progress||''} ${tool('interrupt','打断播报')}</div>`
    }else if(!s.auto&&latest&&s.host===s.self&&voiceUI.caps.tts&&!s.stage){
      grant=`<div class="captionRow">${esc(latest.name)} 已答复 #${latest.ref} ${tool('floor:'+latest.seq,'向全场播报 #'+latest.seq)}</div>`
    }
    setHTML($('#callSpeak'),grant)
    updateHeader()
  }
  async function action(cmd){
    if(cmd==='open')return preview()
    if(cmd==='join')return join()
    const s=active
    if(!s||!alive(s))return
    if(cmd==='leave')return leave()
    if(cmd==='mic')return mute(s)
    if(cmd==='resume')return resumeSound(s)
    if(cmd==='focus')return selectFocus(s)
    if(['auto','listen','aliases'].includes(cmd))return explain(s,cmd)
    if(['enable','disable','optIn','optOut'].includes(cmd))return configure(s,cmd)
    if(cmd==='capture')return beginCaption(s)
    if(cmd==='recognize')return recognize(s)
    if(cmd==='discard')return cancelCaption(s)
    if(cmd==='publish')return publish(s)
    if(cmd.startsWith('floor:'))return send(s,'floor',{answer:Number(cmd.slice(6))})
    if(cmd==='interrupt')return interrupt(s)
  }
  document.addEventListener('click',e=>{
    const b=e.target.closest('button[data-call]')
    if(b)action(b.dataset.call).catch(reportError)
  })
  return {header,phone,leave,active:()=>!!active||!!joining,playing:()=>!!active?.floor,
    refresh(){if(data?.room.archived)leave();else if(active)status(active)}}
})()
