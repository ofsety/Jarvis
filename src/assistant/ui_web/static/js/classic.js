/* «Классика»: a dense white ball that glows like a lamp, filled evenly with the color of the state,
   thin hoops turning around it and a wide field of fine lines. Analytic antialiasing, one sample. */
window.JarvisClassic = `
precision highp float;
uniform vec2 uRes, uCenter, uLook; uniform float uScale;
uniform float uTime, uSpin, uRims, uEnergy, uLevel, uReveal, uWave, uDark, uEdge, uMist;
uniform vec3 uA, uB, uInk, uPaper;

float hash(vec2 p){p=fract(p*vec2(123.34,456.21));p+=dot(p,p+45.32);return fract(p.x*p.y);}
float noise(vec2 p){
  vec2 i=floor(p),f=fract(p); f=f*f*(3.-2.*f);
  return mix(mix(hash(i),hash(i+vec2(1.,0.)),f.x),mix(hash(i+vec2(0.,1.)),hash(i+vec2(1.,1.)),f.x),f.y);
}
float fbm(vec2 p){return noise(p)*.55+noise(p*2.1+7.)*.30+noise(p*4.3+3.)*.15;}
mat3 rotX(float a){float c=cos(a),s=sin(a);return mat3(1.,0.,0.,0.,c,s,0.,-s,c);}
mat3 rotY(float a){float c=cos(a),s=sin(a);return mat3(c,0.,-s,0.,1.,0.,s,0.,c);}
mat3 rotZ(float a){float c=cos(a),s=sin(a);return mat3(c,s,0.,-s,c,0.,0.,0.,1.);}

vec4 acc;                                              // premultiplied picture so far
void over(vec3 c, float a){a=clamp(a,0.,1.);acc=vec4(c*a,a)+acc*(1.-a);}
// Light: added on a dark page, a tint on a light one (light cannot be added to white).
void light(vec3 c, float a){
  if(uDark>.5) acc.rgb+=c*a; else over(c,a*.62);
}

// Where the picture plane meets a tilted plane: z, distance from the center, its slope.
vec3 plane(vec2 q, vec3 n){
  float nz=abs(n.z)<.035?(n.z<0.?-.035:.035):n.z;
  float z=-(n.x*q.x+n.y*q.y)/nz;
  float r=sqrt(dot(q,q)+z*z);
  return vec3(z,r,max(length((q-z*n.xy/nz)/max(r,1e-3)),1e-3));
}

// A hoop with a bead of light running along it. side: 1 in front of the ball, -1 behind it.
void hoop(vec2 q, mat3 m, float R, float w, float phase, float side, float zs, float show){
  vec3 n=m*vec3(0.,1.,0.), h=plane(q,n);
  float front=step(zs,h.x);
  if((side>0.)!=(front>.5)) return;
  if(dot(q,q)<1. && side<0.) return;
  float px=1./uScale, d=abs(h.y-R)/h.z;
  float line=1.-smoothstep(w,w+px*1.4,d);
  vec3 p=vec3(q,h.x)*m;                                 // back into the hoop's own frame
  float a=atan(p.z,p.x)-phase, run=.5+.5*cos(a);
  float trail=pow(run,7.);
  float depth=.42+.58*smoothstep(-R,R,h.x);
  vec3 ink=mix(uDark>.5?vec3(1.):uInk,uA,.18+.55*trail);
  over(ink,line*depth*(.30+.70*trail)*show);
  vec3 bead=vec3(cos(phase),0.,sin(phase))*R;
  float b=length(p-bead);
  light(mix(uA,vec3(1.),.45*uDark),(exp(-b*b*620.)*1.3+exp(-b*b*70.)*.35)*depth*show);
}

// The field: a wide flat disk of fine lines that turns around the ball.
void field(vec2 q, mat3 m, float side, float zs, float show){
  vec3 n=m*vec3(0.,1.,0.), h=plane(q,n);
  if((side>0.)!=(h.x>zs)) return;
  if(dot(q,q)<1. && side<0.) return;
  float r=h.y; if(r<1.10||r>4.2) return;
  vec3 p=vec3(q,h.x)*m;
  float ang=atan(p.z,p.x)+uSpin*1.6/r;
  float px=h.z/uScale;                                  // how much of the disk one pixel covers
  float fine=smoothstep(.42,.92,noise(vec2(r*30.,floor(r*7.)*3.+1.)));
  fine=mix(fine,.32,clamp(px*26.-.25,0.,1.));           // lines closer than a pixel become an even haze
  float arc=.35+.65*noise(vec2(cos(ang)*2.2+r*1.3,sin(ang)*2.2-r));
  float fall=exp(-(r-1.1)*1.25)*smoothstep(1.10,1.24,r);
  float over1=dot(q,q)<1.?.42:1.;
  float a=(fine*arc*.85+fall*.35)*fall*show*over1*(.62+.38*uEnergy);
  light(mix(uDark>.5?mix(vec3(1.),uA,.35):mix(uInk,uA,.45),uA,smoothstep(1.2,2.6,r)*.6),a);
}

void main(){
  vec2 px=vec2(gl_FragCoord.x,uRes.y-gl_FragCoord.y);
  vec2 q=vec2(px.x-uCenter.x,uCenter.y-px.y)/uScale;
  float r2=dot(q,q), r=sqrt(r2), aa=1.5/uScale;
  acc=vec4(0.);
  // lighting up: the light first, then the glass, then the hoops open
  float lit=smoothstep(0.,.30,uReveal), glass=smoothstep(.12,.55,uReveal), wide=smoothstep(.32,1.,uReveal);
  wide=1.-pow(1.-wide,3.);

  mat3 tilt=rotX(uLook.y*.22)*rotZ(uLook.x*.10);
  mat3 m0=tilt*rotZ(-.10)*rotX(.17+.03*sin(uRims*.3));
  mat3 m1=tilt*rotZ(.62+uRims*.21)*rotX(.62+.34*sin(uRims*.41));
  mat3 m2=tilt*rotZ(-.95-uRims*.16)*rotX(.50+.30*sin(uRims*.29+1.));
  mat3 m3=tilt*rotZ(1.75+uRims*.10)*rotX(.86+.22*sin(uRims*.37+2.));
  float zs=r<1.?sqrt(1.-r2):0.;
  float R1=mix(1.02,1.26,wide), R2=mix(1.02,1.42,wide), R3=mix(1.02,1.58,wide);

  // glow around
  float power=(.50+.45*uEnergy+.9*uLevel)*lit;
  float out1=max(r-1.,0.);
  light(mix(uA,vec3(1.),.30*uDark),(exp(-out1*5.2)*.46+exp(-out1*1.55)*.20)*power);
  // the outer boundary of the field, as thin as a soap bubble
  float F=mix(1.05,1.74,wide)+uLevel*.07, rim=abs(r-F);
  over(uDark>.5?mix(vec3(1.),uA,.35):mix(uInk,uA,.5),(exp(-rim*70.)*.34+(r<F?pow(r/F,9.)*.055:0.))*wide);
  // speech goes out in waves
  for(int k=0;k<3;k++){
    float t=fract(uTime*.32+float(k)/3.), W=1.+t*1.15;
    light(uA,exp(-abs(r-W)*38.)*(1.-t)*(1.-t)*.55*uWave);
  }

  field(q,m0,-1.,zs,wide);
  hoop(q,m3,R3,.0035,uRims*1.10+2.,-1.,zs,wide*.75);
  hoop(q,m2,R2,.0045,-uRims*1.45,-1.,zs,wide);
  hoop(q,m1,R1,.0060,uRims*1.90+1.,-1.,zs,wide);

  if(r<1.+aa){
    float cover=(1.-smoothstep(1.-aa,1.+aa,r))*glass;
    if(uMist>.001){                                        // seen from inside: wisps that thicken into the ball
      vec2 f=q*4.2+vec2(uTime*.13,-uTime*.09); f+=1.1*vec2(fbm(f*.6+3.),fbm(f*.6-9.));
      cover*=mix(1.,.16+.84*smoothstep(.18,.86,fbm(f)),uMist);
    }
    vec3 n=vec3(q,zs);
    vec3 s=rotY(uSpin*.8)*n;
    float smoke=fbm(s.xy*2.1+vec2(uTime*.10,-uTime*.16)+s.z)*.6+fbm(s.yz*3.3-uTime*.07)*.4;
    vec3 c=mix(mix(vec3(.985,.988,.995),vec3(.93,.94,.955),uDark),vec3(1.),.35+.65*smoke);
    c*=mix(.995,.93,uDark)+mix(.005,.07,uDark)*clamp(dot(n,normalize(vec3(-.35,.75,.55))),-1.,1.);
    // the light: the color of the state fills the whole ball evenly, only a slow mist moves in it
    vec3 A=uA/max(max(uA.r,max(uA.g,uA.b)),.35), B=uB/max(max(uB.r,max(uB.g,uB.b)),.35);
    A=mix(uA,A,.75); B=mix(uB,B,.75);                      // a dark color still has to glow
    vec3 hue=mix(A,B,clamp(.10+.5*(smoke-.45),0.,.35));
    float fill=(.30+.14*uEnergy+.34*uLevel)*(.92+.16*smoke)*(1.-.55*pow(r,5.))*lit;
    c=mix(c,mix(hue,vec3(1.),.22),clamp(fill,0.,.80));       // milk glass: the color stays under the white
    c*=1.-.07*smoothstep(.1,1.,dot(n,normalize(vec3(.35,-.85,.15))))*lit;
    // the edge of the glass
    float edge=pow(r,mix(12.,7.,uDark));
    c=uDark>.5?mix(c,mix(vec3(1.),uA,.12),edge*.62):mix(c,mix(vec3(1.),uA,.55),edge*.60);
    over(min(c,1.),cover);
  }

  field(q,m0,1.,zs,wide);
  hoop(q,m1,R1,.0060,uRims*1.90+1.,1.,zs,wide);
  hoop(q,m2,R2,.0045,-uRims*1.45,1.,zs,wide);
  hoop(q,m3,R3,.0035,uRims*1.10+2.,1.,zs,wide*.75);

  // nothing is cut by the border of the canvas
  vec2 b=min(px,uRes-px)/uRes; if(uEdge<.5) b.x=px.x/uRes.x;
  float soft=smoothstep(0.,.16,b.x)*smoothstep(0.,.10,b.y);
  acc*=max(soft,step(1.5,uEdge));
  acc.rgb+=(hash(gl_FragCoord.xy+fract(uTime))-.5)/255.*step(.002,acc.r+acc.g+acc.b);   // no bands in the soft glow
  acc=clamp(acc,0.,1.);
  acc.a=max(acc.a,max(acc.r,max(acc.g,acc.b)));          // valid over anything, the bright desktop included
  gl_FragColor=acc;
}`;
