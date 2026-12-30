// Everything is in pixels of the shipped picture, from its upper left corner.
// The light stays linear until the last line.
const head=/* glsl */`#version 300 es
precision highp float;
uniform sampler2D maps;uniform vec4 box;uniform float mapsLod;
uniform vec2 tailAt;uniform vec4 tailWay;uniform vec2 tail;
vec2 turn(vec2 p,vec2 c,float a){vec2 d=p-c;float s=sin(a),k=cos(a);return c+vec2(k*d.x-s*d.y,s*d.x+k*d.y);}
// From a place on the screen back to the painting. The tail bends: held at its root and
// where it lies on something, the further out the more, and its tip comes later.
vec2 toTail(vec2 p){
  float r=length(p-tailAt),free=smoothstep(tailWay.z,tailWay.w,p.y);
  return turn(p,tailAt,-free*(tail.x*smoothstep(0.,tailWay.x,r)+tail.y*smoothstep(tailWay.x*.5,tailWay.y,r)));
}
vec3 map(vec2 p){vec2 q=(p-box.xy)/box.zw;vec2 i=step(vec2(0.),q)*step(q,vec2(1.));return textureLod(maps,q,mapsLod).rgb*i.x*i.y;}
`
export const most=8
export const quad=/* glsl */`#version 300 es
in vec2 corner;void main(){gl_Position=vec4(corner*2.-1.,0.,1.);}`
export const room=head+/* glsl */`
out vec4 color;
uniform sampler2D base,plate,bends,room,him,eyes;
uniform vec2 stage,canvas;uniform vec4 hbox,ebox,lods;uniform float startsAt,scale;
uniform vec2 plant,ends;uniform vec4 chest;uniform vec2 breath;            // now, and a little later
uniform vec2 neck,earA,earB;uniform vec4 head;                        // nod, ears, hair
uniform vec4 eye[2];uniform vec3 up[2],down[2];uniform vec4 wide[2];uniform float blink,lash,look;uniform vec3 wash;
uniform vec3 one,two;uniform vec4 glow[${most}],from[${most}];uniform vec4 window;uniform float old,unit;uniform vec2 near;
vec3 linear(vec3 c){return mix(c/12.92,pow((c+.055)/1.055,vec3(2.4)),step(.04045,c));}
vec3 screen(vec3 c){return mix(c*12.92,1.055*pow(max(c,0.),vec3(1./2.4))-.055,step(.0031308,c));}
float hash(vec2 p){p=fract(p*vec2(.1031,.1030));p+=dot(p,p.yx+33.33);return fract((p.x+p.y)*p.x);}
float noise(vec2 p){vec2 i=floor(p),f=fract(p);f=f*f*(3.-2.*f);return mix(mix(hash(i),hash(i+vec2(1,0)),f.x),mix(hash(i+vec2(0,1)),hash(i+1.),f.x),f.y);}
vec4 painted(vec2 p){return textureLod(base,p/stage,lods.x);}
vec3 behind(vec2 p){return textureLod(plate,(p-box.xy)/box.zw,lods.y).rgb;}
// He breathes: from what he leans on upwards, his chest a little wider, his head after it.
vec2 toBody(vec2 p){
  float free=smoothstep(plant.x,plant.y,p.y)*(1.-smoothstep(ends.x,ends.y,p.x));
  vec3 w=textureLod(bends,(p-box.xy)/box.zw,0.).rgb;
  p.y+=mix(breath.x,breath.y,w.r)*free;
  vec2 c=(p-chest.xy)/chest.zw;p.x-=c.x*breath.x*.75*exp(-dot(c,c)*1.4);
  p=turn(p,neck,-head.x*w.r);
  bool a=p.x<(earA.x+earB.x)*.5;p=turn(p,a?earA:earB,-(a?head.y:head.z)*w.g);
  p.x-=head.w*w.b;p.y+=abs(head.w)*.2*w.b;
  return p;
}
// The lid is an edge that comes down over the eye, with its line of lashes on it. What
// it leaves above itself is the skin of the closed eye.
vec3 lids(vec2 q,vec3 open){
  if(blink<=0.&&look<=0.)return open;
  vec3 c=open;vec2 at=(q-ebox.xy)/ebox.zw*vec2(1.,.5);float z=max(0.,lods.x);
  // The lower half of that picture: his eyes on the window. Only what lies under the lashes.
  vec3 away=look>0.?textureLod(eyes,vec2(at.x,clamp(at.y,0.,.485)+.5),z).rgb:open;
  for(int i=0;i<2;i++){
    vec2 m=(q-eye[i].xy)/eye[i].zw;float here=1.-smoothstep(.76,1.,dot(m,m));
    if(here<=0.)continue;
    open=mix(c,away,look*smoothstep(-.4,.8,q.y-dot(up[i],vec3(1.,m.x,m.x*m.x))));
    if(blink<=0.){c=mix(c,open,here);continue;}
    vec3 way=mix(up[i],down[i],blink);float u=m.x,y=dot(way,vec3(1.,u,u*u)),steep=(way.y+2.*way.z*u)/eye[i].z,off=(q.y-y)/sqrt(1.+steep*steep);
    vec3 shut=textureLod(eyes,vec2(at.x,min(at.y,.485)),z).rgb;
    vec2 ends=mix(wide[i].xy,wide[i].zw,blink);
    float along=(u-ends.x)/(ends.y-ends.x),thick=lash*smoothstep(0.,.22,along)*smoothstep(1.,.78,along);
    float covered=smoothstep(.7,-.7,off),low=dot(down[i],vec3(1.,u,u*u));
    // The shut lashes aren't there yet while it is on its way.
    float tip=lash*(2.4+3.6*smoothstep(.45,.75,abs(u)));
    covered*=1.-smoothstep(low-tip,low-tip+lash,q.y)*(1.-smoothstep(.7,.95,blink));
    vec3 e=mix(open,shut,covered*smoothstep(0.,.12,blink));
    e=mix(e,vec3(.055,.040,.040),smoothstep(thick+.6,thick-.6,abs(off))*step(.05,thick)*smoothstep(0.,.12,blink));
    // At the very end the cheek comes up to meet it.
    c=mix(c,mix(e,shut,smoothstep(.90,.99,blink)),here);
  }
  return c;
}
void main(){
  vec2 p=vec2(gl_FragCoord.x,canvas.y-gl_FragCoord.y)/scale;
  vec4 c=painted(p);float a=c.a;vec3 light1=vec3(0.),light2=vec3(0.);float sky=0.,him1=0.;
  vec2 r=vec2((p.x-startsAt)/(stage.x-startsAt),p.y/stage.y);
  bool lit=dot(one+two,vec3(1.))>0.;
  if(lit&&r.x>0.){
    r.y=clamp(r.y,lods.w,1.-lods.w)*.5;light1=textureLod(room,r,lods.z).rgb;light2=textureLod(room,r+vec2(0.,.5),lods.z).rgb;
  }
  vec2 in1=step(box.xy,p)*step(p,box.xy+box.zw);
  if(in1.x*in1.y>0.){
    vec3 m=map(p);vec2 t=toTail(p),b=toBody(p);
    float mt=map(t).g,mb=map(b).r;sky=m.b*(1.-mt)*(1.-mb);
    // The fireworks of the painting are the first ones to go out: they sink a little and flicker.
    vec3 back=behind(p);
    float hidden=smoothstep(.9,1.,max(m.r,m.g));
    c.rgb=mix(c.rgb,back,hidden);
    if(m.b>0.&&old>0.){
      vec2 s=p-vec2(0.,unit*.030*old*old);float where=hash(floor(s/2.5)),live=(1.-smoothstep(.2+.9*where,.9+1.7*where,old))*mix(1.,.45+.9*hash(floor(s/2.)+floor(old*16.)),smoothstep(.1,.5,old));
      vec3 was=max(painted(s).rgb-behind(s),0.)*map(s).b;
      c.rgb=mix(c.rgb,mix(painted(p).rgb,back+was*live,smoothstep(0.,.12,old)),m.b*(1.-hidden));
    }
    c.rgb=mix(c.rgb,painted(t).rgb,mt);c.rgb=mix(c.rgb,lids(b,painted(b).rgb),mb);
    if(lit){
      vec2 q=(t-hbox.xy)/hbox.zw*vec2(1.,.5);if(mt>0.&&q.x>0.&&q.x<1.&&q.y>0.&&q.y<.5){light1=mix(light1,textureLod(him,q,lods.x).rgb,mt);light2=mix(light2,textureLod(him,q+vec2(0.,.5),lods.x).rgb,mt);}else{light1*=1.-mt;light2*=1.-mt;}
      q=(b-hbox.xy)/hbox.zw*vec2(1.,.5);if(mb>0.&&q.x>0.&&q.x<1.&&q.y>0.&&q.y<.5){light1=mix(light1,textureLod(him,q,lods.x).rgb,mb);light2=mix(light2,textureLod(him,q+vec2(0.,.5),lods.x).rgb,mb);}else{light1*=1.-mb;light2*=1.-mb;}
      him1=max(mt,mb);
    }
  }
  if(!lit){color=c;return;}
  vec3 own=linear(c.rgb/max(a,.01)),more=3.*(light1*light1*one+light2*light2*two);
  // Every wall gives a little of it back.
  float close=exp(-length((p-window.xy)/window.zw));
  more+=own*(one+two)*(near.x+near.y*close)*(1.-sky);
  // What comes through the window also lies softly on him, on the side he turns to it.
  more+=own*(one+two)*him1*wash.z*smoothstep(wash.x,wash.y,p.x);
  if(sky>0.){
    vec3 air=vec3(0.);
    for(int i=0;i<${most};i++){
      if(glow[i].a<=0.)continue;
      vec2 d=(p-from[i].xy)/unit;float l=length(d),age=from[i].z,R=from[i].w/unit,h=l/R;
      // It breaks: for a moment it is all light. Then its smoke hangs there, lit from inside.
      air+=mix(glow[i].rgb,vec3(glow[i].a),.6)*exp(-age*10.)*(2.6*exp(-h*h*34.)+.75*exp(-h*h*5.));
      air+=glow[i].rgb*(.10*exp(-l*5.)+.10*exp(-h*h*1.3));
      vec2 s=(d-vec2(.014*age,-.003*age))/(R*(.40+.34*age));
      float puff=noise(s*1.9+from[i].xy)*.6+noise(s*4.3+3.)*.4,wall=smoothstep(1.,.1,length(s)+1.1*(puff-.5));
      air+=wall*(.2+puff)*exp(-dot(s,s)*1.7)*smoothstep(.05,.5,age)*glow[i].rgb*.20;
    }
    more=mix(more,air,sky);
  }
  vec3 lights=screen(1.-(1.-own)*exp(-more));
  // In the glass of the television there is only its reflection.
  color=vec4(lights*a+(1.-a)*screen(1.-exp(-more))*.8,a);
  color.rgb+=(hash(gl_FragCoord.xy)-.5)/255.;color.rgb=clamp(color.rgb,0.,1.);
}`

// One quad for a piece of every star's way. All of it follows from the age of the burst,
// so a moment can be drawn again exactly. The way of the film's own fireworks.
export const parts=8
export const starVertex=/* glsl */`#version 300 es
precision highp float;
in vec2 corner;out vec2 at;out vec4 tint;out vec2 px;out float tip;
uniform vec2 stage,centre;uniform float age,size,kind,seed,count,rising,rises,foot,unit,thick;uniform vec3 hue;
const float parts=${parts}.;
float h(float n){return fract(sin(n*12.9898+seed*4.137)*43758.5453);}
vec2 path(vec3 v,float t,float drag,float fall){float e=(1.-exp(-drag*t))/drag;return v.xy*e+unit*vec2(.0035*t*t,fall*(t-e)/drag);}
void main(){
  float id=float(gl_InstanceID),i=floor(id/parts),k=id-i*parts;vec2 a,b;float width,shine;vec3 c=hue;
  if(rising>0.){
    // On its way up: a thread of light that leans and slows.
    float q=age/rises,u0=clamp(q-.09*(parts-k)/parts,0.,1.),u1=clamp(q-.09*(parts-k-1.)/parts,0.,1.);
    vec2 from=vec2(centre.x+(foot-centre.y)*.12*sin(seed*7.),foot);
    float e0=1.-pow(1.-u0,1.9),e1=1.-pow(1.-u1,1.9);
    a=mix(from,centre,e0)+vec2(unit*.003*sin(u0*17.+seed),0.);b=mix(from,centre,e1)+vec2(unit*.003*sin(u1*17.+seed),0.);
    width=thick*.72;shine=.85*(1.-smoothstep(.78,1.,q))*smoothstep(0.,.08,q)*pow((k+1.)/parts,1.6)*(.75+.25*h(floor(age*24.)));c=vec3(1.,.78,.46);
  }else{
    // Even on a sphere, a little disturbed.
    float z=1.-2.*(i+.5)/count,r=sqrt(1.-z*z),phi=i*2.39996+h(i)*.5;
    vec3 v=vec3(cos(phi)*r,z,sin(phi)*r)*(.88+.20*h(i+7.));
    float drag=2.5,fall=.085,life=1.75,long1=.34,willow=step(.5,kind)*step(kind,1.5),crackle=step(2.5,kind);
    if(kind>2.5){drag=1.9;fall=.11;life=2.1;long1=.62;}
    else if(kind>1.5){drag=2.2;fall=.065;life=1.7;long1=.28;if(h(i+11.)<.24){v*=.40;c=mix(hue,vec3(1.,.86,.55),.9);}}
    else if(kind>.5){drag=1.35;fall=.17;life=3.1;long1=1.15;v.y-=.10;}
    life*=.72+.45*h(i+3.);
    // Some burn on: last sparks that sink through the smoke.
    float ember=step(h(i+23.),.26)*(1.-willow);life*=1.+1.1*ember;fall*=1.+.5*ember;
    vec3 w=v*size*drag*1.04;
    float back=long1*min(1.,age/long1),t0=max(0.,age-back*(parts-k)/parts),t1=max(0.,age-back*(parts-k-1.)/parts);
    a=centre+path(w,t0,drag,fall);b=centre+path(w,t1,drag,fall);
    float q=(k+1.)/parts;
    shine=smoothstep(0.,.05,age)*(1.-smoothstep(life*.5,life,age))*(1.+1.6*exp(-age*6.));
    if(willow>.5){
      float glitter=.45+.9*h(i*3.1+k+floor(t1*15.+h(i)*9.));
      shine*=mix(.12,1.,q*q)*mix(glitter,1.,q*q*q);
      c=mix(vec3(1.,.42,.12),c,smoothstep(0.,.85,q)*(1.-.5*smoothstep(1.,2.8,age)));
    }else{
      shine*=1.15*pow(q,mix(1.7,1.1,crackle));
      float late=smoothstep(life*.45,life*.85,age);
      shine*=mix(1.,.35+1.1*step(.5,h(i+floor(age*18.+h(i)*3.)*1.7)),late*.75);
      // Each of its stars goes to pieces with a small light of its own.
      float snap=life*(.55+.35*h(i+31.)),since=age-snap;
      shine+=crackle*step(parts-1.5,k)*step(0.,since)*2.2*exp(-since*26.);c=mix(c,vec3(1.,.97,.88),crackle*smoothstep(-.02,.02,since));
    }
    c=mix(c,vec3(1.,.96,.88),exp(-age*4.5)*.8*q);
    c=mix(c,vec3(1.,.60,.28),ember*smoothstep(.9,1.9,age)*.7);
    width=thick*(.55+.45*smoothstep(.02,.35,age))*(1.-.35*smoothstep(.3,1.8,age))*(.55+.45*q)*(willow>.5?.85:1.);
  }
  vec2 along=b-a;float l=length(along);vec2 d=l>1e-3?along/l:vec2(1.,0.),n=vec2(-d.y,d.x);
  tip=step(parts-1.5,k)*(rising>0.?.4:1.);
  // Only the last part has a round head, or every joint would show as a bead.
  float head=step(parts-1.5,k),soft=width*4.,cap=soft*head;
  px=mix(a,b+d*cap,corner.x)+n*(corner.y*2.-1.)*soft;
  at=vec2(corner.x*(l+cap),(corner.y*2.-1.)*soft)/width;tint=vec4(c*shine,l/width);
  gl_Position=vec4(px.x/stage.x*2.-1.,1.-px.y/stage.y*2.,0.,1.);
}`
export const star=head+/* glsl */`
in vec2 at,px;in vec4 tint;in float tip;out vec4 color;
void main(){
  float x=max(0.,at.x-tint.w),r=length(vec2(x,at.y)),end=length(at-vec2(tint.w,0.));
  float line=exp(-r*r*1.5)+.13*exp(-r*r*.22)+tip*(1.1*exp(-end*end*.6)+.16*exp(-end*end*.14));
  color=vec4(tint.rgb*line*map(px).b*(1.-map(toTail(px)).g),0.);
}`
