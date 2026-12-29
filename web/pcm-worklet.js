// Send one mono packet approximately every 40 ms. Never echo input to speakers.
class VoiceSampler extends AudioWorkletProcessor {
  constructor(){
    super()
    this.frame=new Float32Array(Math.round(sampleRate*.04))
    this.pos=0
    this.port.onmessage=()=>{
      if(this.pos)this.port.postMessage(this.frame.slice(0,this.pos))
      this.pos=0
      this.port.postMessage(null)
    }
  }
  process(inputs){
    const input=inputs[0][0]
    if(!input)return true
    for(const value of input){
      this.frame[this.pos++]=value
      if(this.pos===this.frame.length){
        this.port.postMessage(this.frame)
        this.pos=0
      }
    }
    return true
  }
}
registerProcessor('voice-sampler',VoiceSampler)
