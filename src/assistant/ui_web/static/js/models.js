/* Models: which one answers, state of the keys, speech services, recent failures. */
(function () {
  "use strict";
  const { h } = J;
  J.pages.models = () => {
    const chain = h("div"), keys = h("div"), speech = h("div"), errors = h("div"), choice = J.select([], "", (v) => J.run("model.set", v), tr("Кто отвечает первым"));
    const probe = J.button(tr("Проверить все"), async () => { probe.disabled = true; probe.querySelector("span").textContent = tr("Проверяю"); await J.run("models.probe"); probe.disabled = false; probe.querySelector("span").textContent = tr("Проверить все"); load(); }, { icon: "refresh", kind: "primary" });
    const el = h("div.page", J.head(tr("Модели"), tr("Только бесплатные. Если модель упёрлась в лимит, отвечает следующая по порядку, и разговор продолжается."), J.button(tr("Снять ключи с паузы"), async () => { await J.run("models.reset"); J.toast(tr("Ключи снова в работе")); load(); }), probe),
      J.section(tr("Порядок"), tr("Меняется в настройках"), J.row(tr("Кто отвечает первым"), choice), chain), J.section(tr("Ключи"), tr("Значения ключей нигде не показываются"), keys), J.section(tr("Речь"), null, speech), J.section(tr("Последние сбои"), null, errors));
    async function load() {
      const d = await J.run("models");
      if (!d || J.same(chain, d)) return;
      choice.options([["", tr("Авто, по порядку")], ...d.choice.options.map((r) => [r, r])], d.choice.current);
      J.fill(chain, h("table.grid-table", h("tr", ["", tr("Модель"), tr("Состояние"), tr("Окно, токенов")].map((t, i) => h("th" + (i === 3 ? ".num" : ""), t))),
        d.chain.map((m, i) => h("tr", h("td", i + 1), h("td", m.ref === d.active ? h("b", m.ref) : m.ref, m.ref === d.active ? h("small", tr("Отвечала последней")) : null, !m.good && m.detail ? h("small", m.detail) : null),
          h("td.tight", h("span.tag" + (m.good ? ".good" : ".bad"), m.good ? m.status : m.available ? m.status : m.status === tr("готова") ? tr("на паузе") : m.status), m.probe ? h("small", m.probe) : null), h("td.num", m.budget ? J.num(m.budget) : "")))));
      J.fill(keys, h("table.grid-table", h("tr", [tr("Ключ"), tr("Состояние"), tr("Ответов"), tr("Сбоев"), tr("Осталось запросов")].map((t, i) => h("th" + (i > 1 ? ".num" : ""), t))),
        d.keys.flatMap((p) => p.keys.length ? p.keys.map((k) => h("tr", h("td", k.label, h("small", k.fingerprint)), h("td", h("span.tag" + (k.good ? ".good" : ".bad"), k.status), k.cooldown ? h("small", tr("ещё {0} с", Math.ceil(k.cooldown))) : null, k.error ? h("small", k.error) : null), h("td.num", J.num(k.ok)), h("td.num", J.num(k.failed)), h("td.num", k.requests == null ? tr("не сообщает") : J.num(k.requests))))
          : h("tr", h("td", J.cap(p.provider)), h("td", { colSpan: 4 }, tr("Ключа нет"))))));
      J.fill(speech, d.speech.map((s) => J.row(`${s.kind === "stt" ? tr("Распознаёт") : tr("Говорит")}: ${s.name}`, h("span", h("span.tag" + (s.good ? ".good" : ".bad"), s.good ? tr("готов") : tr("недоступен")), s.error ? h("small", " " + s.error) : null))));
      J.fill(errors, d.errors.length ? h("div.list", d.errors.map((e) => h("div.item", h("p", e.message, h("small", e.title)), h("small", J.when(e.at, true))))) : h("p", tr("Сбоев не было.")));
    }
    let t = 0;
    J.on("model", (m) => choice.set(m.current));
    return { el, ready: load, enter() { t = setInterval(load, 4000); }, leave() { clearInterval(t); } };
  };
})();
