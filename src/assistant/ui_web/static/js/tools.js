/* Tools: what Jarvis can do, and the Telegram login. */
(function () {
  "use strict";
  const { h } = J;
  const MODE = { "": tr("Сразу"), ask: tr("Спросит"), depends: tr("Опасное спросит"), off: tr("Выключен") };
  /** The Telegram login in ``tg``; ``news`` hears about every change of the state. */
  J.telegram = async function telegram(tg, news = () => {}) {
    const again = () => telegram(tg, news);
    const d = await J.run("telegram");
    if (!d) return;
    const field = (label, attrs, button, act) => {
      const input = h("input", { "aria-label": label, ...attrs }), go = J.button(button, async () => { go.disabled = true; const v = input.value; input.value = ""; await act(v); go.disabled = false; }, { kind: "primary" });
      input.addEventListener("keydown", (e) => { if (e.key === "Enter") go.click(); });
      return J.row(label, h("div", { style: "display:flex;gap:12px;align-items:center" }, input, go));
    };
    const attempt = async (fn, ok) => { try { ok(await fn()); } catch (e) { J.toast(e.message, "bad"); } };
    const phone = () => J.fill(tg, h("p", tr("Войдите, чтобы Jarvis мог читать и писать сообщения.")), field(tr("Телефон"), { type: "tel", placeholder: "+7 900 000-00-00" }, tr("Получить код"), (v) => attempt(() => J.call("telegram.code", v), code)));
    const code = () => J.fill(tg, h("p", tr("Код пришёл в Telegram или по SMS.")), field(tr("Код"), { inputmode: "numeric", autocomplete: "off" }, tr("Войти"), (v) => attempt(() => J.call("telegram.login", v), (r) => (r === "password_needed" ? password() : again()))), h("button.link", { type: "button", onclick: phone }, tr("Другой номер")));
    const password = () => J.fill(tg, h("p", tr("У аккаунта включён пароль. Он уходит только в Telegram и нигде не сохраняется.")), field(tr("Пароль"), { type: "password", autocomplete: "off" }, tr("Подтвердить"), (v) => attempt(() => J.call("telegram.password", v), again)));
    if (d.status === "ready") J.fill(tg, J.row(tr("Вы вошли: {0}", d.me), J.button(tr("Выйти"), async () => { if (await J.confirm(tr("Выйти из Telegram?"), tr("Jarvis не сможет читать и отправлять сообщения, пока вы не войдёте снова."), tr("Выйти"))) { await J.run("telegram.logout"); again(); } })));
    else if (d.status === "logged_out") phone();
    else if (d.status === "not_configured") J.fill(tg, h("p", tr("Telegram ещё не подключён. Пока Jarvis открывает чат, а сообщение вы отправляете сами.")), h("div", { style: "margin-top:12px" }, J.button(tr("Подключить Telegram"), () => { J.setupAt = "telegram"; J.go("setup"); }, { icon: "telegram", kind: "primary" })));
    else J.fill(tg, h("p", d.text), h("button.link", { type: "button", onclick: again }, tr("Проверить ещё раз")));
    news(d);
  };

  J.pages.tools = () => {
    const box = h("div"), tg = h("div"), find = h("input", { type: "search", placeholder: tr("Найти умение"), "aria-label": tr("Найти умение") });
    let groups = [];
    const el = h("div.page", J.head(tr("Инструменты"), tr("Перед удалением, отправкой и другими необратимыми действиями Jarvis показывает, что собирается сделать, и ждёт ответа."), find), J.section("Telegram", null, tg), box);
    const draw = () => {
      const q = find.value.trim().toLowerCase();
      const live = groups.map((g) => ({ ...g, tools: g.tools.filter((t) => `${t.name} ${t.label} ${t.description}`.toLowerCase().includes(q)) })).filter((g) => g.tools.length);
      J.fill(box, live.length ? live.map((g) => J.section(g.title, null, h("table.grid-table.even", g.tools.map((t) => h("tr", h("td", { style: "width:32%" }, t.label, h("small", t.name)), h("td", { title: t.description }, t.description.length > 170 ? t.description.slice(0, 170) + "…" : t.description), h("td.tight", { style: "width:178px" }, h("span.tag" + (t.mode ? "" : ".quiet"), MODE[t.mode]))))))) : J.empty(tr("Такого умения нет. Попробуйте другое слово.")));
    };
    find.addEventListener("input", draw);

    let first = true, unset = false;
    return { el, async ready() { if (first) J.fill(tg, h("p", tr("Проверяю вход"))); const tele = first || unset ? J.telegram(tg, (t) => { unset = t.status === "not_configured"; }) : null; if (first) { first = false; groups = (await J.run("tools")) || []; draw(); } await tele; } };
  };
})();
