/* Voice: wake word, push to talk, how Jarvis sounds, microphone. */
(function () {
  "use strict";
  const { h } = J;
  J.pages.voice = () => {
    const el = h("div.page"), canvas = h("canvas", { "aria-hidden": "true" }), now = h("p.now"), heard = h("div.heard"), meter = h("i");
    let sphere = null, d = null, ready = false;
    const set = (key) => (v) => J.run("voice.set", key, v);
    const ptt = h("button.ptt", { type: "button", "aria-label": tr("Удерживайте и говорите"), title: tr("Удерживайте и говорите") }, canvas);
    let down = false;
    const press = (on) => { if (on === down) return; down = on; J.run("voice.ptt", on); };
    ptt.addEventListener("pointerdown", (e) => { ptt.setPointerCapture(e.pointerId); press(true); });
    ptt.addEventListener("pointerup", () => press(false)); ptt.addEventListener("pointercancel", () => press(false));
    ptt.addEventListener("keydown", (e) => { if (e.key === " " && !e.repeat) { e.preventDefault(); press(true); } });
    ptt.addEventListener("keyup", (e) => { if (e.key === " ") press(false); });
    document.addEventListener("keydown", (e) => { if (e.key === "F9" && el.isConnected && !e.repeat) { e.preventDefault(); press(!down); } });
    const lines = [];

    async function load() {
      d = await J.run("voice");
      if (!d) return;
      if (!ready) { ready = true; build(); }
      wake.set(d.wake);
      if (d.heard && !lines.length) J.fill(heard, h("p", d.heard));
      J.type(now, d.state.text);
    }
    let wake;
    function build() {
      wake = J.toggle(d.wake, () => J.run("wake"), tr("Откликаться на слово"));
      const voice = J.select([], d.voice, (v) => J.run("voice.choose", v, d.lang), tr("Голос")); voice.placeholder = tr("Загружаю голоса");
      const text = h("textarea", { rows: "2", "aria-label": tr("Текст для проверки") }); text.value = tr("Привет! Я Jarvis. Так я звучу.");
      const mic = J.select([[null, tr("Микрофон Windows по умолчанию")]], null, (v) => J.run("voice.mic", v).then(() => J.toast(tr("Микрофон выбран"))), tr("Микрофон"));
      J.call("voices", d.lang).then((list) => { voice.placeholder = list.length ? tr("Выберите голос") : tr("Нет ключа для голосов"); voice.options(list.map((v) => [v.id, v.name.split(" - ")[0], v.name.split(" - ")[1]])); }).catch((e) => { voice.placeholder = tr("Голоса не загрузились"); voice.options([]); J.toast(e.message, "bad"); });
      J.put(el, J.head(tr("Голос"), tr("Скажите {0} и вопрос. Слово и конец фразы распознаются на этом компьютере, в облако уходит только сама фраза.", d.phrases.map((p) => `«${p}»`).join(tr(" или ")))),
        h("section.block", { style: "grid-template-columns:1fr" }, h("div.talkbox", ptt, h("div", now, h("p", h("small", tr("Удерживайте фигуру или пробел и говорите. F9 начинает и заканчивает запись, Win + Alt работает из любой программы."))), h("div.meter", { title: tr("Громкость микрофона") }, meter), heard))),
        J.section(tr("Голосовая активация"), null,
          J.row(tr("Откликаться на «Джарвис»"), wake), J.row(tr("Включать при запуске"), J.toggle(d.autostart, set("autostart"), tr("Включать при запуске"))),
          J.row(tr("Слушать дальше после ответа"), J.range(0, 30, 1, d.continuation, (v) => (v ? tr("{0} с", v) : tr("не слушать")), set("continuation"), tr("Слушать дальше после ответа")), tr("Можно уточнить без слова «Джарвис». Столько же он ждёт речь после вызова")),
          J.row(tr("Чувствительность к «Hey Jarvis»"), J.range(.2, .95, .05, d.threshold, (v) => (v < .4 ? tr("высокая") : v < .65 ? tr("обычная") : tr("низкая")), set("threshold"), tr("Порог распознавания")), tr("Высокая чаще срабатывает случайно")),
          J.row(tr("Как перебить"), J.select([["auto", tr("Голосом, звук из динамиков")], ["headphones", tr("Голосом, я в наушниках")], ["wake", tr("Только словом или Win + Alt")]], d.barge, set("barge"), tr("Как перебить")), tr("Сработает после повторного включения активации"))),
        J.section(tr("Как я звучу"), tr("Синтез: ") + d.tts.join(tr(", затем ")), J.row(tr("Голос"), voice), J.row(tr("Проверка"), h("div", text, h("div", { style: "margin-top:10px" }, J.button(tr("Произнести"), () => J.run("voice.say", text.value, voice.value || ""), { icon: "play" }))))),
        J.section(tr("Запись по кнопке"), tr("Распознавание: ") + d.stt.join(tr(", затем ")),
          J.row(tr("Язык речи"), J.select([["auto", tr("Определять самому")], ["ru", tr("Русский")], ["en", "English"], ["uk", tr("Українська")], ["es", "Español"]], d.input_lang, set("input_lang"), tr("Язык речи"))),
          J.row(tr("Не дольше"), J.range(3, 60, 1, d.max_len, (v) => tr("{0} с", v), set("max_len"), tr("Длина записи"))),
          J.row(tr("Отправлять ассистенту"), J.toggle(d.to_agent, set("to_agent"), tr("Отправлять ассистенту")), tr("Выключите, чтобы только проверить распознавание")),
          J.row(tr("Озвучивать ответ"), J.toggle(d.speak_reply, set("speak_reply"), tr("Озвучивать ответ")))),
        J.section(tr("Микрофон"), null, J.row(tr("Устройство"), mic), J.button(tr("Найти микрофоны"), async (e) => {
          const b = e.currentTarget; b.disabled = true; const list = await J.run("voice.mics"); b.disabled = false;
          if (list) { mic.options([[null, tr("Микрофон Windows по умолчанию")], ...list.map((m) => [m.index, m.name])]); J.toast(tr("Нашлось: {0}", J.plural(list.length, tr("микрофон"), tr("микрофона"), tr("микрофонов")))); }
        }, { icon: "search" })));
      sphere = J.pttSphere = new JarvisSphere(canvas, { size: .29, row: 4, drift: 0, edge: true, reveal: false });
      sphere.skin(J.look); sphere.set(J.state.scene); if (el.isConnected) sphere.start();
    }
    J.on("state", (st) => { if (el.isConnected && ready) { J.type(now, st.text); wake.set(st.wake); if (st.scene !== "listen") meter.style.width = 0; } });
    J.on("level", (v) => { if (el.isConnected) meter.style.width = `${Math.round(v * 100)}%`; });
    J.on("voice", () => el.isConnected && load());
    J.on("heard", (m) => { lines.push(m); if (lines.length > 4) lines.shift(); J.fill(heard, lines.map((x) => h("p", h("b", x.role === "user" ? tr("Вы: ") : "Jarvis: "), x.text.slice(0, 300)))); });
    return { el, ready: load, enter() { if (sphere) { sphere.set(J.state.scene); sphere.start(); } }, leave() { if (sphere) sphere.stop(); press(false); }, wake() { if (sphere) sphere.start(); } };
  };
})();
