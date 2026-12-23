/* Puts a look on the page: colors, fonts, style. Shared by the window and by the figure over the desktop. */
(function () {
  "use strict";
  const root = document.documentElement;
  J.onLook = [];                                    // what else must follow (set by the page)

  J.applyLook = (look) => {
    J.look = Object.assign({}, J.look, look);
    const l = J.look, changed = root.dataset.font !== l.font || root.dataset.style !== l.style;
    root.dataset.font = l.font; root.dataset.style = l.style; root.dataset.tone = l.dark ? "dark" : "light";
    root.classList.toggle("still", !J.moves());
    for (const [k, v] of [["--paper", l.paper], ["--ink", l.ink], ["--accent", l.accent], ["--on-accent", J.onColor(l.accent)]]) root.style.setProperty(k, v);
    J.spheres().forEach((s) => s.skin(l));
    J.applyLight();
    J.onLook.forEach((fn) => fn(l, changed));
  };
  J.applyLight = () => root.style.setProperty("--light", J.state.scene === "error" ? "#c4001d" : (J.look && J.look.lights[J.state.scene]) || "#ff3d8b");

  /** The families of a look, ready to draw: a style must not flash in a wrong font. */
  J.loadFonts = (look) => {
    const probe = J.h("i", { "data-font": look.font, hidden: true }); document.body.append(probe);
    const css = getComputedStyle(probe), face = (v) => css.getPropertyValue(v).trim(), jobs = [];
    for (const [v, w] of [["--display", face("--dweight")], ["--text", "400"], ["--text", face("--strong")]]) jobs.push(document.fonts.load(`${w || 400} 20px ${face(v)}`, "JARVIS Жду 12").catch(() => {}));
    probe.remove();
    return Promise.race([Promise.all(jobs), new Promise((r) => setTimeout(r, 1500))]);
  };
})();
