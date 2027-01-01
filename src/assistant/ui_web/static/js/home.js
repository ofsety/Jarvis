/* Main screen: the wordmark and what Jarvis is doing on the left, the sphere on the right. No chat here. */
(function () {
  "use strict";
  const { h } = J;
  const SAMPLE = { ru: "Теперь я звучу так.", en: "This is how I sound now.", es: "Así sueno ahora." };
  const RANGES = [["day", tr("День")], ["week", tr("Неделя")], ["month", tr("Месяц")], ["all", tr("Всё")]];
  const SPAN = { day: tr("за сутки"), week: tr("за неделю"), month: tr("за месяц"), all: tr("за всё время") };
  const TIPS = [tr("Скажите: «Джарвис, напомни через час позвонить маме»."), tr("Скажите: «Джарвис, что нового в Telegram?»"),
    tr("Нажмите на сферу, чтобы начать говорить."), tr("Win + Alt + Ctrl откроет меня из любой программы."), tr("Скажите: «Джарвис, отвечай короче», и я запомню.")];

  J.pages.home = () => {
    const word = h("h1.wordmark", { "aria-label": "JARVIS" }, [..."JARVIS"].map((c) => h("span", { "aria-hidden": "true" }, c)));
    const now = h("p.now", { role: "status" }), today = h("p.today");
    const talk = J.button(tr("Говорить"), () => (J.state.scene === "wait" || J.state.scene === "error" ? J.run("listen") : J.run("stop")), { icon: "mic", kind: "primary" });
    talk.classList.add("big");
    const connect = J.button(tr("Подключить"), () => J.go("setup"), { icon: "key", kind: "primary" });
    connect.classList.add("big"); connect.hidden = true;
    const canvas = h("canvas.hot", { title: tr("Нажмите, чтобы говорить"), onclick: () => J.run("listen") });
    const bubbleText = h("p"), bubble = h("div.bubble", bubbleText);
    const style = J.segments(J.look.styles.map(([k, n]) => [k, n]), J.look.style, (v) => J.setLook({ style: v }), tr("Стиль интерфейса"));
    const hero = h("section.hero", h("div.pick-style", style), canvas, h("div.hero-text", word, now, today,
      h("div.hero-actions", connect, talk, h("button.link", { type: "button", onclick: () => J.go("chat") }, tr("Открыть чат")))), bubble);

    let range = "week";
    try { range = localStorage.getItem("range") || range; } catch { /* off-the-record profile */ }
    const chart = J.chart(), summary = h("p");
    const pickRange = J.segments(RANGES, range, (v) => { range = v; load(); }, tr("За какое время показать график"));
    const usage = h("section.usage", h("div.usage-head", h("h2", tr("Запросы к моделям")), pickRange), summary, chart);

    const model = J.select([], "", (v) => J.run("model.set", v), tr("Модель"));
    const lang = J.select([["ru", "Русский"], ["en", "English"], ["es", "Español"]], "ru", async (v) => { await J.run("lang.set", v); voices(); refresh(); }, tr("Язык"));
    const voice = J.select([], "", (v) => J.run("voice.choose", v, lang.value).then(() => J.run("voice.say", SAMPLE[lang.value], v)), tr("Голос"));
    voice.placeholder = tr("Загружаю голоса");
    const wake = J.toggle(false, () => J.run("wake"), tr("Откликаться на «Джарвис»"));
    const setup = h("section.setup", h("h2", tr("Как я работаю")), J.row(tr("Модель"), model), J.row(tr("Язык"), lang), J.row(tr("Голос"), voice), J.row(tr("«Джарвис»"), wake));

    // what can be connected, never urgent: «Потом» puts it away, the settings keep it
    const OFFERS = { telegram: ["telegram", tr("Подключить Telegram"), tr("Jarvis расскажет, кто написал, и ответит за вас."), tr("Подключить")],
      local: ["cpu", tr("Ответы без интернета"), tr("Поставьте небольшую модель на компьютер: она выручит, когда нет сети или кончились лимиты."), tr("Подобрать модель")] };
    const offers = h("section.offers", { hidden: true, "aria-label": tr("Что ещё подключить") });
    const offer = async () => {
      const list = await J.call("offers").catch(() => []);
      if (J.same(offers, list)) return;
      offers.hidden = !list.length;
      J.fill(offers, list.map((id) => { const [icon, title, text, go] = OFFERS[id]; return h("div.offer", J.icon(icon), h("div", h("h2", title), h("p", text), h("div.tools", J.button(go, () => { J.setupAt = id; J.go("setup"); }),
        h("button.link", { type: "button", onclick: async () => { await J.run("offers.later", id); J.toast(tr("Хорошо. Это всегда есть в настройках.")); offer(); } }, tr("Потом"))))); }));
    };

    const asks = h("div.asks"), quota = h("div.quota");
    const page = h("div.page.home", hero, offers, h("div.home-grid", usage, setup),
      h("div.home-more", h("section", h("h2", tr("Спросить сразу")), asks),
        h("section", h("h2", tr("Ключи и лимиты")), quota)));

    // --- the sphere ---
    const sphere = new JarvisSphere(canvas, { x: .57, y: .5, size: .285, row: 5, fitW: .82, reveal: J.booted || !J.moves() ? false : undefined });
    J.sphere = sphere; sphere.skin(J.look);
    // a style pack may want the figure in another place
    const seat = () => Object.assign(sphere.opts, { x: .57, size: .285, fitW: .82, edge: false }, J.own().seat);
    seat();
    const pointer = (e) => {
      const b = canvas.getBoundingClientRect(), x = (e.clientX - b.left - b.width * .57) / b.width, y = (e.clientY - b.top - b.height / 2) / b.height;
      sphere.pointer(Math.max(-1, Math.min(1, x * 1.6)), Math.max(-1, Math.min(1, y * 1.6)));
    };
    const fit = () => {
      const room = hero.querySelector(".hero-text").clientWidth;
      if (!room) return;
      word.style.fontSize = "100px";
      const wide = word.getBoundingClientRect().width;
      word.style.fontSize = `${Math.min(210, Math.floor((room / wide) * 100))}px`;
    };

    // --- data ---
    let tip = 0, agenda = null;
    const say = () => {
      const s = J.state.scene;
      const text = s === "listen" && J.heard ? J.heard : agenda ? `${J.cap(agenda.when)}: ${agenda.text}` : TIPS[tip % TIPS.length];
      J.type(bubbleText, text, 18);
    };
    const apply = (st) => {
      J.type(now, st.text);
      const busy = !["wait", "error"].includes(st.scene);
      talk.querySelector("span").textContent = busy ? tr("Стоп") : tr("Говорить");
      if (talk._busy !== busy) { talk._busy = busy; talk.replaceChild(J.icon(busy ? "stop" : "mic"), talk.querySelector(".ico")); }
      wake.set(st.wake); say();
    };
    const modelOptions = (m) => { model.options([["", tr("Авто"), tr("По цепочке, с резервом")], ...m.options.map((r) => [r, short(r), r])], m.current); };
    const short = (ref) => { const [p, ...rest] = ref.split(":"); return `${J.cap(p)}: ${rest.join(":").split("/").pop()}`; };
    const refresh = async () => {
      const d = await J.run("home");
      if (!d) return;
      agenda = d.agenda; apply(d.state); modelOptions(d.models); lang.set(d.lang);
      connect.hidden = !d.needs_key; talk.hidden = d.needs_key;
      today.textContent = d.needs_key ? tr("Чтобы отвечать, мне нужен ключ. Это бесплатно, я покажу, где его взять.") : `${d.greeting}. ` + (d.requests_today || d.actions_today
        ? tr("Сегодня {0} к моделям{1}.", J.plural(d.requests_today, tr("запрос"), tr("запроса"), tr("запросов")), d.actions_today ? tr(" и {0}", J.plural(d.actions_today, tr("действие"), tr("действия"), tr("действий"))) : "") : tr("Сегодня вы ещё ничего не спрашивали."));
      if (!asks.children.length) J.fill(asks, d.actions.map((a) => h("button", { type: "button", "data-ico": "", onclick: () => J.ask(a.prompt) }, J.icon(a.icon), h("span", a.label))));
      if (!J.same(quota, d.quotas)) J.fill(quota, d.quotas.map((q) => [h("span", J.cap(q.provider)),
        h("span.keys", { title: tr("Рабочих ключей: {0} из {1}", q.ok, q.keys) }, Array.from({ length: q.keys }, (_, i) => h("i.mark" + (i < q.ok ? "" : i < q.ok + q.bad ? ".bad" : ".off")))),
        h("span.left", !q.keys ? tr("нет ключа") : q.requests != null ? tr("ещё {0}", J.plural(q.requests, tr("запрос"), tr("запроса"), tr("запросов"))) : q.ok === q.keys ? tr("готов") : tr("{0} из {1} работают", q.ok, q.keys))]));
      if (d.voice && voice.value !== d.voice) voice.set(d.voice);
    };
    const load = async () => {
      const d = await J.run("stats", range);
      if (!d || J.same(chart, range, d)) return;
      const top = d.models[0];
      summary.textContent = d.total ? `${J.plural(d.total, tr("запрос"), tr("запроса"), tr("запросов"))} ${SPAN[range]}.` + (top ? tr(" Чаще всего отвечает {0}.", short(top.model)) : "") : tr("Запросов {0} не было.", SPAN[range]);
      chart.show(d.points, tr("Запросы к моделям {0}: {1}", SPAN[range], d.total));
    };
    const voices = async () => {
      const d = await J.call("home").catch(() => null);          // the language first: each has its own voices
      const list = await J.call("voices", d ? d.lang : lang.value).catch(() => []);
      voice.placeholder = list.length ? tr("Выберите голос") : tr("Нет ключа для голосов");
      voice.options(list.map((v) => [v.id, v.name.split(" - ")[0], v.name.split(" - ")[1]]), d ? d.voice : "");
    };

    J.on("state", (st) => page.isConnected && apply(st));
    J.on("model", modelOptions);
    J.on("keys", () => { if (loaded) { voices(); refresh(); } });
    J.on("chat", () => { if (page.isConnected) { refresh(); load(); } });
    let timer = 0, tips = 0, loaded = false;

    /** The opening move of the style: how the figure and the name come in. */
    const letters = () => {
      const kind = J.style(), done = () => [...word.children].forEach((el) => { el.style.transform = el.style.filter = el.style.opacity = ""; });
      if (!J.moves()) return;
      if (kind === "pixel") {           // the letters drop in while the sphere is drawn
        anime.animate(word.children, { translateY: ["-1.1em", 0], opacity: [0, 1], duration: 620, delay: anime.stagger(75), ease: "steps(7)", onComplete: done });
      } else if (kind === "classic") { // the light of the ball finds the letters
        anime.animate(word.children, { opacity: [0, 1], filter: ["blur(18px)", "blur(0px)"], duration: 1300, delay: anime.stagger(130, { start: 500, from: "last" }), ease: "outSine", onComplete: done });
      } else {                          // any other style: the letters come up one by one
        anime.animate(word.children, { opacity: [0, 1], translateY: [22, 0], duration: 1700, delay: anime.stagger(150, { start: 250 }), ease: "outCubic", onComplete: done });
      }
    };

    const arrive = () => {
      if (!J.moves()) { sphere.reveal = 1; return; }
      const how = { pixel: [1700, 0, "inOutSine"], classic: [3000, 0, "linear"] }[J.style()] || [1800, 300, "inOutSine"];
      anime.animate(sphere, { reveal: [0, 1], duration: how[0], delay: how[1], ease: how[2] });
      letters();
    };

    return {
      el: page, arrive, letters, sphere, ready: refresh,
      /** Where the figure stands in the window: x, y, radius. */
      seat() { const b = canvas.getBoundingClientRect(), o = sphere.opts; return [b.left + b.width * o.x, b.top + b.height * o.y, Math.min(b.width * (o.fitW || 1), b.height) * o.size]; },
      restyle() { seat(); style.set(J.style()); fit(); chart.restyle(); refresh(); },   // a style may bring its own voice
      enter() {
        fit(); sphere.start(); refresh(); load(); offer();
        if (!loaded) { loaded = true; voices(); }
        document.addEventListener("pointermove", pointer, { passive: true });
        addEventListener("resize", fit);
        timer = setInterval(refresh, 8000); tips = setInterval(() => { tip++; say(); }, 14000);
        style.set(J.style()); if (chart.restyle) chart.restyle();
        if (!J.booted) arrive(); else sphere.reveal = 1;
        J.booted = true;
      },
      leave() { sphere.stop(); clearInterval(timer); clearInterval(tips); document.removeEventListener("pointermove", pointer); removeEventListener("resize", fit); },
    };
  };
})();
