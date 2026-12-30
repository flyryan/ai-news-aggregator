import {scenes,type Scene} from './data.ts'
import {quad,room,star,starVertex,parts,most} from './shaders.ts'
import {Evening,ease,lasts,mix,rand,salts,slots,tones} from './sky.ts'

export type SceneName=keyof typeof scenes
export type Options={
  scene:SceneName
  /** Folder of the picture files. */
  assetBase:string
  /** The clips behind the glass: play() and pause() take it along. */
  video?:HTMLVideoElement|null
  /** Called once if drawing has to end after all (context lost). Show the still picture again. */
  onfail?:(why:Error)=>void
  /** For tests: the same seed is the same evening. */
  seed?:number
  /** For tests: no clock and no observers, only at(). */
  still?:boolean
}
export type LiveScene={
  /** Goes on from where it stopped. Settles as video.play() does, so a refusal can be caught. */
  play():Promise<void>
  /** Freezes everything, clips included. */
  pause():void
  /** Call it if the size changed; it also notices by itself. */
  resize():void
  destroy():void
  /** Draws the moment t, in seconds. */
  at(t:number):void
  readonly time:number
}
const files=['plate','maps','bends','room','him','eyes'] as const
type Tex='base'|typeof files[number]

const picture=async(src:string)=>{
  const img=new Image();img.decoding='async';img.src=src
  await img.decode()
  return img
}
// A blink: the lid is down within 70 ms, and slower up again.
const lid=(u:number)=>u<=0||u>=.21?0:u<.07?ease(0,.07,u):u<.10?1:1-ease(.10,.21,u)
const slot=4.1
export function blinks(t:number,seed:number){
  let shut=0
  for(let k=Math.floor(t/slot)-1;k<=Math.floor(t/slot);k++){
    if(k<0||rand(k*3.1+seed)<.20)continue
    const at=(k+.40+.55*rand(k*1.7+seed+.3))*slot
    shut=Math.max(shut,lid(t-at))
    if(rand(k*2.3+seed+.6)<.22)shut=Math.max(shut,lid(t-at-.30))
  }
  return shut
}
// An ear flicks twice, quickly, and is still again.
const flick=(u:number)=>u<=0||u>.75?0:Math.sin(u*21)*Math.exp(-u*5.5)*ease(0,.05,u)
function twitch(t:number,seed:number,every:number){
  const k=Math.floor(t/every)
  return k<0||rand(k*5.3+seed)<.3?0:flick(t-(k+.25+.6*rand(k*7.9+seed))*every)
}
// In a little quicker than out, then a rest. At the start he is as painted.
function breathe(t:number){
  if(t<=0)return 0
  const u=t/4.1+.05*Math.sin(t*.23),f=u-Math.floor(u)
  return f<.42?ease(0,.42,f):1-ease(.46,.97,f)
}

/** Resolves when the first picture stands on the canvas. Rejects if it can't be drawn here. */
export async function createScene(canvas:HTMLCanvasElement,{scene:name,assetBase,video,onfail,seed=Math.floor(Math.random()*1e6),still=false}:Options):Promise<LiveScene>{
  const scene:Scene|undefined=scenes[name]
  if(!scene)throw new Error('no such scene')
  const dir=assetBase.replace(/\/$/,'')+'/',[W,H]=scene.size
  const pictures=await Promise.all([picture(dir+name+'.webp'),...files.map(f=>picture(dir+name+'-'+f+'.webp'))])
  const gl=canvas.getContext('webgl2',{alpha:true,premultipliedAlpha:true,antialias:false,depth:false,stencil:false,powerPreference:'low-power',failIfMajorPerformanceCaveat:!still})
  if(!gl)throw new Error('no WebGL 2')
  let ended=false,playing=false,seen=true,wanted=0,last=-1,time=0
  const drop:(()=>void)[]=[]
  function destroy(){
    if(ended)return
    ended=true;cancelAnimationFrame(wanted);for(const f of drop.splice(0))f()
  }
  const program=(vertex:string,fragment:string)=>{
    const p=gl.createProgram()!,both=[[gl.VERTEX_SHADER,vertex],[gl.FRAGMENT_SHADER,fragment]] as const
    const made=both.map(([type,text])=>{const s=gl.createShader(type)!;gl.shaderSource(s,text);gl.compileShader(s);gl.attachShader(p,s);return s})
    gl.bindAttribLocation(p,0,'corner');gl.linkProgram(p)
    if(!gl.getProgramParameter(p,gl.LINK_STATUS)){
      const why=made.map(s=>gl.getShaderInfoLog(s)).join('')+gl.getProgramInfoLog(p)
      for(const s of made)gl.deleteShader(s)
      gl.deleteProgram(p);throw new Error(why||'context lost')
    }
    for(const s of made)gl.deleteShader(s)
    drop.push(()=>gl.deleteProgram(p))
    const at:Record<string,WebGLUniformLocation>={}
    for(let i=0,n=gl.getProgramParameter(p,gl.ACTIVE_UNIFORMS) as number;i<n;i++){const u=gl.getActiveUniform(p,i)!.name;at[u.replace('[0]','')]=gl.getUniformLocation(p,u)!}
    return {p,at}
  }
  const texture=(img:HTMLImageElement,fine:boolean,premultiply:boolean)=>{
    const t=gl.createTexture();drop.push(()=>gl.deleteTexture(t))
    gl.bindTexture(gl.TEXTURE_2D,t)
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL,premultiply);gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL,gl.NONE)
    gl.texImage2D(gl.TEXTURE_2D,0,gl.RGBA8,gl.RGBA,gl.UNSIGNED_BYTE,img)
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_S,gl.CLAMP_TO_EDGE);gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_WRAP_T,gl.CLAMP_TO_EDGE)
    gl.texParameteri(gl.TEXTURE_2D,gl.TEXTURE_MIN_FILTER,fine?gl.LINEAR_MIPMAP_LINEAR:gl.LINEAR)
    if(fine)gl.generateMipmap(gl.TEXTURE_2D)
    return t
  }
  try{
    const order=['base',...files] as Tex[]
    const rooms=program(quad,room),stars=scene.sky?program(starVertex,star):undefined
    const tex=pictures.map((img,i)=>texture(img,order[i]!=='bends',i===0))
    const corners=gl.createBuffer(),array=gl.createVertexArray();drop.push(()=>{gl.deleteBuffer(corners);gl.deleteVertexArray(array)})
    gl.bindVertexArray(array);gl.bindBuffer(gl.ARRAY_BUFFER,corners);gl.bufferData(gl.ARRAY_BUFFER,new Float32Array([0,0,1,0,0,1,1,1]),gl.STATIC_DRAW)
    gl.enableVertexAttribArray(0);gl.vertexAttribPointer(0,2,gl.FLOAT,false,0,0)
    for(const [i,t] of tex.entries()){gl.activeTexture(gl.TEXTURE0+i);gl.bindTexture(gl.TEXTURE_2D,t)}
    // What never changes.
    const {at:r}=rooms,{tail,plant,chest,neck,ears,eye,sky,near}=scene
    for(const {p,at} of stars?[rooms,stars]:[rooms]){
      gl.useProgram(p)
      order.forEach((n,i)=>{if(at[n])gl.uniform1i(at[n],i)})
      gl.uniform2f(at.stage,W,H);gl.uniform4fv(at.box,scene.box);gl.uniform2fv(at.tailAt,tail.at);gl.uniform4fv(at.tailWay,tail.way)
    }
    gl.useProgram(rooms.p)
    gl.uniform4fv(r.hbox,scene.him);gl.uniform4fv(r.ebox,scene.eyes);gl.uniform1f(r.startsAt,scene.startsAt)
    gl.uniform2fv(r.plant,plant);gl.uniform2fv(r.ends,scene.ends??[W+1,W+2]);gl.uniform4fv(r.chest,chest);gl.uniform2fv(r.neck,neck);gl.uniform2fv(r.earA,ears[0]);gl.uniform2fv(r.earB,ears[1])
    gl.uniform4fv(r.eye,eye.flat());gl.uniform3fv(r.up,scene.up);gl.uniform3fv(r.down,scene.down);gl.uniform1f(r.lash,scene.lash);gl.uniform4fv(r.wide,scene.wide)
    gl.uniform4fv(r.window,sky?.window??[W,0,W*.3,H]);gl.uniform1f(r.unit,sky?.unit??1);gl.uniform2fv(r.near,near)
    if(stars&&sky){gl.useProgram(stars.p);gl.uniform1f(stars.at.unit,sky.unit);gl.uniform1f(stars.at.foot,sky.foot)}

    const evening=new Evening(scene,seed),glow=new Float32Array(most*4),from=new Float32Array(most*4),one=new Float32Array(3),two=new Float32Array(3)
    let left=0,right=1,scale=0
    const measure=()=>{
      // As many pixels as the screen has there, never more than the painting.
      const wide=canvas.clientWidth||W,s=Math.min(1,wide*(globalThis.devicePixelRatio||1)/W),w=Math.max(1,Math.round(W*s)),h=Math.max(1,Math.round(H*s))
      if(w===canvas.width&&h===canvas.height&&scale)return false
      canvas.width=w;canvas.height=h;scale=w/W
      const fine=Math.max(0,Math.log2(1/scale)-.12),rough=Math.max(0,Math.log2(scene.roomScale/scale))
      gl.viewport(0,0,w,h)
      gl.useProgram(rooms.p);gl.uniform2f(r.canvas,w,h);gl.uniform1f(r.scale,scale);gl.uniform1f(r.mapsLod,fine)
      gl.uniform4f(r.lods,fine,fine,rough,.5*2**rough/(H*scene.roomScale))
      if(stars&&sky){gl.useProgram(stars.p);gl.uniform1f(stars.at.mapsLod,fine);gl.uniform1f(stars.at.thick,Math.max(sky.thick,.62/scale))}
      return true
    }
    const draw=(t:number)=>{
      if(!scale)measure()
      evening.until(t)
      one.fill(0);two.fill(0);glow.fill(0)
      for(let i=0;i<slots;i++){
        const v=evening.light(i,t)
        if(v<=.0015)continue
        const age=t-evening.at[i],tone=tones[evening.tone[i]],hot=.08+.45*Math.exp(-age*4.5),x=evening.x[i],y=evening.y[i]
        const w=sky?ease(sky.turn[0],sky.turn[1],x):ease(.35,.65,x),p=v*scene.power
        for(let k=0;k<3;k++){const c=mix(tone[k],1,hot)*p;one[k]+=c*w;two[k]+=c*(1-w);glow[i*4+k]=mix(tone[k],1,hot)*v}
        glow[i*4+3]=v;from[i*4]=x;from[i*4+1]=y;from[i*4+2]=age;from[i*4+3]=evening.size[i]
      }
      gl.disable(gl.BLEND)
      const l=Math.max(0,Math.floor(left*canvas.width)-2),e=Math.min(canvas.width,Math.ceil(right*canvas.width)+2)
      gl.enable(gl.SCISSOR_TEST);gl.scissor(l,0,Math.max(1,e-l),canvas.height)
      gl.useProgram(rooms.p)
      gl.uniform3fv(r.one,one);gl.uniform3fv(r.two,two);gl.uniform4fv(r.glow,glow);gl.uniform4fv(r.from,from);gl.uniform1f(r.old,t)
      const on=ease(0,3.5,t),now=breathe(t),later=breathe(t-.32),last1=breathe(t-.62)
      gl.uniform2f(r.breath,now*scene.breath,later*scene.breath)
      gl.uniform4f(r.head,scene.nod*(later+.35*Math.sin(t*.61)*on),.17*twitch(t,seed%97+.7,13.7),.17*twitch(t,seed%89+2.1,10.3),scene.hair*((last1-now)*.9+.35*Math.sin(t*.83)*on))
      const swayA=scene.tail.sway*on*(Math.sin(t*.74)*.8+Math.sin(t*1.93+1.1)*.2),swayB=scene.tail.sway*1.5*on*(Math.sin(t*.74-.9)*.8+Math.sin(t*1.93)*.25)
      gl.uniform2f(r.tail,swayA,swayB);gl.uniform1f(r.blink,blinks(t,seed%83))
      gl.drawArrays(gl.TRIANGLE_STRIP,0,4)
      if(stars){
        const s=stars.at
        gl.enable(gl.BLEND);gl.blendFuncSeparate(gl.ONE,gl.ONE_MINUS_SRC_COLOR,gl.ZERO,gl.ONE)
        gl.useProgram(stars.p);gl.uniform2f(s.tail,swayA,swayB)
        for(let i=0;i<slots;i++){
          const age=t-evening.at[i],rises=evening.rises[i]
          if(age<=-rises||age>lasts)continue
          const c=salts[evening.tone[i]],up=age<0
          gl.uniform2f(s.centre,evening.x[i],evening.y[i]);gl.uniform1f(s.age,up?age+rises:age+.03);gl.uniform1f(s.size,evening.size[i]);gl.uniform1f(s.kind,evening.kind[i])
          gl.uniform1f(s.seed,evening.seed[i]);gl.uniform1f(s.count,evening.count[i]);gl.uniform1f(s.rising,up?1:0);gl.uniform1f(s.rises,rises);gl.uniform3f(s.hue,c[0],c[1],c[2])
          gl.drawArraysInstanced(gl.TRIANGLE_STRIP,0,4,up?parts:parts*evening.count[i])
        }
      }
    }
    const lost=(e:Event)=>{e.preventDefault();if(!ended){destroy();onfail?.(new Error('WebGL context lost'))}}
    canvas.addEventListener('webglcontextlost',lost);drop.push(()=>canvas.removeEventListener('webglcontextlost',lost))

    // Runs only while it is wanted, on screen and in the tab in front.
    const runs=()=>playing&&seen&&!document.hidden&&!ended
    const tick=(now:number)=>{
      wanted=0
      if(!runs())return
      if(last<0)last=now
      // Sixty pictures a second are enough on faster screens too.
      if(now-last>=10.5||now===last){time+=Math.min(.1,(now-last)/1000);last=now;draw(time)}
      wanted=requestAnimationFrame(tick)
    }
    const wake=()=>{
      if(runs()){if(!wanted){last=-1;wanted=requestAnimationFrame(tick)}if(video?.paused&&!still)video.play().catch(()=>{})}
      else{cancelAnimationFrame(wanted);wanted=0;if(video&&!video.paused&&!still)video.pause()}
    }
    const resize=()=>{if(!ended&&measure()&&!wanted)draw(time)}
    if(!still){
      const watch=new IntersectionObserver(entries=>{
        const e=entries[entries.length-1],b=e.boundingClientRect,i=e.intersectionRect
        seen=e.isIntersecting
        if(seen&&b.width>0&&i.width>0){
          // A phone shows a part of the picture: only that is drawn.
          const a=(i.left-b.left)/b.width,z=(i.right-b.left)/b.width,wider=a<left-.001||z>right+.001
          left=a;right=z;if(wider&&!wanted)draw(time)
        }
        wake()
      })
      watch.observe(canvas);drop.push(()=>watch.disconnect())
      const sized=new ResizeObserver(()=>{left=0;right=1;resize();watch.unobserve(canvas);watch.observe(canvas)});sized.observe(canvas);drop.push(()=>sized.disconnect())
      document.addEventListener('visibilitychange',wake);drop.push(()=>document.removeEventListener('visibilitychange',wake))
    }
    drop.push(()=>{canvas.width=canvas.height=1})
    measure();draw(0)
    if(gl.isContextLost()||gl.getError())throw new Error('WebGL failed')
    return {
      play(){
        if(ended)return Promise.resolve()
        playing=true;const p=video&&seen&&!document.hidden?video.play():undefined;wake()
        return p??Promise.resolve()
      },
      pause(){playing=false;wake();video?.pause()},
      resize,destroy(){playing=false;destroy()},
      at(t){time=t;draw(t)},
      get time(){return time}
    }
  }catch(e){destroy();throw e}
}
