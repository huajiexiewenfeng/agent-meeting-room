// Runs on our own 40 ms mono packets only. No speech recognition or storage here.
// Without personal consent retain only counters, never pre-roll or voice samples.
function voiceGate({activity,complete,tooLong}){
  let frames=null,lead=[],speech=false,total=0,quiet=0,voiced=0,bits=0
  let noise=.002
  function reset(){
    if(speech)activity(false)
    frames=null;lead=[];speech=false;total=quiet=voiced=bits=0
  }
  function push(packet,rate,level,permitted){
    const threshold=Math.min(.035,Math.max(.009,noise*3))
    const loud=level>threshold
    if(!permitted){frames=null;lead=[]}
    if(!speech){
      if(!loud)noise=noise*.96+level*.04
      if(permitted){
        lead.push(packet)
        if(lead.length>9)lead.shift()
      }
      // Ignore a click or two. Keep 360 ms so the first syllable of the name survives.
      bits=((bits<<1)|Number(loud))&31
      const count=bits.toString(2).replaceAll('0','').length
      if(count<3)return
      speech=true;voiced=count;frames=permitted?lead:null;lead=[]
      activity(true)
      return
    }
    if(++total%40===0)activity(true)
    if(loud){quiet=0;voiced++}else quiet++
    if(frames){
      frames.push(packet)
      if(frames.length>600){
        // Never publish half a question on a long monologue.
        frames=null
        tooLong()
      }
    }
    if(quiet>=21){
      const result=voiced>=5&&frames
      reset()
      if(result)complete(result,rate)
    }
  }
  return {push,reset}
}
