// Keep audio out of the generic attachment path until the sender confirms Send.
const voiceUI=(()=>{
  const RATE=16000, LIMIT=60
  const icons={
    mic:'<rect x="9" y="2" width="6" height="13" rx="3"/><path d="M5 10v2a7 7 0 0 0 14 0v-2M12 19v3"/>',
    play:'<path fill="currentColor" d="M6 4 19 12 6 20Z"/>',
    pause:'<path stroke-width="4" d="M8 5v14m8-14v14"/>',
    speaker:'<path d="M3 9h4l5-4v14l-5-4H3zM16 9a5 5 0 0 1 0 6M19 6a9 9 0 0 1 0 12"/>',
    stop:'<rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor"/>',
    close:'<path d="M6 6l12 12M6 18 18 6"/>'
  }
  const icon=(k,n=17)=>`<svg aria-hidden="true" width="${n}" height="${n}" viewBox="0 0 24 24" stroke-width="1.8" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" fill="none">${icons[k]}</svg>`
  const button=()=>`<button type="button" class="square voiceButton" title="语音消息" aria-label="语音消息" aria-expanded="false">${icon('mic',19)}</button>`
  const time=s=>Math.floor(s/60)+':'+String(Math.floor(s%60)).padStart(2,'0')
  const speechAPI=(op,body,signal,headers={})=>fetch(base+op,{method:'POST',credentials:'same-origin',redirect:'error',signal,
    headers:{'Content-Type':op==='transcribe'?'audio/wav':'application/json','X-Agent-Chat':'1',...headers},body})
  let caps={}
  const ready=fetch('/chat/health',{cache:'no-store'}).then(r=>r.json()).then(v=>{caps=v.speech||{}}).catch(()=>{})
  async function transcribe(wav,signal,language='auto'){
    await ready
    if(!caps.asr)throw Error('服务器未启用转写，可手动填写')
    const r=await speechAPI('transcribe',wav,signal,{'X-Voice-Language':language})
    const result=await r.json()
    if(!r.ok||!result.text)throw Error(result.error||'没有听清，请重试')
    return result.text
  }
  async function sendAudio(wav,meta,signal){
    const r=await speechAPI('audio-turn',wav,signal,{'Content-Type':'audio/wav','X-Voice-Turn':JSON.stringify(meta)})
    const result=await r.json()
    if(!r.ok||!result.id)throw Error(result.error||'原声未确认')
    return result
  }
  const energy=s=>{
    let total=0
    for(const x of s)total+=x*x
    return Math.sqrt(total/Math.max(1,s.length))
  }
  function encode(samples){
    if(samples.length<RATE/4||samples.length>RATE*LIMIT)throw Error('请选择 0.25 至 60 秒的录音')
    const d=new DataView(new ArrayBuffer(44+samples.length*2))
    const tag=(i,s)=>[...s].forEach((c,j)=>d.setUint8(i+j,c.charCodeAt(0)))
    const u16=(i,v)=>d.setUint16(i,v,true),u32=(i,v)=>d.setUint32(i,v,true)
    tag(0,'RIFF');u32(4,d.byteLength-8);tag(8,'WAVEfmt ');u32(16,16);u16(20,1);u16(22,1)
    u32(24,RATE);u32(28,2*RATE);u16(32,2);u16(34,16);tag(36,'data');u32(40,d.byteLength-44)
    for(let i=0;i<samples.length;i++)d.setInt16(44+2*i,Math.round(Math.min(1,Math.max(-1,samples[i]))*32767),true)
    return new File([d.buffer],'语音.wav',{type:'audio/wav'})
  }
  async function resample(chunks,rate){
    const n=chunks.reduce((a,c)=>a+c.length,0)
    if(n<rate/4)throw Error('录音太短，请再说一次')
    const count=Math.min(n,rate*LIMIT)
    const data=new Float32Array(count)
    let pos=0
    for(const block of chunks){
      if(pos>=count)break
      data.set(block.subarray(0,count-pos),pos);pos+=block.length
    }
    if(rate===RATE)return encode(data)
    const ctx=new OfflineAudioContext(1,Math.round(count*RATE/rate),RATE)
    const source=ctx.createBufferSource()
    source.buffer=ctx.createBuffer(1,count,rate)
    source.buffer.copyToChannel(data,0)
    source.connect(ctx.destination);source.start()
    return encode((await ctx.startRendering()).getChannelData(0))
  }
  async function convert(file){
    if(!file||file.size>10485760||!file.size)throw Error('录音文件上限 10 MB')
    const ctx=new OfflineAudioContext(1,1,RATE)
    let decoded
    try{decoded=await ctx.decodeAudioData(await file.arrayBuffer())}
    catch{throw Error('无法读取录音，请改用 WAV 或浏览器支持的音频格式')}
    if(decoded.duration<.25||decoded.duration>LIMIT)throw Error('录音长度应为 0.25 至 60 秒')
    const mono=new Float32Array(decoded.length)
    for(let n=0;n<decoded.numberOfChannels;n++){
      const track=decoded.getChannelData(n)
      for(let i=0;i<mono.length;i++)mono[i]+=track[i]/decoded.numberOfChannels
    }
    return encode(mono)
  }
  const canRecord=()=>window.isSecureContext&&navigator.mediaDevices?.getUserMedia&&window.AudioContext&&window.AudioWorkletNode
  const microphone=()=>navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true,channelCount:1},video:false})
  const release=stream=>stream?.getTracks().forEach(track=>track.stop())
  async function sample(ctx,stream,onFrame){
    await ctx.audioWorklet.addModule(base+'pcm-worklet.js')
    const src=ctx.createMediaStreamSource(stream)
    const node=new AudioWorkletNode(ctx,'voice-sampler',{outputChannelCount:[1]})
    let done
    node.port.onmessage=e=>{if(e.data===null)done?.();else onFrame(e.data,ctx.sampleRate)}
    src.connect(node);node.connect(ctx.destination)
    return {
      flush(){return new Promise(resolve=>{done=resolve;node.port.postMessage('flush');setTimeout(resolve,200)})},
      close(){node.port.onmessage=null;node.port.close();node.disconnect();src.disconnect()}
    }
  }

  // A single, detached player survives chat redraws. Revoke URLs on stop, navigation or logout.
  let playing=null,editor=null
  function stopPlayer(){
    const p=playing
    if(!p)return
    playing=null
    p.abort.abort()
    if(p.audio){p.audio.pause();p.audio.removeAttribute('src');p.audio.load()}
    if(p.url)URL.revokeObjectURL(p.url)
    if(p.local)speechSynthesis.cancel()
    updatePlayer()
  }
  function updatePlayer(){
    const p=playing
    for(const r of document.querySelectorAll('.voicePlayer')){
      const active=r.dataset.voiceId===p?.id,playingNow=active&&!p.audio?.paused
      const t=active?p.audio?.currentTime||0:0
      const progress=r.querySelector('input')
      progress.value=active?t:0
      r.querySelector('time').textContent=time(active&&t?t:Math.ceil(Number(progress.max)))
      const control=r.querySelector('button')
      const label=playingNow?'暂停语音':'播放语音'
      if(control.title!==label){
        control.title=label;control.setAttribute('aria-label',label)
        control.innerHTML=icon(playingNow?'pause':'play',15)
      }
      r.classList.toggle('voiceActive',!!active)
    }
    for(const r of document.querySelectorAll('.voiceSpeak')){
      const active=r.dataset.speak===p?.key
      const label=active?(p.loading?'合成中 · 取消':'停止朗读'):'朗读'
      if(r.textContent!==label){
        r.innerHTML=icon(active?'stop':'speaker',15)+'<span>'+label+'</span>'
        r.setAttribute('aria-label',active?label:'朗读 AI 回答')
      }
    }
  }
  function player(id,seconds){
    return `<div class="voicePlayer" data-voice-id="${esc(id)}">
      <button type="button" aria-label="播放语音" title="播放语音">${icon('play',15)}</button>
      <input type="range" min="0" max="${seconds}" step="0.01" value="0" aria-label="语音播放进度">
      <time>${time(Math.ceil(seconds))}</time></div>`
  }
  const card=f=>`<div class="voiceCard">${player(f.id,f.durationMs/1000)}<small>语音 · 仅讨论</small></div>`
  const listen=(scope,target,id)=>`<button type="button" class="voiceSpeak" data-speak="${scope}/${esc(target)}/${id}" aria-label="朗读 AI 回答">${icon('speaker',15)}<span>朗读</span></button>`
  function start(data){
    stopPlayer()
    const p=playing={abort:new AbortController(),...data}
    return p
  }
  async function playFile(id,offset){
    if(window.directVoice?.active())return toast('请先结束连续语音对话')
    if(window.voiceCall?.playing())return toast('请先打断正在进行的会议播报')
    if(editor?.recording)throw Error('录音中，请先停止录音')
    if(playing?.id===id){
      const a=playing.audio
      if(!a)return
      if(offset!=null)a.currentTime=offset
      else if(!a.paused)a.pause()
      else await a.play()
      updatePlayer()
      return
    }
    const p=start({id})
    let file
    if(id==='draft')file=editor?.item()?.file
    else{
      const r=await fetch(base+'file/'+id+'?preview',{signal:p.abort.signal,credentials:'same-origin'})
      if(!r.ok||r.headers.get('Content-Type')!=='audio/wav')throw Error('语音不可用或没有播放权限')
      file=await r.blob()
    }
    if(playing!==p||!file)return
    p.url=URL.createObjectURL(file)
    const a=p.audio=new Audio(p.url)
    a.ontimeupdate=updatePlayer
    a.onended=()=>{if(playing===p)stopPlayer()}
    if(offset!=null)a.currentTime=offset
    await a.play()
    updatePlayer()
  }
  async function readPart(p,req,part){
    // Only retry fetching an unplayed clip. Never resend a question, replay
    // audio, or retry a revoked grant / a changed conversation.
    const signal=p.abort.signal
    for(let attempt=0;;attempt++){
      signal.throwIfAborted()
      try{
        const r=await speechAPI('speech',JSON.stringify({...req,part}),signal)
        if(!r.ok){
          const body=await r.json().catch(()=>({}))
          throw Object.assign(Error(body?.error||'朗读暂不可用'),{status:r.status})
        }
        const count=Number(r.headers.get('X-Speech-Parts'))
        const file=await r.blob()
        if(file.size===0)throw Object.assign(Error('这段语音为空'),{name:'EncodingError'})
        const buffer=p.ctx?await p.ctx.decodeAudioData(await file.arrayBuffer()):null
        return {file,buffer,count}
      }catch(e){
        if(signal.aborted||attempt>=2||!(['TypeError','EncodingError'].includes(e.name)||[408,429,500,502,503,504].includes(e.status)))throw e
        await new Promise((resolve,reject)=>{
          const cancel=()=>{clearTimeout(timer);reject(signal.reason)}
          const timer=setTimeout(()=>{signal.removeEventListener('abort',cancel);resolve()},attempt?800:250)
          signal.addEventListener('abort',cancel,{once:true})
        })
      }
    }
  }
  async function speak(btn){
    if(window.directVoice?.active())return toast('请先结束连续语音对话')
    if(window.voiceCall?.playing())return toast('请先打断正在进行的会议播报')
    if(editor?.recording)throw Error('录音中，请先停止录音')
    const key=btn.dataset.speak
    if(playing?.key===key)return stopPlayer()
    const [scope,target,id]=key.split('/')
    const req={scope,id:Number(id),...(scope==='room'?{room:target}:{bot:Number(target)})}
    const p=start({key,loading:true})
    updatePlayer()
    await ready
    if(playing!==p)return
    if(!caps.tts){
      const local=window.speechSynthesis?.getVoices().find(v=>v.localService&&/^zh/i.test(v.lang))
      if(!local)throw Error('未找到本机中文语音，服务器也未启用朗读')
      const node=btn.closest('.message,.dmLine')?.querySelector('.msg,.said')?.cloneNode(true)
      node?.querySelectorAll('pre').forEach(block=>block.replaceWith('（详见文字）'))
      const body=node?.textContent?.replace(/https?:\/\/[^\s。，？！；、]+/gi,'（详见文字）')
      if(!body)throw Error('没有可朗读的文字')
      // Only local voices are eligible for this fallback. Enqueue one piece
      // at a time, so a stale end event after Stop cannot restart playback.
      const parts=body.match(/[\s\S]{1,95}?(?:[。？！?!；;\n]|\.(?=\s|$)|$)|[\s\S]{1,96}/gu)
      let index=0
      function next(){
        if(playing!==p)return
        if(index===parts.length)return stopPlayer()
        const u=new SpeechSynthesisUtterance(parts[index++])
        u.voice=local;u.lang=local.lang
        u.onend=next
        u.onerror=()=>{if(playing===p)stopPlayer()}
        speechSynthesis.speak(u)
      }
      p.local=true;p.loading=false
      next()
      updatePlayer()
      return
    }
    await playParts(p,req)
  }
  // A single player owns the whole answer. Only one subsequent clip can be
  // in flight. Stop cancels that request and releases every active media URL.
  async function playParts(p,req,beforePlay,progress){
    const signal=p.abort.signal
    try{
      let part=await readPart(p,req,0)
      if(playing!==p||beforePlay?.()===false)return
      const count=part.count
      if(!Number.isSafeInteger(count)||count<1)throw Error('语音分段无效')
      // Private calls already have a user-activated AudioContext. Each clip
      // goes to that same output, independently of the microphone track.
      const audio=p.ctx?null:(p.audio=new Audio())
      for(let index=0;index<count&&playing===p;index++){
        if(part.count!==count)throw Error('语音内容已变化，请查看文字')
        p.loading=false;updatePlayer()
        let next
        const started=()=>{
          if(playing!==p)return
          progress?.(index+1,count)
          if(index+1<count&&playing===p)next=readPart(p,req,index+1).catch(error=>({error}))
        }
        await new Promise((resolve,reject)=>{
          if(p.ctx){
            const source=p.ctx.createBufferSource()
            source.buffer=part.buffer
            source.connect(p.ctx.destination)
            const finish=()=>{
              signal.removeEventListener('abort',cancel)
              source.onended=null
              source.disconnect()
              resolve()
            }
            const cancel=()=>{finish();source.stop()}
            source.onended=finish
            signal.addEventListener('abort',cancel,{once:true})
            try{source.start();started()}
            catch(e){signal.removeEventListener('abort',cancel);source.onended=null;source.disconnect();reject(e)}
            return
          }
          if(p.url)URL.revokeObjectURL(p.url)
          p.url=URL.createObjectURL(part.file)
          audio.src=p.url
          const finish=error=>{
            signal.removeEventListener('abort',cancel)
            audio.onended=audio.onerror=null
            if(error)reject(error)
            else resolve()
          }
          const cancel=()=>finish()
          signal.addEventListener('abort',cancel,{once:true})
          audio.onended=cancel
          audio.onerror=()=>finish(Error('无法播放这段音频'))
          audio.play().then(started).catch(finish)
        })
        if(playing!==p||index+1===count)return
        if(!next)throw Error('未能播放下一段')
        p.loading=true;updatePlayer()
        part=await next
        if(playing!==p)return
        if(part.error)throw Object.assign(Error(part.error.message),{
          name:part.error.name,status:part.error.status,failedPart:index+2,totalParts:count})
      }
    }catch(e){
      if(playing===p)throw e
    }finally{if(playing===p)stopPlayer()}
  }
  function playFloor(req,beforePlay,progress,ctx){
    return playParts(start({floor:true,ctx}),req,beforePlay,progress)
  }
  function playError(e){
    if(e.name==='AbortError')return
    stopPlayer();toast(e.name==='NotAllowedError'?'浏览器暂停了音频，请允许播放后重试':e.message)
  }
  document.addEventListener('click',e=>{
    const btn=e.target.closest('.voicePlayer button,.voiceSpeak')
    if(!btn)return
    if(btn.dataset.speak)speak(btn).catch(playError)
    else playFile(btn.closest('.voicePlayer').dataset.voiceId).catch(playError)
  })
  document.addEventListener('change',e=>{
    if(e.target.matches('.voicePlayer input'))playFile(e.target.parentElement.dataset.voiceId,Number(e.target.value)).catch(playError)
  })

  function mount(input,rows,save,changed){
    editor?.destroy()
    const box=input.closest('.edit'),toggle=box.querySelector('.voiceButton')
    const panel=document.createElement('div')
    panel.className='voicePanel'
    panel.setAttribute('aria-label','语音消息')
    panel.hidden=true
    input.before(panel)
    const state=editor={item:()=>rows().find(f=>f.voice),destroy,recording:false}
    const alive=()=>!disposed&&state===editor&&input.isConnected
    let open=!!state.item(),disposed=false,busy='',job=null,signal=null,warning=''
    const close=()=>{if(playing?.id==='draft')stopPlayer()}
    function cancelCapture(){
      const j=job
      state.recording=false
      if(!j)return
      job=null
      clearTimeout(j.limit)
      j.capture?.close()
      release(j.source)
      j.context?.close().catch(()=>{})
    }
    function destroy(){
      disposed=true
      signal?.abort()
      close()
      cancelCapture()
    }
    function fitTranscript(){
      const transcript=panel.querySelector('.voiceText')
      if(!transcript)return
      transcript.style.height=''
      if(transcript.scrollHeight>transcript.clientHeight)transcript.style.height=transcript.scrollHeight+2+'px'
    }
    function show(){
      if(disposed)return
      const item=state.item()
      if(item)open=true
      panel.hidden=!open
      toggle.setAttribute('aria-expanded',String(open))
      if(!open){panel.innerHTML='';return}
      const cancel=`<button type="button" class="voiceCancel square" data-voice="cancel" aria-label="取消语音" title="取消语音">${icon('close')}</button>`
      const tool=(action,label,primary=false)=>`<button type="button" class="voiceTool${primary?' solid':''}" data-voice="${action}">${label}</button>`
      let html
      if(job&&state.recording){
        html=`<div class="voiceRow"><i class="recordDot"></i><b>录音中</b><time>0:00</time><meter aria-label="麦克风音量" min="0" max="1" value="0"></meter>
          ${tool('stop','结束录音',true)}${cancel}</div>`
      }else if(busy&&busy!=='transcribe'){
        html=`<div class="voiceRow"><b class="grow">${esc(busy)}</b>${cancel}</div>`
      }else if(item){
        html=`<div class="voiceRow">${player('draft',(item.file.size-44)/32000)}
          ${busy?'<span role="status">转写中…</span>':(caps.asr?tool('transcribe',item.recognized?'重新转写':'转文字',true):'')+(canRecord()?tool('again','重录'):'')}${cancel}</div>
          <textarea class="voiceText" maxlength="3800" rows="2" aria-label="语音转写" placeholder="${caps.asr?'可转文字并校对，也可手动填写':'手动填写想问 AI 的内容'}" ${busy?'readonly':''}>${esc(item.note||'')}</textarea>
          <small>${caps.asr?'点「转文字」仅发往本服务器。':''}发送后原音可回放，AI 只读文字，不能据此派工。</small>`
      }else{
        html=`<div class="voiceRow">${canRecord()?tool('record',icon('mic')+'开始录音',true):''}${tool('import','选择录音')}
          <input hidden type="file" accept="audio/*" aria-label="选择录音文件"><small class="grow">最多 60 秒</small>${cancel}</div>
          <small>${canRecord()?'录完先试听，点发送后才会出现在对话里。':'当前页面无法使用麦克风。请用 HTTPS 或 localhost，或选择已有录音。'}</small>`
      }
      panel.innerHTML=html+(warning?`<span class="voiceWarn" role="alert">${esc(warning)}</span>`:'')
      fitTranscript();updatePlayer()
    }
    state.clear=()=>{
      close();signal?.abort();signal=null;cancelCapture()
      busy='';open=false;warning=''
      show()
    }
    state.cancel=()=>{if(job){cancelCapture();busy='';warning='录音被中断，麦克风已关闭';show()}}
    state.validate=()=>{
      if(busy||job)throw Error('请先完成或取消录音和转写')
    }
    async function record(){
      if(window.voiceCall?.active())throw Error('正在语音通话，请先挂断再录音')
      stopPlayer()
      const j=job={}
      busy='请允许使用麦克风…';show()
      try{
        const ctx=j.context=new AudioContext()
        await ctx.resume()
        if(job!==j)return
        const source=await microphone()
        if(job!==j||!alive()){release(source);return}
        j.source=source;j.frames=[];j.length=0
        source.getAudioTracks()[0].onended=()=>{if(job===j)finish().catch(showError)}
        const capture=await sample(ctx,source,(frame,rate)=>{
          if(job!==j||!state.recording)return
          j.frames.push(frame);j.length+=frame.length
          panel.querySelector('time').textContent=time(j.length/rate)
          panel.querySelector('meter').value=Math.min(1,energy(frame)*6)
          if(j.length>=LIMIT*rate)finish().catch(showError)
        })
        if(job!==j||!alive()){capture.close();return}
        j.capture=capture
        j.limit=setTimeout(()=>finish().catch(showError),LIMIT*1000)
        busy='';state.recording=true;show()
      }catch(e){
        if(job!==j)return
        cancelCapture()
        throw Error(e.name==='NotAllowedError'?'麦克风权限被拒绝，可选择已有录音或继续打字':'麦克风不可用，请检查设备或选择已有录音')
      }
    }
    async function finish(){
      const j=job
      if(!j||!state.recording||busy)return
      busy='正在整理录音…'
      clearTimeout(j.limit)
      await j.capture.flush()
      if(job!==j||!alive())return
      const rate=j.context.sampleRate
      cancelCapture()
      show()
      const token=signal=new AbortController()
      const file=await resample(j.frames,rate)
      if(alive()&&signal===token&&!token.signal.aborted)put(file)
    }
    function put(file){
      busy='';warning=''
      save([{voice:true,file,note:''}])
      changed();show()
    }
    async function action(what){
      if(input.readOnly)return
      warning=''
      if(what==='cancel'){
        state.clearPending()
        return
      }
      if(what==='stop')return finish()
      if(busy)return
      if(what==='import')return panel.querySelector('input[type=file]').click()
      if(what==='record'||what==='again'){
        if(what==='again'&&state.item()?.note&&!confirm('重新录制会替换这段语音及转写，继续吗？'))return
        return record()
      }
      if(what==='transcribe'){
        const item=state.item()
        if(!item)return
        if(item.note&&!confirm('要用新的转写替换已填写的文字吗？'))return
        busy='transcribe';show()
        const controller=signal=new AbortController()
        const timer=setTimeout(()=>controller.abort('timeout'),35000)
        try{
          const note=await transcribe(item.file,controller.signal)
          if(!alive()||controller!==signal||item!==state.item())return
          item.note=note;item.recognized=true;changed()
        }finally{
          clearTimeout(timer)
          if(alive()&&signal===controller){busy='';signal=null;show()}
        }
      }
    }
    state.clearPending=()=>{
      const had=!!state.item()
      if(had)save([])
      state.clear()
      if(had)changed()
    }
    function showError(e){
      if(!alive()||!open||e.name==='AbortError')return
      busy='';warning=e.message||'语音处理超时，请重试';show()
    }
    state.blocksFiles=()=>!!(job||busy||state.item())
    state.hide=()=>{if(!state.blocksFiles()){open=false;show()}}
    toggle.onclick=()=>{
      if(window.directVoice?.active())return toast('请先结束连续语音对话，再单独录音')
      if(input.readOnly)return
      if(rows().length&&!state.item())return toast('请先发送或移除其他附件')
      if(open&&(state.item()||job||busy))return
      open=!open;warning='';show()
      if(open)ready.then(()=>{if(alive()&&!job&&!busy&&!state.item())show()})
    }
    panel.onclick=e=>{
      const button=e.target.closest('[data-voice]')
      if(button)action(button.dataset.voice).catch(showError)
    }
    panel.onchange=async e=>{
      if(e.target.type!=='file'||!e.target.files?.length||input.readOnly)return
      const file=e.target.files[0]
      const token=signal=new AbortController()
      busy='正在读取录音…';show()
      try{
        const audio=await convert(file)
        if(alive()&&signal===token&&!token.signal.aborted)put(audio)
      }catch(err){if(!token.signal.aborted)showError(err)}
    }
    panel.oninput=e=>{
      if(e.target.classList.contains('voiceText')&&state.item()){
        state.item().note=e.target.value;fitTranscript();changed()
      }
    }
    show()
  }
  function stop(){
    editor?.destroy();editor=null
    stopPlayer()
  }
  window.addEventListener('pagehide',stop)
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden)editor?.cancel?.()
  })
  return {button,mount,stop,stopPlayer,playFloor,card,listen,updatePlayer,icon,ready,canRecord,microphone,release,sample,resample,transcribe,sendAudio,energy,
    get caps(){return caps},get recording(){return !!editor?.recording},
    check(){editor?.validate()},clear(){editor?.clear()},busy(){return !!playing},
    blockFiles(){if(editor?.blocksFiles())return true;editor?.hide();return false}}
})()
