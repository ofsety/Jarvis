/* The entrance of the built-in styles: the figure of the style comes in over the empty window, flies to its place on
   the main screen and becomes the figure there. Played when Jarvis is opened and when the style is chosen on Home.
   «Пиксель»: a scan line flashes across the window and opens, the sphere is drawn between its halves, spins up, flies off.
   «Классика»: we start inside the ball, in its glowing mist, move back out of it, and the hoops open around it. */
(function () {
  "use strict";
  const { h } = J;
  const ROW = 5;                                    // height of a drawn line, as on Home
  const part = (t, from, to) => Math.max(0, Math.min(1, (t - from) / (to - from)));
  const sine = (k) => .5 - Math.cos(k * Math.PI) / 2;
  const cubic = (k) => (k < .5 ? 4 * k * k * k : 1 - Math.pow(2 - 2 * k, 3) / 2);
  const mix = (a, b, k) => a + (b - a) * k;
  const fly = (from, to, k) => from.map((v, i) => mix(v, to[i], k));

  const MOVES = {
    pixel: {
      ms: 2450, show: 1500,
      step(s, t, dt, w) {
        const big = Math.min(w.x, w.y) * .60, k = part(t, 1350, 2400);
        s.reveal = sine(part(t, 230, 1150));
        s.opts.at = fly([w.x, w.y, big], w.seat, cubic(k));
        const rush = 1 - sine(part(t, 500, 2300)), jolt = t > 1200 ? Math.exp(-(t - 1200) / 170) : 0;
        s.spin += dt * 4.2 * rush; s.rims += dt * 5 * rush;
        s.cur.energy = mix(.25, 1, rush); s.cur.drift = .75 + 2.2 * jolt; s.cur.wave = 1.6 * jolt;
        // the two halves of the scan line run ahead of the drawing
        const wide = Math.ceil(part(t, 0, 200) * 12) / 12, gap = Math.min(1, s.reveal * 1.15) * 1.75 * big;
        s.opts.scan = [Math.round(gap / ROW) * ROW, wide / 2, s.reveal < .5 ? 1 : Math.ceil((1 - part(s.reveal, .5, .8)) * 4) / 4];
      },
    },
    classic: {
      ms: 3900, show: 2550,
      step(s, t, dt, w) {
        const inside = Math.hypot(w.x, w.y) * 2.6, big = Math.min(w.x, w.y) * .52, back = sine(part(t, 150, 1950));
        const scale = Math.exp(mix(Math.log(inside), Math.log(big), back));   // even speed for the eye
        s.opts.at = fly([w.x, w.y, scale], w.seat, cubic(part(t, 2350, 3850)));
        s.opts.dpr = t < 1100 ? .4 : t < 1950 ? .6 : .85;   // mist is soft: a smaller picture is enough and much faster
        s.canvas.style.opacity = sine(part(t, 0, 650));
        s.opts.mist = 1 - sine(part(t, 500, 1750));
        s.reveal = mix(.5, 1, part(t, 1250, 3300));
        s.rims += dt * 1.3 * (1 - sine(part(t, 1200, 3700)));
        s.cur.energy = mix(1, .25, sine(part(t, 1200, 3600)));
        s.cur.wave = 1.5 * Math.sin(Math.PI * part(t, 1700, 3000));
      },
    },
  };

  let active = null;
  J.entrance = {
    opens: (look = J.look) => J.moves() && look.motion !== false && !!MOVES[look.style],
    /** Any key, a click or a hidden window ends it at once. */
    close() { if (active) active.close(); },

    /** home: the main page, already in place but not visible. show(): let the interface appear. */
    play(home, show) {
      J.entrance.close();
      const move = MOVES[J.style()], mine = home.sphere;
      const canvas = h("canvas"), el = h("div.entrance", { "aria-hidden": "true" }, canvas);
      const s = new JarvisSphere(canvas, { row: ROW, drift: 1, edge: 2, mid: 1 });
      if (!s.ok || !mine.ok) { mine.reveal = 1; show(); home.letters(); return; }
      mine.stop(); mine.reveal = 0; mine.draw(0);
      document.body.append(el);
      // the lines of both canvases lie on one grid, so the change of canvas is not seen
      const b = mine.canvas.getBoundingClientRect(), left = (b.left % ROW) - ROW, top = (b.top % ROW) - ROW;
      Object.assign(canvas.style, { left: left + "px", top: top + "px", width: innerWidth - left + "px", height: innerHeight - top + "px" });
      s.opts.first = -Math.round((b.top - top) / ROW);
      s.skin(J.look); s.set(J.state.scene); s.settle();
      let over = false, shown = false, begin = 0, last = 0;
      const appear = () => { if (!shown) { shown = true; show(); home.letters(); } };
      const close = () => {
        if (over) return; over = true; active = null;
        removeEventListener("keydown", key, true); document.removeEventListener("visibilitychange", hidden);
        mine.take(s); mine.reveal = 1; mine.draw(0);
        if (home.el.isConnected) mine.start();
        appear();
        const gone = () => { el.remove(); setTimeout(() => { const gl = s.gl.getExtension("WEBGL_lose_context"); if (gl) gl.loseContext(); }, 3000); };   // freeing it takes a moment: not now
        if (document.hidden) gone(); else el.animate({ opacity: [1, 0] }, { duration: 260, fill: "forwards" }).finished.then(gone, gone);
      };
      const key = (e) => { e.preventDefault(); e.stopPropagation(); close(); };
      const hidden = () => { if (document.hidden) close(); };
      const frame = (now) => {
        if (over) return;
        const seat = home.seat();
        const w = { x: innerWidth / 2 - left, y: innerHeight / 2 - top, seat: [seat[0] - left, seat[1] - top, seat[2]] };
        const dt = Math.min(.05, (now - last) / 1000), t = now - begin; last = now;
        move.step(s, t, dt, w); s.draw(dt);
        s.gl.finish();                                // or the window may take the page before the figure is on it: an empty frame
        if (t >= move.show) appear();
        if (t >= move.ms) close(); else requestAnimationFrame(frame);
      };
      active = { close };
      el.addEventListener("pointerdown", close); addEventListener("keydown", key, true); document.addEventListener("visibilitychange", hidden);
      s.opts.at = [0, 0, 1]; s.draw(0); s.gl.finish();          // the clock starts when the picture is ready
      const ready = performance.now(); let calm = 0;
      const wait = (now) => {                                   // and when the page has done its own work: three even frames
        if (over) return;
        calm = now - last < 40 ? calm + 1 : 0; last = now;
        if (calm < 3 && now - ready < 1100) requestAnimationFrame(wait); else { begin = now; frame(now); }
      };
      requestAnimationFrame(wait);
    },
  };
})();
