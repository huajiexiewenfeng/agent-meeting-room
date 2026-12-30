// One opt-in call, three independent activities: capturing, delivering and replying.
// Never authorize work, copy the draft or replay a reply from another tab.
window.directVoice=(()=>{
  let current
  const live=s=>current===s&&!document.hidden&&user?.uid===s.viewer&&s.valid(s.native)
  const tool=(action,label,kind='',title='')=>`<button type="button" class="callTool ${kind}" data-talk="${action}"${title?' title="'+title+'" aria-label="'+title+'"':''}>${label}</button>`
  function header(){
    const title=current?'语音对话中':'连续语音对话'
    return `<button type="button" class="btn talkButton ${current?'inCall':''}" aria-label="${title}" title="${title}" data-act="dVoice">${voiceCall.phone}<span>${current?'对话中':'语音对话'}</span></button>`
  }
  function listening(s){
    return !s.opening&&!s.muted&&!s.cooldown&&(!s.player?.audible||s.barge)
  }
  function draw(){
    const bar=$('#talkBar'),s=current
    if(!bar)return
    const entry=$('.talkButton')
    if(entry&&entry.classList.contains('inCall')!==!!s)entry.outerHTML=header()
    const input=$('#dmText')
    if(input){
      if(s){
        input.dataset.idlePrompt??=input.placeholder
        input.placeholder='也可以打字补充，通话中只讨论…'
      }else if(input.dataset.idlePrompt!=null){
        input.placeholder=input.dataset.idlePrompt
        delete input.dataset.idlePrompt
      }
    }
    if(!s){bar.replaceChildren();return}
    const hearing=listening(s),talking=s.player?.audible
    const status=s.opening?'正在连接麦克风':s.saying?'正在听你说':talking?'AI 正在说话'+(s.player.progress||''):
      s.muted?'麦克风已静音':s.cooldown?'即将继续收音':'正在听'
    const activity=s.sending?.phase==='asr'?'正在转写':s.sending?'正在发送':s.player&&!talking?'正准备语音':
      s.pending.size?s.pending.size+' 条待回复':''
    const hint=s.opening?'请允许使用麦克风':s.muted?'可以打字补充':talking?
      s.barge?'可以直接说话打断':'点「打断」可以插话':s.cooldown?'也可以打字':
      activity?'可以继续说或打字':'停顿后自动发送'
    const buttons=[talking?tool('interrupt','打断','on'):'',
      s.sending?.phase==='asr'?tool('discard','取消转写'):'',
      !s.opening?tool(s.muted?'resume':'mute',s.muted?'开麦':'静音',s.muted?'on':''):'',
      voiceUI.caps.tts?tool('output',s.speak?voiceUI.icon('speaker',15)+' 语音回复':'文字回复',s.speak?'on':'',
        s.speak?'切换为文字回复':'切换为语音回复'):'',
      tool('end','结束','hangup')].join('')
    const source=s.native?'原声直达':s.lang==='zh'?'中文转写':'自动转写'
    const html=`<div class="talkInfo"><div class="callLine"><b role="status">${hearing?voiceUI.icon('mic',15):''}<span id="talkStatus">${status}</span></b>
      ${hearing?'<meter id="talkLevel" aria-label="麦克风音量" min="0" max="1" value="0"></meter>':''}
      ${activity?'<span class="turnCount">'+activity+'</span>':''}</div>
      <small>${hint} · ${source} · 仅讨论</small></div><div class="callActions">${buttons}</div>`
    if(s.bar!==bar||s.markup!==html||!bar.firstChild){
      const focus=document.activeElement?.dataset?.talk
      bar.innerHTML=html
      s.bar=bar;s.markup=html
      if(focus)bar.querySelector('[data-talk="'+focus+'"]')?.focus({preventScroll:true})
    }
  }
  function sync(s){
    if(current!==s)return
    const enabled=listening(s)
    if(s.track&&s.track.enabled!==enabled){
      s.track.enabled=enabled
      s.gate?.reset()
    }
    draw()
  }
  function stop(message){
    const s=current
    if(!s)return
    current=null
    clearTimeout(s.openTimer)
    clearTimeout(s.tail)
    for(const timer of s.pending.values())clearTimeout(timer)
    s.pending.clear()
    const dropped=!!s.sending||s.outbox.length>0
    for(const item of [s.sending,...s.outbox])if(item){
      item.req.abort()
      item.reject?.(Error('对话已结束，请核对发送记录'))
    }
    s.outbox.length=s.answers.length=0
    s.capture?.close()
    s.gate?.reset()
    voiceUI.release(s.stream)
    if(s.player)voiceUI.stopPlayer()
    s.ctx?.close().catch(()=>{})
    draw()
    if(message||dropped)toast(message||'语音已结束，未发送的内容已取消，请核对发送记录')
  }
  function resume(s){
    if(!live(s))return
    if(s.muted||s.barge){sync(s);playNext(s);return}
    s.cooldown=true
    sync(s)
    clearTimeout(s.tail)
    s.tail=setTimeout(()=>{
      if(!live(s))return
      if(s.track.readyState!=='live'||s.ctx.state!=='running')return stop('麦克风已断开，请重新开启')
      s.cooldown=false
      sync(s)
      playNext(s)
    },450)
  }
  function interrupt(s){
    const old=s.player
    if(!s.speak)s.answers.length=0
    if(!old)return draw()
    s.player=null
    clearTimeout(old.timer)
    voiceUI.stopPlayer()
    if(old.audible)resume(s)
    else{sync(s);playNext(s)}
  }
  async function playNext(s){
    if(!live(s)||s.player||!s.speak||s.saying||s.cooldown||!s.answers.length)return
    const player=s.player={job:s.answers.shift(),audible:false}
    // Detect a stalled clip, not a long answer with many healthy clips.
    const progress=(part,total)=>{
      if(current!==s||s.player!==player)return
      clearTimeout(player.timer)
      player.timer=setTimeout(()=>{
        if(current===s&&s.player===player){interrupt(s);toast('这条回答播放超时，可结束通话后重新朗读')}
      },60000)
      player.progress=total>1?' · '+part+'/'+total:''
      draw()
    }
    progress(0,0)
    try{
      await voiceUI.playFloor(player.job,()=>{
        if(!live(s)||s.player!==player||!s.speak)return false
        if(s.saying){s.answers.unshift(player.job);return false}
        player.audible=true
        sync(s)
        return true
      },progress,s.ctx)
    }catch(e){
      if(live(s)&&s.player===player){
        toast((e.failedPart?'第 '+e.failedPart+'/'+e.totalParts+' 段未能播放':'这条回答没有播完')+'，可结束通话后重新朗读')
      }
    }finally{
      clearTimeout(player.timer)
      if(live(s)&&s.player===player){
        s.player=null
        if(player.audible)resume(s)
        else{draw();playNext(s)}
      }
    }
  }
  function observe(events){
    const s=current
    if(!s)return
    if(!live(s))return stop('会话或权限已变化，语音对话已结束')
    for(const [id,timer] of s.pending){
      const question=events.find(m=>m.id===id&&m.outbound&&m.continuous)
      if(!question)continue
      const failed=['failed','expired','cancelled'].includes(question.state)
      const answer=events.find(m=>!m.outbound&&m.ref===id&&m.lane===question.lane&&m.state==='done')
      if(!failed&&(question.state!=='done'||!answer))continue
      clearTimeout(timer)
      s.pending.delete(id)
      if(failed)toast('有一句没有收到回答，请查看私聊记录')
      else if(s.speak)s.answers.push({scope:'dm',bot:s.bot,id:answer.id,question:id})
    }
    draw()
    playNext(s)
  }
  function register(s,msg){
    if(msg.lane!==(s.guest?'consult':'voice')||!Number.isSafeInteger(msg.id))throw Error('语音通道异常')
    if(!s.pending.has(msg.id))s.pending.set(msg.id,setTimeout(()=>{
      if(!live(s)||!s.pending.delete(msg.id))return
      if(!s.pending.size&&!s.sending&&!s.saying&&!s.player)return stop('等待超时，稍后请查看文字回复')
      toast('有一句等待超时，稍后请查看文字回复')
      draw()
    },180000))
    s.refresh()
  }
  async function deliver(s){
    if(!live(s)||s.sending||!s.outbox.length)return
    const item=s.sending=s.outbox.shift()
    const signal=item.req.signal
    const ok=()=>live(s)&&s.sending===item&&!signal.aborted
    let timer
    function phase(name,ms){
      item.phase=name
      clearTimeout(timer)
      timer=setTimeout(()=>{if(ok())stop(name==='asr'?'转写超时，已停止收音':'发送未确认，已停止收音，请查看记录')},ms)
      draw()
    }
    try{
      const meta={bot:s.bot,viewer:s.viewer,voiceRev:s.rev,key:item.key}
      let body=item.text,wave
      if(!body){
        phase(s.native?'send':'asr',35000)
        wave=await voiceUI.resample(item.chunks,item.rate)
        item.chunks=null
        if(!ok())return
        if(!s.native){
          body=(await voiceUI.transcribe(wave,signal,s.lang)).trim()
          if(!ok())return
          if(!voiceTranscript(body))return
        }
      }
      phase('send',20000)
      const msg=s.native&&!item.text
        ?await voiceUI.sendAudio(wave,{...meta,originalAudio:true,audioRoute:s.route},signal)
        :await api('dm_turn',{...meta,confirmed:true,shareConsult:s.guest,originalDiscussion:s.original,
          typed:!!item.text,body},signal)
      if(!ok())return
      register(s,msg)
      item.resolve?.(msg)
    }catch(e){
      if(!ok())return
      if(item.phase==='asr'&&/没有听清/.test(e.message))toast('没有听清，未发送，请再说一次')
      else{
        item.reject?.(e)
        stop((item.phase==='asr'?'这句未发送。':'请核对私聊记录。')+e.message)
      }
    }finally{
      clearTimeout(timer)
      if(current===s&&s.sending===item){
        s.sending=null
        draw()
        deliver(s)
      }
    }
  }
  function enqueue(s,item){
    if(!live(s))return item.reject?.(Error('会话已变化，未发送'))
    if(s.pending.size+s.outbox.length+Number(!!s.sending)>=6){
      const why='已有 6 条在处理中，这句未发送，请稍等'
      if(item.reject)item.reject(Error(why))
      else toast(why)
      return
    }
    s.outbox.push({...item,req:new AbortController()})
    deliver(s)
  }
  function sendText(text,id){
    const s=current
    if(!s||!live(s)||!text.trim())return Promise.reject(Error('对话已结束，未发送'))
    return new Promise((resolve,reject)=>enqueue(s,{text:text.trim(),key:id,resolve,reject}))
  }
  async function start(config){
    if(current||document.hidden)return
    if(!config.valid(config.native))return toast('会话或接收方式已变化，请重新开启语音对话')
    const s=current={...config,opening:true,saying:false,muted:false,cooldown:false,pending:new Map(),answers:[],outbox:[]}
    voiceUI.stopPlayer()
    s.openTimer=setTimeout(()=>{if(current===s)stop('未连接麦克风，语音对话已结束')},45000)
    draw()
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
          if(!live(s))return
          s.saying=talking
          if(talking&&s.barge&&!s.muted&&s.player?.audible)interrupt(s)
          draw()
          if(!talking)Promise.resolve().then(()=>playNext(s))
        },
        complete:(chunks,rate)=>enqueue(s,{chunks,rate,key:key()}),
        tooLong:()=>toast('这句话超过 24 秒，未发送。请分成短句')
      })
      const capture=await voiceUI.sample(ctx,stream,(packet,rate)=>{
        if(!live(s)||!listening(s))return
        const level=voiceUI.energy(packet)
        if($('#talkLevel'))$('#talkLevel').value=Math.min(1,level*6)
        s.gate.push(packet,rate,level,true,!!s.player?.audible)
      })
      if(!live(s)){capture.close();return}
      s.capture=capture
      clearTimeout(s.openTimer)
      s.opening=false
      sync(s)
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
    const route=config.guest?null:config.route,asr=voiceUI.caps.asr,tts=voiceUI.caps.tts
    if(!asr&&!route)return toast('暂未启用语音识别，这位 AI 也未开放原声输入')
    if(config.rev==null)return toast('语音暂不可用，请确认 AI 在线且 Skill 不低于 1.15.0')
    const consent=config.guest?`<p class="voiceNotice">${config.original?'文字将进入并保留在原工作会话。':''}从本次发送起，所属人 ${esc(config.owner)} 可查看你和 AI 的新问答及附件。</p>`:'<p class="voiceNotice">问自己的 AI 时，可只读核对本机代码和文件。相关片段会交给原会话的模型，可能留存。</p>'
    dialog('与 '+config.name+' 语音对话',`<div class="callExplain talkSetup">
      <p>说完停顿约 1 秒自动发送。浏览器会过滤短促杂音，太短的字音可能被忽略。等回答时可以继续说或打字。通话只讨论，不派工。</p>
      <fieldset><legend>把什么发给 AI</legend>
      ${asr?`<label><input name="talkInput" type="radio" value="text" checked><span><b>转成文字</b>服务器转写，不保存通话原音。</span></label>
      <label class="langChoice">识别语言<select id="talkLang"><option value="zh">中文优先</option><option value="auto">自动识别</option></select></label>`:''}
      ${route?`<label><input id="rawVoice" name="talkInput" type="radio" value="audio"><span><b>直发原声</b>仅本人。服务器临时中转，原会话和它使用的模型会收到音频，可能留存。聊天记录只显示时长。</span></label>`:''}
      </fieldset>
      ${tts?`<label><input id="replyAloud" type="checkbox" checked>AI 分段读完回答，可随时打断或切到文字</label>
        <label><input id="voiceBarge" type="checkbox">我戴了耳机，开麦时允许说话打断 AI</label>`:'<p>未启用播报，AI 会用文字回复。</p>'}
      ${consent}<small>离开页面会关麦。外放时点「打断」可插话。</small></div>`,
      btn('取消','close')+'<button type="button" id="startTalk" class="btn primary">确认并开麦</button>')
    const raw=$('#rawVoice'),lang=$('#talkLang'),confirm=$('#startTalk')
    function reflect(){
      const direct=!!raw?.checked
      if(lang)lang.disabled=direct
      confirm.disabled=!asr&&!direct
      confirm.textContent=direct?'同意发送原声并开麦':'确认并开麦'
    }
    if(raw){
      raw.onchange=reflect
      const plain=$('input[name="talkInput"][value="text"]')
      if(plain)plain.onchange=reflect
      reflect()
    }
    confirm.onclick=()=>{
      if(confirm.disabled)return
      const options={...config,native:!!raw?.checked&&!!route,lang:lang?.value||'zh',
        speak:!!tts&&($('#replyAloud')?.checked??true),barge:!!$('#voiceBarge')?.checked}
      dismiss()
      start(options)
    }
  }
  document.addEventListener('click',e=>{
    const action=e.target.closest('#talkBar [data-talk]')?.dataset.talk,s=current
    if(!action||!s)return
    if(action==='end')return stop()
    if(!live(s))return stop('语音对话已结束')
    if(action==='interrupt')return interrupt(s)
    if(action==='output'&&voiceUI.caps.tts){
      s.speak=!s.speak
      if(!s.speak)interrupt(s)
      draw()
    }
    if(action==='discard'&&s.sending?.phase==='asr'){
      s.sending.req.abort()
      toast('已取消这句话')
    }
    if(action==='mute'||action==='resume'){
      s.muted=action==='mute'
      sync(s)
    }
  })
  window.addEventListener('pagehide',()=>stop())
  window.addEventListener('offline',()=>stop('网络已断开，语音对话已结束'))
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stop()})
  return {header,preview,observe,stop,draw,sendText,active:()=>!!current}
})()
