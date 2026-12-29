// A second check for ASR-only non-speech labels. Never interpret an original
// recording as text, and never filter text someone typed on purpose.
function voiceTranscript(value){
  const words=String(value??'').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]+/gu,'')
  return !!words&&!/^(?:[嗯呃唔啊额咳哼]+|咳嗽声?|清嗓(?:子|声)?|噪音|背景音|杂音|静音|无语音|cough(?:ing|s)?|throatclearing|noise|silence|music|sneeze)$/.test(words)
}

// Reduce a 40 ms packet to a few statistics. Periodicity distinguishes voiced
// syllables from most bursts of air. No words or audio leave this function.
function voiceFeatures(packet,rate,level){
  const stride=Math.max(1,Math.floor(rate/8000))
  const n=Math.floor(packet.length/stride),hz=rate/stride
  const x=new Float32Array(n)
  let mean=0,peak=0
  for(let i=0;i<n;i++){
    let sum=0
    for(let k=0;k<stride;k++)sum+=packet[i*stride+k]
    x[i]=sum/stride
    mean+=x[i]
    peak=Math.max(peak,Math.abs(x[i]))
  }
  mean/=n
  let energy=0
  for(let i=0;i<n;i++){
    x[i]-=mean
    energy+=x[i]*x[i]
  }
  const low=Math.floor(hz/420),high=Math.min(Math.floor(hz/72),Math.floor(n/2))
  let best=0,period=0,left=energy,right=energy
  for(let lag=1;lag<=high;lag++){
    left-=x[n-lag]*x[n-lag]
    right-=x[lag-1]*x[lag-1]
    if(lag<low)continue
    let sum=0
    for(let j=lag;j<n;j++)sum+=x[j]*x[j-lag]
    const score=sum/Math.sqrt(Math.max(1e-16,left*right))
    if(score>best){best=score;period=lag}
  }
  return {level,pitch:period?hz/period:0,tone:best,crest:peak/level}
}

// A short, clear interruption needs stronger evidence than a full sentence.
// A single spike, a steady tone or several disconnected clicks don't qualify.
function voicePattern(frames){
  let active=0,voiced=0,pairs=0,first=-1,last=-1,high=0,low=Infinity,crest=0,clear=0,strong=0
  for(let i=frames.length-1;i>=0;i--){
    const f=frames[i]
    if(!f){
      if(!frames[i-1])break
      continue
    }
    active++
    if(f.tone<.6)continue
    low=Math.min(low,f.level)
    high=Math.max(high,f.level)
    crest=Math.max(crest,f.crest)
    if(last<0)last=i
    first=i
    voiced++
    if(f.tone>.85)clear++
    if(f.tone>.93)strong++
    const prev=frames[i-1]
    if(prev?.tone>=.6&&Math.abs(1-f.pitch/prev.pitch)<.22)pairs++
  }
  if(active<5||voiced<4||last-first<4||high<low*1.35||crest<1.7)return false
  // A decaying click or cough may ring at a perfectly consistent pitch.
  // Require several voiced frames at comparable levels, not just its tail.
  let sustained=0
  for(let i=first;i<=last;i++){
    const f=frames[i]
    if(f?.tone>=.6&&f.level>=high*.15)sustained++
  }
  if(sustained<4)return false
  return (clear>=3&&strong>=2&&pairs>=2)||(active>=8&&clear>=2&&strong>=1&&pairs>=1)||
    (active>=11&&clear>=3&&pairs>=2&&voiced>=6)
}

// Only opted-in microphones buffer PCM. An unarmed mic can indicate someone
// is speaking locally, but it cannot offer any part of that speech for upload.
function voiceGate({activity,complete,tooLong,maxSeconds=()=>24}){
  const levels=[]
  let frames=null,lead=[],features=[],speech=false,total=0,quiet=0,background=.006
  function reset(){
    const wasSpeaking=speech
    frames=null;lead=[];features=[];speech=false;total=quiet=0
    if(wasSpeaking)activity(false)
  }
  function push(packet,rate,level,permitted,playback=false){
    const threshold=Math.min(.035,Math.max(playback ? .013 : .005,background))
    const loud=level>threshold
    if(!permitted){frames=null;lead=[]}
    if(!speech){
      // The quietest 40 ms in the last 640 ms estimates the background,
      // even in a noisy room. Freeze this estimate while someone speaks.
      levels.push(level)
      if(levels.length>16)levels.shift()
      if(levels.length>=6)background=Math.min(...levels)*1.45
      if(permitted){
        lead.push(packet)
        if(lead.length>25)lead.shift()
      }
      // Save enough pre-roll for the first name while confirming a voice.
      features.push(loud?voiceFeatures(packet,rate,level):null)
      if(features.length>14)features.shift()
      if(!loud||!voicePattern(features))return
      speech=true
      frames=permitted?lead:null
      lead=[];features=[]
      activity(true)
      return
    }
    if(++total%40===0)activity(true)
    // A fan, DC hum or keyboard must not keep the floor forever after speech.
    const f=loud&&voiceFeatures(packet,rate,level)
    quiet=f&&f.tone>=.48&&f.crest>=1.55?0:quiet+1
    if(frames){
      frames.push(packet)
      if(frames.length>maxSeconds()*25){
        // Never publish half a question on a long monologue.
        frames=null
        tooLong()
      }
    }
    if(quiet>=21){
      const result=frames
      reset()
      if(result)complete(result,rate)
    }
  }
  return {push,reset}
}
