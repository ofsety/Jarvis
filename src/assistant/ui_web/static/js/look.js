/* Appearance: the style, then what can be changed inside it: base color, accent, fonts, lights, pattern.
   Every style keeps its own choice. Changes apply at once. */
(function () {
  "use strict";
  const { h } = J;
  J.pages.look = () => {
    const el = h("div.page");
    let look = J.look, scene = "wait", sphere = null;
    const save = (patch) => J.setLook(patch);
    const styles = h("div.styles", { role: "radiogroup", "aria-label": tr("Стиль") }), bases = h("div.bases", { role: "radiogroup", "aria-label": tr("Основной цвет") });
    const styleCard = ([key, name, note, card0]) => {
      const c = h("img", { src: card0.image || "img/style-classic.webp", alt: "" });
      const card = h("button.style-card", { type: "button", role: "radio", "data-key": key, "data-font": card0.font, style: `--c-paper:${card0.paper};--c-ink:${card0.ink}`, onclick: () => save({ style: key }) }, h("span.shot", c), h("span.words", h("b", name), h("small", note)));
      return card;
    };

    const swatches = h("div.swatches", { role: "radiogroup", "aria-label": tr("Акцентный цвет") });
    const fonts = h("div.fonts", { role: "radiogroup", "aria-label": tr("Шрифт") });
    const lamps = h("div.lamps");
    const pattern = J.segments(look.patterns, look.pattern, (v) => save({ pattern: v }), tr("Рисунок сферы"));
    const motion = J.toggle(look.motion, (v) => save({ motion: v }), tr("Анимация"));
    const canvas = h("canvas", { "aria-hidden": "true" });
    const scenes = J.segments(look.light_names.map(([k, n]) => [k, { wait: tr("Ждёт"), listen: tr("Слушает"), think: tr("Думает"), do: tr("Делает"), speak: tr("Говорит") }[k] || n]), scene, (v) => { scene = v; sphere.set(v); }, tr("Состояние для примера"));

    const picker = (value, onpick, label) => {
      const input = h("input", { type: "color", "aria-label": label }); input.value = value;
      let t = 0; input.addEventListener("input", () => { clearTimeout(t); t = setTimeout(() => onpick(input.value), 60); });
      return input;
    };
    function paint() {
      const known = look.accents.some(([, c]) => c === look.accent);
      if (!swatches.children.length) {
        look.accents.forEach(([name, c]) => swatches.append(h("button.swatch", { type: "button", role: "radio", title: name, "aria-label": name, "data-c": c, style: `--c:${c}`, onclick: () => save({ accent: c }) })));
        swatches.append(h("label.swatch.pick", { title: tr("Свой цвет") }, picker(look.accent, (c) => save({ accent: c }), tr("Свой цвет"))));
        look.fonts.forEach(([key, name, note]) => fonts.append(h("button.font", { type: "button", role: "radio", "data-font": key, onclick: () => save({ font: key }) }, h("b", name), h("span", tr("Съешь ещё этих булок, 1234")), h("small", note))));
        look.styles.forEach((st) => styles.append(styleCard(st)));
        look.light_names.forEach(([key, name]) => lamps.append(h("label.lamp", { "data-k": key, title: tr("Свет: {0}", name.toLowerCase()) }, h("i"), h("span", name), picker(look.lights[key], (c) => { scenes.set(key); scene = key; sphere.set(key); save({ lights: { [key]: c } }); }, tr("Свет сферы: {0}", name)))));
      }
      const kinds = look.bases.map(([k]) => k).join();
      if (bases._kinds !== kinds) { bases._kinds = kinds; J.fill(bases, look.bases.map(([k, n, paper, ink, accent]) => h("button.base-card", { type: "button", role: "radio", "data-key": k, style: `--c-paper:${paper};--c-ink:${ink};--c-accent:${accent}`, onclick: () => save({ base: k }) }, h("span", n), h("i")))); }
      baseBlock.hidden = look.bases.length < 2; patternRow.hidden = look.style !== "pixel";
      styles.querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", b.dataset.key === look.style));
      bases.querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", b.dataset.key === look.base));
      swatches.querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", b.dataset.c === look.accent));
      swatches.querySelector(".pick").setAttribute("aria-checked", !known);
      fonts.querySelectorAll("button").forEach((b) => b.setAttribute("aria-checked", b.dataset.font === look.font));
      lamps.querySelectorAll(".lamp").forEach((l) => { l.style.setProperty("--c", look.lights[l.dataset.k]); l.querySelector("input").value = look.lights[l.dataset.k]; });
      pattern.set(look.pattern); motion.set(look.motion);
    }
    const baseBlock = J.section(tr("Основной цвет"), tr("Цвет текста и акцент подбираются к нему сами. Акцент можно потом сменить."), bases);
    const patternRow = J.row(tr("Из чего нарисована сфера"), pattern);
    J.put(el, J.head(tr("Оформление"), tr("Всё меняется сразу и во всём приложении. У каждого стиля свои цвета и шрифт."), J.button(tr("Вернуть как было"), async () => { const n = await J.run("look.reset"); if (n) J.changeLook(n); }, { icon: "refresh", title: tr("Вернуть исходный вид выбранного стиля") })),
      h("div.look", h("div", J.section(tr("Стиль"), null, styles), baseBlock, J.section(tr("Акцент"), null, swatches), J.section(tr("Шрифт"), null, fonts),
        J.section(tr("Свет состояний"), tr("Нажмите на цвет, чтобы сменить его. По нему видно, чем занят Jarvis."), lamps),
        J.section(tr("Движение"), null, patternRow, J.row(tr("Анимация"), motion, tr("Без неё всё стоит на месте")))),
      h("aside.look-side", canvas, scenes, h("div.sample", h("h2", "JARVIS"), h("p", tr("Так выглядит заголовок и обычный текст. Числа: 2026, 128, 64%.")), h("div.hero-actions", J.button(tr("Кнопка"), () => {}, { kind: "primary", icon: "mic" }), h("button.link", { type: "button" }, tr("Ссылка")))))));
    return {
      el, wake() { sphere.start(); },
      async ready() {
        if (!sphere) { sphere = J.preview = new JarvisSphere(canvas, { x: .47, y: .52, size: .285, row: 4.2, edge: true, reveal: false }); sphere.skin(J.look); }
        look = J.look; sphere.set(scene); paint(); scenes.set(scene);
        await Promise.all([...look.fonts.map(([k]) => J.loadFonts({ font: k })), ...[...styles.querySelectorAll("img")].map((i) => i.decode().catch(() => {}))]);
      },
      enter() { sphere.start(); },
      leave() { sphere.stop(); },
      restyle() { look = J.look; paint(); },
    };
  };
})();
