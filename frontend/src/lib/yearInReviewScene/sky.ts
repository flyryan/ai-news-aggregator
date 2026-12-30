import type {Scene} from './data.ts'
// The fireworks: when, where, which. A seed gives the same evening again; no two seeds, and
// no two minutes of one evening, look the same.
export const sat=(x:number)=>x<0?0:x>1?1:x
export const ease=(a:number,b:number,x:number)=>{const u=sat((x-a)/(b-a));return u*u*(3-2*u)}
export const mix=(a:number,b:number,u:number)=>a+(b-a)*u
export const rand=(n:number)=>{const s=Math.sin(n*127.1+311.7)*43758.5453;return s-Math.floor(s)}
const flicker=(x:number)=>{const i=Math.floor(x),u=x-i;return mix(rand(i),rand(i+1),u*u*(3-2*u))}

// As light in a room (linear), and as the burning salt itself (as shown).
export const tones=[[1,.74,.32],[1,.90,.72],[1,.44,.52],[.38,.92,.95],[.45,1,.62]] as const
export const salts=[[1,.70,.28],[1,.90,.70],[1,.36,.48],[.30,.88,.88],[.42,1,.52]] as const
const [gold,white,rose,teal,green]=[0,1,2,3,4]
export const slots=8,lasts=5.2
// How early the next one is known: before it rises, and before a blink that would come too near.
const ahead=1.8
export class Evening{
  // One line for each shell that may still be seen.
  at=new Float64Array(slots).fill(-1e9);x=new Float32Array(slots);y=new Float32Array(slots);size=new Float32Array(slots)
  kind=new Uint8Array(slots);tone=new Uint8Array(slots);bright=new Float32Array(slots);seed=new Float32Array(slots);count=new Uint16Array(slots);rises=new Float32Array(slots)
  // When he looks at one of them, and for how long: the last two times.
  looks=new Float64Array(2).fill(-1e9);stays=new Float64Array(2)
  private n=0;private state=0;private next=0;private last=0;private before=0;private looked=0;private place=-1;private lastTone=-1
  private scene:Scene;private start:number
  constructor(scene:Scene,start:number){this.scene=scene;this.start=start;this.reset()}
  private reset(){this.at.fill(-1e9);this.n=0;this.state=(Math.imul(this.start|0,2654435761)^0x9e3779b9)>>>0;this.next=2.05;this.last=this.before=-9;this.looked=-2;this.looks.fill(-1e9);this.place=this.lastTone=-1}
  private roll(){let t=this.state=this.state+0x6d2b79f5|0;t=Math.imul(t^t>>>15,t|1);t^=t+Math.imul(t^t>>>7,t|61);return((t^t>>>14)>>>0)/4294967296}
  /** Everything that is in the air at t. */
  until(t:number){
    if(t<this.last-ahead)this.reset()
    while(this.next-ahead<=t)this.launch()
  }
  private launch(){
    const sky=this.scene.sky,i=this.n%slots,at=this.next,first=this.n===0
    this.n++
    // Where: seldom twice at the same place.
    let far=false
    const places=sky?.places
    if(places){
      let sum=0;for(const p of places)sum+=p.often
      let k=0
      for(let tries=0;tries<3;tries++){let r=this.roll()*sum;k=0;while(k<places.length-1&&(r-=places[k].often)>0)k++;if(k!==this.place)break}
      if(first)k=0
      this.place=k;const p=places[k];far=!!p.far
      this.x[i]=mix(p.x[0],p.x[1],this.roll());this.y[i]=mix(p.y[0],p.y[1],this.roll());this.size[i]=mix(p.size[0],p.size[1],first?.85:this.roll())
      const share=(this.size[i]-p.size[0])/(p.size[1]-p.size[0])
      this.bright[i]=far?mix(.10,.18,share):mix(.62,1,share)
    }else{this.x[i]=this.roll();this.bright[i]=first?.85:mix(.35,1,this.roll()**.7);this.size[i]=0;far=this.bright[i]<.5}
    // Which: mostly gold and warm white, as in the painting.
    let tone=gold
    for(let tries=0;tries<3;tries++){const r=this.roll();tone=r<.38?gold:r<.62?white:r<.77?rose:r<.90?teal:green;if(tone!==this.lastTone)break}
    if(first)tone=gold
    this.lastTone=tone
    const r=this.roll()
    const kind=far?0:first?1:tone===gold?(r<.55?1:r<.8?3:0):tone===white?(r<.6?3:0):(r<.55?2:0)
    this.tone[i]=tone;this.kind[i]=kind;this.at[i]=at;this.seed[i]=1+this.roll()*97;this.rises[i]=far?.7:mix(.85,1.1,this.roll())
    this.count[i]=far?34:Math.round((kind===1?60:kind===3?68:78)*mix(.85,1.1,this.roll())*Math.sqrt(places?Math.max(1,this.size[i]/(sky!.unit*.2)):1))
    // Now and then a big one makes him look, once it is there to be seen.
    const curious=this.roll(),long=this.roll()
    if(!far&&!first&&this.bright[i]>(places?.72:.6)&&at-this.looked>7&&curious<.6){
      this.looked=at;this.looks[0]=this.looks[1];this.stays[0]=this.stays[1];this.looks[1]=at+.20+.12*long;this.stays[1]=1.15+.7*long
    }
    // When: no beat. Sometimes two together, sometimes nothing for a while. Never three in a second.
    const g=this.roll(),q=this.roll()
    let gap=g<.24?mix(.38,.75,q):g<.80?mix(1.25,2.7,q):mix(3.2,5.4,q)
    if(at-this.before<1.7)gap=Math.max(gap,1.15)
    this.before=at;this.last=at;this.next=at+gap
  }
  /** How much light one burst gives, from its flash to the last ember. */
  light(i:number,t:number){
    const age=t-this.at[i]
    if(age<0||age>lasts)return 0
    const long=(this.kind[i]===1?1.2:.82)*(.62+.42*this.bright[i]),rise=.30+.70*ease(0,.11,age)
    const fall=Math.exp(-Math.max(0,age-.20)/long)*(1-ease(2.6*long,4.2*long,age))
    // The stars don't die all at once: the glow is uneven, the more the older it is.
    return this.bright[i]*rise*fall*(1-.22*ease(.3,1.1,age)*flicker(age*4.2+this.seed[i]*7))
  }
}
