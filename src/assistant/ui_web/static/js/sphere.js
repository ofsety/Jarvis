/* The figure that shows what Jarvis is doing. Each style has its own:
   pixel    - a ray-cast shell drawn as lines, three turning rims, colored light inside;
   classic - a dense white ball with an even light inside, thin hoops and a field (classic.js).
   A style pack shows the same ball.
   Everything is drawn over a clear background, so any page (or the desktop) can be behind it. */
(function () {
  "use strict";

  const VERT = "attribute vec2 p;void main(){gl_Position=vec4(p,0.,1.);}";
  const FRAG = `
precision highp float;
uniform vec2 uRes; uniform vec2 uCenter; uniform float uScale;
uniform float uTime, uSpin, uRims, uEnergy, uLevel, uReveal, uRow, uPattern, uDrift, uWave, uDark, uFirst, uMid;
uniform vec3 uScan; uniform vec3 uA, uB, uInk, uPaper; uniform vec2 uLook;

float hash(float n){return fract(sin(n*127.1)*43758.5453);}
float hash2(vec2 v){return fract(sin(dot(v,vec2(127.1,311.7)))*43758.5453);}
float noise(float x){float i=floor(x),f=fract(x);f=f*f*(3.-2.*f);return mix(hash(i),hash(i+1.),f);}
mat3 rotX(float a){float c=cos(a),s=sin(a);return mat3(1.,0.,0.,0.,c,s,0.,-s,c);}
mat3 rotY(float a){float c=cos(a),s=sin(a);return mat3(c,0.,-s,0.,1.,0.,s,0.,c);}
mat3 rotZ(float a){float c=cos(a),s=sin(a);return mat3(c,s,0.,-s,c,0.,0.,0.,1.);}

// Openings in the shell: smooth cells that turn with the sphere.
float cells(vec3 q){
  q*=2.9;
  return sin(q.x)*cos(q.y)+sin(q.y)*cos(q.z)+sin(q.z)*cos(q.x);
}

// A hoop: the wall of a short cylinder around the axis (m turns the picture into its frame).
// Returns z of the hit and its ink: the outer face is black with light marks, the inner one is
// white with a black outline, so the turning reads at a glance.
vec2 hoop(vec2 xy, mat3 m, float r, float w, float ticks, float side){
  vec3 o=m*vec3(xy,0.), d=m*vec3(0.,0.,1.);
  float a=dot(d.xz,d.xz); if(a<1e-4) return vec2(-9.,0.);
  float b=dot(o.xz,d.xz), c=dot(o.xz,o.xz)-r*r, h=b*b-a*c;
  if(h<0.) return vec2(-9.,0.);
  float z=(-b+side*sqrt(h))/a;
  vec3 p=o+d*z;
  float v=abs(p.y)/w;
  if(v>1.) return vec2(-9.,0.);
  float ang=atan(p.z,p.x)/6.28318*ticks;
  float t=abs(fract(ang)-.5), big=step(.5,mod(floor(ang),6.)-4.);
  if(dot(vec2(p.x,p.z),vec2(d.x,d.z))>0.){                 // outer face
    float mark=step(.41,t)*step(v,mix(.34,.68,big));
    return vec2(z,1.-mark);
  }
  float mark=step(.45,t)*step(v,.55);
  return vec2(z,max(step(.62,v),mark));
}

// All rims at one point: ink in x, coverage in y (zs: depth of the sphere there).
vec2 rims(vec2 xy, float zs, mat3 r1, mat3 r2, mat3 r3){
  float zb=zs, ink=0., cov=0.; vec2 f;
  for(int k=0;k<2;k++){
    float side=k==0?-1.:1.;
    f=hoop(xy,r1,1.23,.040,60.,side); if(f.x>-5.&&f.x>zb){zb=f.x;ink=f.y;cov=1.;}
    f=hoop(xy,r2,1.42,.030,48.,side); if(f.x>-5.&&f.x>zb){zb=f.x;ink=f.y;cov=1.;}
    f=hoop(xy,r3,1.66,.070,96.,side); if(f.x>-5.&&f.x>zb){zb=f.x;ink=f.y;cov=1.;}
  }
  return vec2(ink,cov);
}

// Shell at a point of the picture, in sphere units: darkness, two lights, inside or not.
vec4 scene(vec2 xy, mat3 body){
  float rr=dot(xy,xy);
  float t=uTime;
  // two lights moving inside
  vec3 la=vec3(sin(t*.9)*.36,cos(t*.7)*.28,0.)*(.35+.65*uEnergy);
  vec3 lb=vec3(cos(t*1.1+2.)*.46,sin(t*.8+1.)*.40,0.)*(.5+.5*uEnergy);
  if(rr>=1.) return vec4(0.);
  vec3 L=normalize(vec3(-.55+uLook.x*.5,.62-uLook.y*.5,.62));
  float zs=sqrt(1.-rr);
  vec3 n=vec3(xy,zs);
  float c=cells(body*n);
  float gate=.44-uLevel*.30-uEnergy*.16;                    // openings breathe with the voice
  float open=smoothstep(gate,gate+.05,c);
  float lit=max(dot(n,L),0.);
  float shell=1.-pow(lit,.9)*.97;
  shell=max(shell,smoothstep(.86,1.,sqrt(rr))*.97);
  float lip=smoothstep(gate-.20,gate-.05,c)*(1.-open);       // a dark lip around every opening
  shell=mix(shell,1.,lip*.85);
  // through an opening: the light, and the far wall behind it
  float far=smoothstep(.30,.36,cells(body*vec3(xy,-zs)));
  vec2 da=xy-la.xy, db=xy-lb.xy;
  float pulse=1.+uLevel*1.3;
  float ga=exp(-dot(da,da)*(2.2-uEnergy*.8)/pulse), gb=exp(-dot(db,db)*(3.4-uEnergy)/pulse);
  float inner=.62-.52*clamp(ga+gb,0.,1.)-far*.16+smoothstep(.75,1.,sqrt(rr))*.3;
  float dark=mix(shell,clamp(inner,.07,.9),open);
  float skin=(1.-open)*.05*uEnergy;
  return vec4(clamp(dark,0.,1.),(ga+.16)*mix(skin,1.,open),gb*mix(skin,1.,open),1.+open);
}

void main(){
  vec2 px=vec2(gl_FragCoord.x,uRes.y-gl_FragCoord.y);
  float row=floor(px.y/uRow), yc=(row+.5)*uRow;
  float id=row+uFirst, n=hash(id);                // the same line on another canvas has the same number
  float fy=(px.y-yc)/uRow;                       // -.5 .. .5 inside the line
  float yu=-(yc-uCenter.y)/uScale;
  float wob=uWave*sin(yu*9.-uTime*7.)*.028;       // speech shakes the lines
  float x=(px.x-uCenter.x)/uScale+wob;

  mat3 tilt=rotX(-.32+uLook.y*.28)*rotY(uLook.x*.35);
  mat3 body=rotY(uSpin)*rotX(.25)*tilt;
  mat3 r1=rotX(1.15+sin(uRims*.5)*.5)*rotZ(uRims*.9)*tilt;
  mat3 r2=rotZ(.6+uRims*.55)*rotX(uRims*.7+.8)*tilt;
  mat3 r3=rotY(uRims*.12)*rotX(-.10+sin(uRims*.33)*.15)*rotZ(-.34+cos(uRims*.27)*.12)*tilt;

  float cx=uPattern>.5?(floor(px.x/uRow)+.5)*uRow:px.x;
  float xs=(cx-uCenter.x)/uScale+wob;
  vec4 s=scene(vec2(xs,yu),body);

  // the picture is drawn line by line when the page opens
  float order=mix(clamp((yu+1.75)/3.5,0.,1.),1.-clamp(abs(yu)/1.75,0.,1.),uMid);   // from the top, or from the middle
  float shown=smoothstep(0.,.10,uReveal*1.15-(1.-order)-n*.05);

  float dark=s.x;
  if(uDark>.5 && s.w>.5) dark=mix(.10+.90*(1.-s.x),s.x*.55,s.w-1.);          // light ink on dark paper: draw the lit side; openings keep their color
  float thick=dark>.012?mix(.10,.97,pow(dark,.92)):0.;
  float aa=.75/uRow, mask;
  if(uPattern<.5){
    mask=1.-smoothstep(thick*.5-aa,thick*.5+aa,abs(fy));
  }else if(uPattern<1.5){
    vec2 c=vec2((px.x-cx)/uRow,fy);
    float r=sqrt(dark)*.70;
    mask=1.-smoothstep(r-aa,r+aa,length(c));
  }else{
    vec2 c=abs(vec2((px.x-cx)/uRow,fy));
    float w=dark*.52, arm=.18+dark*.34;
    float cr=max(min(c.x,c.y)-w*.5,max(c.x,c.y)-arm);
    mask=1.-smoothstep(-aa,aa,cr);
  }
  mask*=step(.001,thick)*step(.5,s.w);

  // lines that slip off to the right
  float edge=sqrt(max(0.,1.-yu*yu));
  if(abs(yu)<1. && s.w<.5 && x>edge){
    float len=(.35+2.6*n*n)*uDrift;
    float u=(x-edge)/len;
    float cell=.10+.35*hash(id+7.);
    float flow=x/cell-uTime*(.35+1.1*n);
    float on=step(.34+u*.62,noise(flow*1.0+id*3.7));
    float w=(1.-u)*(.16+.42*hash(id+3.));
    float line=(1.-smoothstep(w*.5-aa,w*.5+aa,abs(fy)))*on*step(u,1.)*step(.30,n);
    mask=max(mask,line);
  }
  // sparse grain further out
  float tail=step(.985,hash2(vec2(floor(px.x/(uRow*3.)-uTime*(1.+3.*n)),row)))*step(edge+.2,x)
            *(1.-smoothstep(.05,.09,abs(fy)))*uDrift*step(abs(yu),1.05);
  mask=max(mask,tail*.75);

  // rims: solid shapes at full resolution, smoothed over four samples
  vec2 rim=vec2(0.);
  for(int k=0;k<4;k++){
    vec2 o=vec2(k==0||k==3?-.25:.25,k<2?-.25:.25);
    vec2 q=vec2((px.x+o.x-uCenter.x)/uScale,-(px.y+o.y-uCenter.y)/uScale);
    float d=dot(q,q);
    if(d>2.85) break;                              // nothing out there: save the work
    vec2 f=rims(q,d<1.?sqrt(1.-d):-9.,r1,r2,r3);
    rim+=vec2(f.x*f.y,f.y)*.25;
  }

  vec3 a=uA, b=uB;
  float ga=clamp(s.y,0.,1.4), gb=clamp(s.z,0.,1.4);
  vec3 col=uPaper;
  float sum=ga+gb;
  if(sum>.002){
    vec3 hue=(a*ga+b*gb)/sum;
    float amt=1.-exp(-sum*2.3);
    col=mix(uPaper,hue,clamp(amt*1.08,0.,1.));
    float hot=smoothstep(.95,1.7,sum);              // the heart of the light is almost white
    col=mix(col,mix(hue,vec3(1.),.72),hot*.75);
  }
  // a little light on the paper around the sphere
  float away=max(length(vec2((px.x-uCenter.x),(px.y-uCenter.y))/uScale)-1.,0.);
  if(s.w<.5) col=mix(col,uA,exp(-away*9.)*.16*(.25+uEnergy+uLevel));
  col=mix(col,uInk,clamp(mask,0.,1.));
  col=mix(col,uPaper,rim.y);
  col=mix(col,uInk,rim.x);
  float glow=s.w<.5?exp(-away*9.)*.16*(.25+uEnergy+uLevel)*step(.001,away):0.;
  float solid=max(step(.5,s.w),max(clamp(mask,0.,1.),rim.y));
  float a1=max(solid,glow)*shown;
  if(solid<1.) col=mix(uA,mix(uInk,col,rim.y),clamp(max(mask,rim.y)/max(max(solid,glow),.001),0.,1.));
  // the scan line of the entrance and its two halves: distance from the middle, half of the width, ink
  float scan=uScan.z*step(abs(abs(px.y-uCenter.y)-uScan.x),uRow*.5)*step(abs(px.x-uRes.x*.5),uScan.y*uRes.x);
  col=mix(col,uInk,scan); a1=max(a1,scan);
  gl_FragColor=vec4(col*a1,a1);
}`;

  // speed of the body, of the rims, energy of the light, jitter of the lines
  const MOODS = {
    wait:   { spin: .16, rims: .22, energy: .25, wave: 0,   drift: .75, step: 0 },
    listen: { spin: .10, rims: .10, energy: .55, wave: 0,   drift: .45, step: 0 },
    think:  { spin: .85, rims: 1.5, energy: 1.0, wave: 0,   drift: 1.2, step: 0 },
    do:     { spin: .35, rims: 1.0, energy: .8,  wave: 0,   drift: 1.0, step: 1 },
    speak:  { spin: .22, rims: .35, energy: .7,  wave: 1,   drift: .9,  step: 0 },
    error:  { spin: .03, rims: .03, energy: .3,  wave: .25, drift: .3,  step: 0 },
  };

  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);

  /** A second light for the state: the same color, shifted in hue, so the light inside is never flat. */
  function partner(c) {
    const max = Math.max(...c), min = Math.min(...c), d = max - min;
    let h = 0;
    if (d) h = max === c[0] ? ((c[1] - c[2]) / d + 6) % 6 : max === c[1] ? (c[2] - c[0]) / d + 2 : (c[0] - c[1]) / d + 4;
    const s = max ? d / max : 0;
    h = h * 60;
    h = (h + (h < 12 || h > 290 ? -34 : 18) + 360) % 360;
    const f = (n) => { const k = (n + h / 60) % 6; return max - max * s * Math.max(0, Math.min(k, 4 - k, 1)); };
    return [f(5), f(3), f(1)];
  }

  class Sphere {
    constructor(canvas, opts = {}) {
      this.canvas = canvas; this.kind = "pixel"; this.programs = {};
      this.paper = [1, 1, 1]; this.ink = [0, 0, 0]; this.dark = false;
      this.opts = Object.assign({ x: .5, y: .5, size: .29, row: 5, drift: 1 }, opts);
      this.lights = { wait: "#ff3d8b", listen: "#ff2d2d", think: "#7a3cff", do: "#ff8a00", speak: "#00b86b", error: "#c4001d" };
      this.state = "wait"; this.level = 0; this.targetLevel = 0; this.pattern = "lines";
      this.cur = Object.assign({}, MOODS.wait);
      this.a = rgb(this.lights.wait); this.b = partner(this.a);
      this.look = [0, 0]; this.aim = [0, 0];
      this.spin = .6; this.rims = 1.1; this.time = 20; this.beat = 0;
      this.reveal = opts.reveal === false ? 1 : 0;
      this.still = false; this.running = false; this.last = 0;
      const gl = canvas.getContext("webgl", { antialias: false, alpha: true, premultipliedAlpha: true, powerPreference: "low-power", preserveDrawingBuffer: false });
      this.gl = gl;
      this.ok = !!gl && this._use("pixel");
      if (!this.ok) canvas.classList.add("no-webgl");
      this._frame = this._frame.bind(this);
    }

    /** Take the style, the colors and the lights of a look. */
    skin(look) {
      Object.assign(this.lights, look.lights);
      this.pattern = look.pattern; this.still = !J.moves();
      this.paper = rgb(look.paper); this.ink = rgb(look.ink); this.dark = look.dark;
      const kind = look.style === "pixel" ? "pixel" : "classic";
      if (kind === this.kind) return;
      this.kind = kind;
      if (this.gl) this.ok = this._use(kind);
    }

    /** Let the video card prepare the picture of the other style in the background; it remembers the result. */
    warm() {
      const gl = this.gl, side = gl && gl.getExtension("KHR_parallel_shader_compile");
      if (!side) return;                               // without it the page would stand still for a second
      const pr = gl.createProgram();
      for (const [type, src] of [[gl.VERTEX_SHADER, VERT], [gl.FRAGMENT_SHADER, this.kind === "classic" ? FRAG : JarvisClassic]]) { const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s); gl.attachShader(pr, s); }
      gl.bindAttribLocation(pr, 0, "p"); gl.linkProgram(pr); gl.flush();
      // it is remembered only after the first drawing (of nothing)
      const ask = () => { if (gl.getProgramParameter(pr, side.COMPLETION_STATUS_KHR)) { gl.useProgram(pr); gl.enable(gl.SCISSOR_TEST); gl.scissor(0, 0, 0, 0); gl.drawArrays(gl.TRIANGLES, 0, 3); gl.disable(gl.SCISSOR_TEST); gl.useProgram(this.programs[this.kind].id); } else setTimeout(ask, 150); };
      setTimeout(ask, 150);
    }

    _use(kind) {
      const gl = this.gl;
      const p = this.programs[kind] || (this.programs[kind] = this._program(kind === "classic" ? JarvisClassic : FRAG));
      if (!p) return false;
      gl.useProgram(p.id); this.u = p.u;
      return true;
    }

    _program(source) {
      const gl = this.gl, make = (type, src) => {
        const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) { console.error("shader: " + gl.getShaderInfoLog(s)); return null; }
        return s;
      };
      const v = make(gl.VERTEX_SHADER, VERT), f = make(gl.FRAGMENT_SHADER, source);
      if (!v || !f) return null;
      const pr = gl.createProgram(); gl.attachShader(pr, v); gl.attachShader(pr, f); gl.bindAttribLocation(pr, 0, "p"); gl.linkProgram(pr);
      if (!gl.getProgramParameter(pr, gl.LINK_STATUS)) return null;
      gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
      gl.enableVertexAttribArray(0);
      gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      return { id: pr, u: new Proxy({}, { get: (t, k) => (k in t ? t[k] : (t[k] = gl.getUniformLocation(pr, k))) }) };
    }

    set(state) { if (MOODS[state]) this.state = state; }
    /** Take the color and the pace of the state at once, for a figure that is only now coming into view. */
    settle() {
      this.a = rgb(this.lights[this.state] || this.lights.wait); this.b = partner(this.a);
      Object.assign(this.cur, MOODS[this.state]);
    }
    /** Go on exactly from where another figure is. */
    take(s) { for (const k of ["spin", "rims", "time", "beat", "level", "_eased", "state"]) this[k] = s[k]; this.a = [...s.a]; this.b = [...s.b]; this.cur = { ...s.cur }; }
    setLevel(v) { this.targetLevel = Math.max(0, Math.min(1, v)); }
    pointer(x, y) { this.aim = [x, y]; }

    start() {
      if (this.running || !this.ok) return;
      this.running = true; this.last = performance.now(); requestAnimationFrame(this._frame);
    }
    stop() { this.running = false; }

    _frame(now) {
      if (!this.running) return;
      requestAnimationFrame(this._frame);
      const quiet = this.state === "wait" && this.reveal >= 1;
      if (now - this.last < (quiet ? (document.hasFocus() ? 30 : 48) : 15)) return;   // spare the battery while nothing happens
      const dt = Math.min(.08, (now - this.last) / 1000);
      this.last = now;
      this.draw(this.still ? 0 : dt);
    }

    draw(dt) {
      const gl = this.gl, c = this.canvas, cur = this.cur, m = MOODS[this.state];
      const box = c.getBoundingClientRect();
      if (!box.width) return;
      const dpr = Math.min(window.devicePixelRatio || 1, 1.5, this.opts.dpr || 9);
      const w = Math.round(box.width * dpr), h = Math.round(box.height * dpr);
      if (c.width !== w || c.height !== h) { c.width = w; c.height = h; gl.viewport(0, 0, w, h); }

      const ease = this.still ? 1 : 1 - Math.exp(-dt * 3.2);
      for (const k in m) cur[k] += (m[k] - cur[k]) * ease;
      const target = rgb(this.lights[this.state] || this.lights.wait), other = partner(target);
      for (let i = 0; i < 3; i++) { this.a[i] += (target[i] - this.a[i]) * ease; this.b[i] += (other[i] - this.b[i]) * ease; }
      for (let i = 0; i < 2; i++) this.look[i] += (this.aim[i] - this.look[i]) * (this.still ? 1 : 1 - Math.exp(-dt * 5));
      this.time += dt * (.5 + cur.energy * 1.4);
      this.beat += dt;
      // "do": the rims move in ticks, like a mechanism
      const tick = this.beat * 1.6, eased = Math.floor(tick) + Math.pow(tick % 1, 5) * (6 - 5 * (tick % 1));
      const stepSpeed = (eased - (this._eased || eased)) * .55; this._eased = eased;
      this.spin += dt * cur.spin;
      this.rims += dt * cur.rims * (1 - cur.step) + stepSpeed * cur.step;
      let level = this.targetLevel;
      if (this.state === "speak") level = .22 + .22 * Math.abs(Math.sin(this.beat * 7.3) * Math.sin(this.beat * 2.9));
      if (this.state === "think") level = .10 + .10 * Math.sin(this.beat * 5);
      if (this.state === "do") level = .22 * Math.pow(1 - (tick % 1), 2);
      if (this.state === "wait") level = .05 + .05 * Math.sin(this.beat * 1.3);
      this.level += (level - this.level) * (this.still ? 1 : 1 - Math.exp(-dt * 12));

      const o = this.opts, u = this.u;
      gl.uniform1f(u.uDark, this.dark ? 1 : 0);
      gl.uniform1f(u.uEdge, +(o.edge || 0)); gl.uniform1f(u.uMist, o.mist || 0);   // edge 0: soft on the left, 1: on all sides, 2: nowhere
      gl.uniform2f(u.uRes, w, h);
      const [x, y, scale] = o.at ? o.at.map((v) => v * dpr) : [w * o.x, h * o.y, Math.min(w * (o.fitW || 1), h) * o.size];
      gl.uniform2f(u.uCenter, x, y);
      gl.uniform1f(u.uScale, scale);
      gl.uniform1f(u.uFirst, o.first || 0); gl.uniform1f(u.uMid, o.mid || 0);
      const scan = o.scan || [0, 0, 0]; gl.uniform3f(u.uScan, scan[0] * dpr, scan[1], scan[2]);
      gl.uniform1f(u.uTime, this.time);
      gl.uniform1f(u.uSpin, this.spin); gl.uniform1f(u.uRims, this.rims);
      gl.uniform1f(u.uEnergy, cur.energy); gl.uniform1f(u.uLevel, this.level);
      gl.uniform1f(u.uWave, cur.wave * (.4 + this.level * 2)); gl.uniform1f(u.uReveal, this.reveal);
      gl.uniform1f(u.uRow, Math.max(3, o.row * dpr)); gl.uniform1f(u.uDrift, cur.drift * o.drift);
      gl.uniform1f(u.uPattern, { lines: 0, dots: 1, cross: 2 }[this.pattern] || 0);
      gl.uniform3fv(u.uA, this.a); gl.uniform3fv(u.uB, this.b);
      gl.uniform3fv(u.uInk, this.ink); gl.uniform3fv(u.uPaper, this.paper);
      gl.uniform2f(u.uLook, this.look[0], this.look[1]);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }
  }

  window.JarvisSphere = Sphere;
})();
