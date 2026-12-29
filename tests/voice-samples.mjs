// Deterministic 40 ms PCM inputs. No hardware, recorded voices or network.
export function packet(n,kind='speech',rate=48000){
  const samples=new Float32Array(Math.round(rate*.04))
  const level=[.035,.08,.11,.06,.025,.04,.09,.05][n%8]
  let seed=n+20
  for(let i=0;i<samples.length;i++){
    const t=2*Math.PI*i/rate
    const f=165+12*Math.sin(n*.75)
    seed=(Math.imul(seed,1664525)+1013904223)>>>0
    const noise=seed/2147483648-1
    if(kind==='speech')samples[i]=level*(Math.sin(f*t)+.5*Math.sin(2*f*t)+.32*Math.cos(4*f*t))+.001*noise
    if(kind==='quiet')samples[i]=.001*noise
    if(kind==='click')samples[i]=i===25 ? .9 : 0
    if(kind==='hum')samples[i]=.12*Math.sin(150*t)
    if(kind==='noise')samples[i]=noise*level
    if(kind==='burst')samples[i]=n%8<5 ? .24*noise:.1*Math.sin(285*t)+.04*noise
  }
  samples.index=n
  return samples
}
export function energy(data){
  return Math.sqrt(data.reduce((e,x)=>e+x*x,0)/data.length)
}
