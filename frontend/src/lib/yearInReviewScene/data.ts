// What makes one scene different from the next. Pixels of the shipped picture.
export type Box=readonly [x:number,y:number,w:number,h:number]
type Two=readonly [number,number]
export type Scene={
  size:Two                    // of the shipped picture
  startsAt:number             // left of this x there is never any light
  box:Box,him:Box,eyes:Box    // where the made pictures lie
  roomScale:number
  tail:{at:Two,way:readonly [number,number,number,number],sway:number}
  ends?:Two                   // to the right of this he doesn't rise: his legs lie there
  plant:Two                   // he lies on something here; from here upwards he is free
  chest:Box,breath:number
  neck:Two,nod:number,ears:readonly [Two,Two],hair:number
  eye:readonly [Box,Box],up:readonly number[],down:readonly number[],lash:number
  wide:readonly number[]      // from where to where its lashes go, open and shut, as part of the eye's half width
  // Fireworks: how large the sky is, how thick a line, from where they rise, and where they may break.
  sky?:{unit:number,thick:number,foot:number,window:Box,places:readonly {x:Two,y:Two,size:Two,often:number,far?:boolean}[],turn:Two}
  near:Two                    // light that every wall gives back: everywhere, and by the window
  wash:readonly [from:number,to:number,much:number] // the soft light on him: rises from one x to the other
  power:number
}
export const scenes={
  desk:{
    size:[2432,608],startsAt:1014,box:[1712,0,720,608],him:[1728,120,560,464],eyes:[1762,236,180,100],roomScale:.5,
    tail:{at:[2096,552],way:[190,340,566,440],sway:.028},
    plant:[516,350],chest:[1914,440,120,80],breath:7,
    neck:[1768,372],nod:.011,ears:[[1795,202],[1966,225]],hair:2.6,
    eye:[[1794.0,278.0,26.0,36.0],[1895.0,284.0,42.0,46.0]],up:[255.11,-6.56,56.1,257.21,6.76,54.69],down:[287.07,7.84,26.65,294.12,-3.77,14.48],wide:[-0.62,0.73,-0.75,0.62,-0.6,0.67,-0.7,0.85],lash:2.5,
    sky:{unit:378,thick:1.35,foot:262,window:[2310,180,420,300],turn:[2275,2335],places:[
      {x:[2178,2230],y:[72,130],size:[72,112],often:3},
      {x:[2212,2284],y:[150,198],size:[66,108],often:3.4},
      {x:[2334,2416],y:[160,206],size:[58,96],often:2.4},
      {x:[2300,2410],y:[104,142],size:[84,124],often:1.2},
      {x:[2190,2420],y:[196,234],size:[18,30],often:1.3,far:true}
    ]},
    near:[.12,.55],wash:[1800,2200,.35],power:1.75
  },
  lean:{
    size:[1200,514],startsAt:0,box:[0,0,1200,514],him:[716,20,452,416],eyes:[762,104,140,86],roomScale:.5,
    tail:{at:[1030,398],way:[150,280,418,330],sway:.025},
    plant:[272,196],chest:[955,300,95,90],breath:4.4,
    neck:[826,230],nod:.012,ears:[[770,107],[897,83]],hair:2,
    eye:[[791.5,154,21,31],[869,142,30,33]],up:[138.11,2.72,38.13,121.94,9.96,50.11],down:[171.5,-.39,-12.7,156.08,-10.45,-19.18],wide:[-.74,.74,-.76,.79,-.67,.57,-.67,.68],lash:2.2,
    sky:{unit:170,thick:.8,foot:222,window:[66,170,190,150],turn:[80,56],places:[
      {x:[84,116],y:[100,128],size:[30,48],often:3.4},
      {x:[12,42],y:[98,128],size:[30,48],often:3},
      {x:[80,98],y:[190,204],size:[20,32],often:1.4},
      {x:[32,46],y:[186,198],size:[18,28],often:1},
      {x:[14,112],y:[190,212],size:[8,12],often:1.2,far:true}
    ]},
    near:[.12,.55],wash:[1060,730,1.5],power:1.75
  },
  rug:{
    size:[3200,400],startsAt:1600,box:[2200,0,640,400],him:[2206,12,616,376],eyes:[2228,122,164,90],roomScale:.5,
    tail:{at:[2642,222],way:[120,215,232,170],sway:.042},
    ends:[2625,2710],plant:[356,205],chest:[2430,280,120,66],breath:7,
    neck:[2310,236],nod:.013,ears:[[2262,98],[2415,118]],hair:2,
    eye:[[2258,161,23,31],[2350,167,35,37]],up:[142.48,-14.17,50.79,143.77,12.68,49.56],down:[164.78,8.6,19.88,171.38,-2.26,15.05],wide:[-.57,.85,-.76,.67,-.76,.59,-.79,.81],lash:2.2,
    near:[.10,.45],wash:[2280,2620,.75],power:2.5
  }
} satisfies Record<string,Scene>
