import {ease,rand,type Evening} from './sky.ts'
// His lids. A blink is down within 70 ms, and slower up again.
export const blink=.21,again=.30,quiet=1
const lid=(u:number)=>u<=0||u>=blink?0:u<.07?ease(0,.07,u):u<.10?1:1-ease(.10,blink,u)
const slot=4.1,under=.085                                // when it is quite shut
/** How far his lids are down, and whether he looks at the window: he looks up and back
    behind a shut lid, as eyes do. No other blink comes near those two. */
export class Eyes{
  shut=0;look=0
  constructor(evening:Evening,seed:number){this.evening=evening;this.seed=seed%83}
  private evening:Evening;private seed:number
  at(t:number){
    const {seed}=this,{looks,stays}=this.evening
    this.shut=this.look=0
    for(let k=Math.max(0,Math.floor(t/slot)-1);k<=Math.floor(t/slot);k++){
      if(rand(k*3.1+seed)<.20)continue
      const at=(k+.40+.55*rand(k*1.7+seed+.3))*slot,twice=rand(k*2.3+seed+.6)<.22,ends=at+(twice?again:0)+blink
      let near=false
      for(let i=0;i<2;i++)if(ends>looks[i]-quiet&&at<looks[i]+stays[i]+blink+quiet)near=true
      if(near)continue
      this.shut=Math.max(this.shut,lid(t-at),twice?lid(t-at-again):0)
    }
    for(let i=0;i<2;i++){
      const a=t-looks[i],b=a-stays[i]
      if(a<0||b>1)continue
      this.shut=Math.max(this.shut,lid(a),lid(b));if(a>=under&&b<under)this.look=1
    }
  }
}
