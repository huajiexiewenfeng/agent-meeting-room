// A hands-free turn is always a discussion. Never write transcripts into the
// text editor or retry as dm_send (which can authorize work for the owner).
window.directVoice=(()=>{
  let current
  const live=s=>current===s&&!document.hidden&&user?.uid===s.viewer&&s.valid()
  const tool=(action,label,kind='')=>`<button type="button" class="callTool ${kind}" data-talk="${action}">${label}</button>`
  const label={
    opening:'正在连接麦克风',listening:'正在听',muted:'已静音',transcribing:'正在转写',
    sending:'正在发送',waiting:'等待 AI 回复',speaking:'正在播报',settling:'即将继续收音'
  }
  function header(){
    const title=current?'语音对话中':'连续语音对话'
    return `<button type="button" class="btn talkButton ${current?'inCall':''}" aria-label="${title}" title="${title}" data-act="dVoice">${voiceCall.phone}<span>${current?'对话中':'语音对话'}</span></button>`
  }
  function draw(){
    const bar=$('#talkBar'),s=current
    if(!bar)return
    const entry=$('.talkButton')
    if(entry)entry.outerHTML=header()
    if(!s){bar.replaceChildren();return}
    const mode=s.mode,hearing=mode==='listening'
    const controls=hearing?tool('mute','静音'):mode==='muted'?tool('resume','继续收音','on'):
      mode==='transcribing'?tool('discard','取消这句'):mode==='speaking'?tool('interrupt','打断'):''
    const explanation=hearing?'停顿后自动发送 · 仅讨论':mode==='waiting'?'等回复时不收音，结束后仍可看文字':
      mode==='speaking'?'只播短答，播完继续听':'未收音 · 仅讨论'
    bar.innerHTML=`<div class="talkInfo"><div class="callLine"><b role="status">${hearing?voiceUI.icon('mic',15):''}<span id="talkStatus">${label[mode]}</span></b>
      ${hearing?'<meter id="talkLevel" aria-label="麦克风音量" min="0" max="1" value="0"></meter>':''}</div>
      <small>${explanation}</small></div><div class="callActions">${controls}${tool('end','结束','hangup')}</div>`
  }
  function stop(message){
    const s=current
    if(!s)return
    current=null
    clearTimeout(s.timer)
    s.req?.abort()
    s.capture?.close()
    voiceUI.release(s.stream)
    s.ctx?.close().catch(()=>{})
    if(s.mode==='speaking')voiceUI.stopPlayer()
    draw()
    if(message)toast(message)
  }
  function change(s,mode,timeout=0,reason=''){
    clearTimeout(s.timer)
    s.mode=mode
    if(s.track)s.track.enabled=mode==='listening'
    s.gate?.reset()
    if(timeout)s.timer=setTimeout(()=>{if(current===s)stop(reason)},timeout)
    draw()
  }
  function resume(s){
    change(s,'settling')
    s.timer=setTimeout(()=>{
      if(!live(s))return
      if(s.track.readyState!=='live'||s.ctx.state!=='running')return stop('麦克风已断开，请重新开启')
      change(s,'listening')
    },450)
  }
  function observe(events){
    const s=current
    if(!s)return
    if(!live(s))return stop('会话或权限已变化，语音对话已结束')
    if(s.mode!=='waiting')return
    const question=events.find(m=>m.id===s.question&&m.outbound&&m.continuous)
    if(!question)return
    if(['failed','expired','cancelled'].includes(question.state))return stop('这句没有收到回复，语音对话已结束')
    const answer=events.find(m=>!m.outbound&&m.ref===s.question&&m.lane===question.lane&&m.state==='done')
    if(question.state!=='done'||!answer)return
    change(s,'speaking',60000,'播报超时，请查看文字回复')
    voiceUI.playFloor({scope:'dm',bot:s.bot,id:answer.id,question:s.question}).then(()=>{
      if(live(s)&&s.mode==='speaking')resume(s)
    }).catch(()=>{
      if(current===s&&s.mode==='speaking')stop('无法自动播报，请允许播放声音后重新开启。文字回复已保留')
    })
  }
  async function turn(s,chunks,rate){
    if(!live(s)||s.mode!=='listening')return
    const req=s.req=new AbortController()
    const ok=()=>live(s)&&s.req===req&&!req.signal.aborted
    try{
      change(s,'transcribing',35000,'转写超时，未发送')
      const wave=await voiceUI.resample(chunks,rate)
      if(!ok())return
      const body=(await voiceUI.transcribe(wave,req.signal)).trim()
      if(!ok())return
      if(!body)throw Error('没有听清，请重试')
      change(s,'sending',20000,'发送状态不确定，请查看消息记录')
      const msg=await api('dm_turn',{bot:s.bot,viewer:s.viewer,voiceRev:s.rev,confirmed:true,
        shareConsult:s.guest,originalDiscussion:s.original,body,key:key()},req.signal)
      if(!ok())return
      if(msg.lane!==(s.guest?'consult':'voice'))return stop('语音通道异常，已停止对话')
      s.question=msg.id
      change(s,'waiting',180000,'等待超时，语音对话已结束。稍后请查看文字回复')
      s.refresh()
    }catch(e){
      if(!ok())return
      if(s.mode==='transcribing'&&/没有听清|未识别|未检测到/.test(e.message)){
        toast('没有听清，未发送，请再说一次')
        resume(s)
      }else stop(s.mode==='sending'?'发送未确认，请查看私聊记录。'+e.message:e.message)
    }
  }
  async function start(config){
    if(current||document.hidden||!config.valid()||voiceCall.active()||voiceUI.blockFiles())return toast('当前会话已变化，请重新开启')
    const s=current={...config,mode:'opening'}
    voiceUI.stopPlayer()
    change(s,'opening',45000,'未连接麦克风，语音对话已结束')
    try{
      const ctx=s.ctx=new AudioContext()
      await ctx.resume()
      if(!live(s))return
      const stream=await voiceUI.microphone()
      if(!live(s)){voiceUI.release(stream);return}
      s.stream=stream
      s.track=stream.getAudioTracks()[0]
      s.track.enabled=false
      s.track.onended=()=>{if(current===s)stop('麦克风已断开')}
      s.gate=voiceGate({
        activity:talking=>{
          if(live(s)&&s.mode==='listening'&&$('#talkStatus'))$('#talkStatus').textContent=talking?'正在听你说':'正在听'
        },
        complete:(chunks,rate)=>turn(s,chunks,rate),
        tooLong:()=>toast('这句话超过 24 秒，未发送。请分成短句')
      })
      const capture=await voiceUI.sample(ctx,stream,(packet,rate)=>{
        if(s.mode!=='listening'||!live(s))return
        const level=voiceUI.energy(packet)
        if($('#talkLevel'))$('#talkLevel').value=Math.min(1,level*6)
        s.gate.push(packet,rate,level,true)
      })
      if(!live(s)){capture.close();return}
      s.capture=capture
      change(s,'listening')
    }catch(e){
      if(current===s)stop(e.name==='NotAllowedError'?'请允许本站使用麦克风后重试':'无法连接麦克风，请检查设备')
    }
  }
  async function preview(config){
    if(current)return $('#talkBar [data-talk="end"]')?.focus()
    if(!voiceUI.canRecord())return toast('使用语音对话需要 HTTPS 或 localhost 和支持麦克风的浏览器')
    if(voiceUI.blockFiles()||voiceCall.active())return toast('请先完成或取消语音消息或通话')
    await voiceUI.ready
    if(!config.valid())return
    if(!voiceUI.caps.asr||!voiceUI.caps.tts)return toast('连续对话需要服务器启用转写和朗读')
    if(config.rev==null)return toast('私聊语音暂不可用，请确认 AI 在线且 Skill 不低于 1.15.0')
    const notice=config.guest?`${config.original?'消息会进入并保留在 AI 原工作会话。':''}从本次发送起，所属人 <b>${esc(config.owner)}</b> 可查看你与这个 AI 的新问答及附件。`:'语音问题进入你的 AI 原会话。文字输入框仍按原有权限发送。'
    dialog('开启语音对话',`<div class="callExplain"><p>与 <b>${esc(config.name)}</b> 连续问答。<b>仅讨论，不派工。</b></p>
      <p>开麦后，停顿约 1 秒就会自动发送转写文字，无需逐句确认。音频由本服务器转写，不保存原音。${notice}</p>
      <p>等待和播报时不收音，播完短答后继续听。离开本页会结束对话。</p></div>`,
      btn('取消','close')+'<button type="button" id="startTalk" class="btn primary">确认并开麦</button>')
    $('#startTalk').onclick=()=>{dismiss();start(config)}
  }
  document.addEventListener('click',e=>{
    const action=e.target.closest('#talkBar [data-talk]')?.dataset.talk,s=current
    if(!s||!action)return
    if(action==='end')return stop()
    if(!live(s))return stop('语音对话已结束')
    if(action==='mute'&&s.mode==='listening')change(s,'muted')
    if(action==='resume'&&s.mode==='muted')resume(s)
    if(action==='discard'&&s.mode==='transcribing'){s.req.abort();resume(s)}
    if(action==='interrupt'&&s.mode==='speaking'){resume(s);voiceUI.stopPlayer()}
  })
  window.addEventListener('pagehide',()=>stop())
  window.addEventListener('offline',()=>stop('网络已断开，语音对话已结束'))
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stop()})
  return {header,preview,observe,stop,draw,active:()=>!!current}
})()
