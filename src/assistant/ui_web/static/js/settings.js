/* Settings: model order, context, permissions, reply style, autostart, keys file. */
(function () {
  "use strict";
  const { h } = J;
  J.pages.settings = () => {
    const el = h("div.page"), wizard = (step) => { J.setupAt = step; J.go("setup"); };
    let d = null, shown = "", saved = "", unsaved = () => false;
    async function build() {
      const fresh = await J.run("settings");
      if (!fresh || (d && shown === JSON.stringify(fresh))) return;
      d = fresh; shown = JSON.stringify(d);
      const style = { ...d.style }, order = d.chain.map((c) => ({ ...c })), list = h("ul.order");
      const state = h("span"), button = J.button(tr("Сохранить"), save, { kind: "primary" });
      const values = () => ({ chain: order.filter((c) => c.on).map((c) => c.ref), threshold: threshold.get(), keep: keep.get(), max_out: max.get(), confirm: confirm.value, style: { ...style, custom: custom.value }, greetings: { enabled: hello.get(), builtin: ours.get(), custom: own.value.split("\n").map((x) => x.trim()).filter(Boolean) } });
      const check = () => { const dirty = JSON.stringify(values()) !== saved; button.disabled = !dirty; state.textContent = dirty ? tr("Есть несохранённые изменения") : ""; };
      const move = (i, by) => {
        const to = i + by; if (to < 0 || to >= order.length) return;
        const before = new Map([...list.children].map((li) => [li.dataset.ref, li.offsetTop]));
        [order[i], order[to]] = [order[to], order[i]]; models(); check();
        [...list.children].forEach((li) => { const dy = before.get(li.dataset.ref) - li.offsetTop; if (dy) J.spring(li, { y: [dy, 0] }); });
      };
      const models = () => J.fill(list, order.map((c, i) => h("li" + (c.on ? "" : ".off"), { "data-ref": c.ref }, h("i.n", i + 1), h("span", c.ref), J.iconButton("up", tr("Выше"), () => move(i, -1)), J.iconButton("down", tr("Ниже"), () => move(i, 1)), J.toggle(c.on, (v) => { c.on = v; models(); check(); }, tr("Использовать {0}", c.ref)))));
      models();
      const threshold = J.range(.5, .9, .05, d.threshold, (v) => tr("{0}% окна", Math.round(v * 100)), check, tr("Когда сжимать историю"));
      const keep = J.range(2, 40, 1, d.keep, (v) => J.plural(v, tr("сообщение"), tr("сообщения"), tr("сообщений")), check, tr("Сколько сообщений не сжимать"));
      const max = J.range(256, 8192, 256, d.max_out, (v) => J.plural(v, tr("токен"), tr("токена"), tr("токенов")), check, tr("Длина ответа"));
      const confirm = J.select([["high", tr("Только необратимое"), tr("Удаление, отправка, перезапись, git push, правки Claude Code")], ["medium", tr("Любые изменения"), tr("Ещё запись файлов, установка программ, команды")]], d.confirm, check, tr("Когда спрашивать"));
      const custom = h("textarea", { rows: "3", maxlength: String(d.custom_limit), placeholder: tr("Например: без эмодзи, не извиняйся, называй меня Алекс"), "aria-label": tr("Свои правила") }); custom.value = style.custom || ""; custom.addEventListener("input", check);
      const g = d.greetings;
      const hello = J.toggle(g.enabled, check, tr("Здороваться при вызове")), ours = J.toggle(g.builtin, check, tr("Готовые приветствия"));
      const own = h("textarea", { rows: "4", maxlength: String(g.max * (g.chars + 1)), placeholder: tr("Например: С возвращением, командир."), "aria-label": tr("Свои приветствия") }); own.value = g.custom.join("\n"); own.addEventListener("input", check);
      const sir = J.toggle(style.sir === "yes", (v) => { style.sir = v ? "yes" : "no"; check(); }, tr("Называть меня «сэр»"));
      const seg = (key, options) => J.segments(options, style[key], (v) => { style[key] = v; check(); }, key);
      // the figure over the desktop shows itself while the slider moves
      const percent = (v) => `${Math.round(v * 100)}%`, size = J.range(.5, 2, .05, d.overlay_scale, percent, (v) => J.run("overlay.resize", v), tr("Размер сферы"));
      let asked = 0;
      size.querySelector("input").addEventListener("input", () => { if (!asked) asked = requestAnimationFrame(() => { asked = 0; J.call("overlay.preview", size.get()).catch(() => {}); }); });
      J.fill(el, J.head(tr("Настройки"), null),
        J.section(tr("Как со мной говорить"), tr("Действует со следующего ответа. Можно и голосом: «Джарвис, отвечай короче»."), J.row(tr("Ответы в чате"), seg("length", d.options.length)), J.row(tr("Ответы голосом"), seg("voice_length", d.options.length)), J.row(tr("Тон"), J.select(d.options.tone, style.tone, (v) => { style.tone = v; check(); }, tr("Тон"))), J.row(tr("Обращение"), seg("address", d.options.address)), J.row(tr("Называть меня «сэр»"), sir), J.row(tr("Свои правила"), custom)),
        J.section(tr("Приветствия"), tr("Jarvis здоровается, когда вы нажали Win + Alt или сказали только «Джарвис». Можно не дослушивать и сразу говорить."),
          J.row(tr("Здороваться при вызове"), hello),
          J.row(tr("Готовые приветствия"), ours, tr("Складываются из частей и зависят от времени суток, тона, обращения и стиля")),
          J.row(tr("Свои приветствия"), own, tr("Каждое с новой строки, до {0}", g.max)),
          J.row(tr("Проверить"), J.button(tr("Послушать"), async () => { if (!button.disabled) await save(); const text = await J.run("settings.greet"); if (text) J.toast(text); }, { icon: "mic" }))),
        J.section(tr("Сфера по Win + Alt"), tr("Двигайте ползунок: сфера появится внизу экрана в новом размере."), J.row(tr("Размер сферы"), size),
          J.row(tr("Показывать текст, пока я говорю"), J.toggle(d.live_text, (v) => J.run("voice.set", "live_text", v), tr("Показывать текст, пока я говорю")), tr("Нажмите на текст, чтобы исправить его перед отправкой"))),
        J.section(tr("Разрешения"), null, J.row(tr("Когда спрашивать"), confirm, tr("Подтверждение всегда приходит отдельным окном или голосом"))),
        J.section(tr("Порядок моделей"), tr("Первая отвечает, остальные подменяют. Изменения порядка и памяти разговора вступят в силу после перезапуска."), list),
        J.section(tr("Память разговора"), null, J.row(tr("Сжимать историю, когда занято"), threshold), J.row(tr("Не сжимать последние"), keep), J.row(tr("Ответ не длиннее"), max)),
        J.section(tr("Запуск"), null, J.row(tr("Вместе с Windows"), J.toggle(d.autostart, async (v) => { const on = await J.run("settings.autostart", v); if (on !== undefined) J.toast(on ? tr("Jarvis будет запускаться с Windows") : tr("Автозапуск выключен")); }, tr("Запускать вместе с Windows")), tr("Тихо, значком у часов"))),
        J.section(tr("Подключения"), tr("Мастер проведёт по шагам"),
          J.row(tr("Ключи и голос"), J.button(tr("Открыть"), () => wizard(""), { icon: "key" })),
          J.row("Telegram", J.button(tr("Открыть"), () => wizard("telegram"), { icon: "telegram" })),
          J.row(tr("Ответы без интернета"), J.button(tr("Открыть"), () => wizard("local"), { icon: "cpu" }), tr("Небольшая модель Ollama на этом компьютере"))),
        J.section(tr("Файл с ключами"), tr("Значения ключей здесь и в логах не показываются. Сохранённый файл действует сразу."), h("p", d.keys.found ? d.keys.path : tr("Файла нет: {0}", d.keys.path)), h("p", d.keys.counts.map(([n, c]) => `${n}: ${c}`).join(", ")), h("div.tools", { style: "margin-top:12px" }, J.button(tr("Открыть папку"), () => J.run("settings.keys"), { icon: "file" }))),
        h("div.save-bar", state, button));
      saved = JSON.stringify(values()); check(); unsaved = () => JSON.stringify(values()) !== saved;
      async function save() {
        const v = values();
        try { await J.call("settings.save", v); saved = JSON.stringify(v); check(); state.textContent = tr("Сохранено"); J.toast(tr("Настройки сохранены")); } catch (e) { J.toast(e.message, "bad"); }
      }
    }
    // another style of the interface may have another manner: read again unless something is unsaved
    return { el, async ready() { if (!d || !unsaved()) await build(); } };
  };
})();
