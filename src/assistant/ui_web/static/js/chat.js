/* Chat: conversations, messages, tool steps, composer. */
(function () {
  "use strict";
  const { h } = J;
  J.pages.chat = () => {
    const find = h("input", { type: "search", placeholder: tr("Поиск"), "aria-label": tr("Поиск по разговорам") });
    const talks = h("div.talks-list");
    const title = h("h1"), stream = h("div.stream"), inner = h("div.stream-in"), banner = h("div.resume", { hidden: true });
    stream.append(inner);
    const model = J.select([], "", (v) => J.run("model.set", v), tr("Модель"));
    const input = h("textarea", { rows: "1", placeholder: tr("Напишите Jarvis"), "aria-label": tr("Сообщение") });
    const mic = J.iconButton("mic", tr("Сказать голосом (Win + Alt)"), () => J.run("listen"));
    const send = J.iconButton("send", tr("Отправить (Enter)"), () => submit(), "primary");
    const stop = J.iconButton("stop", tr("Остановить ответ и речь"), () => J.run("stop"), "primary");
    const speak = J.toggle(false, (v) => J.run("chat.speak", v), tr("Озвучивать ответы"));
    const el = h("div.page.fixed", h("div.chat",
      h("aside.talks", h("div.talks-top", find, J.iconButton("plus", tr("Новый разговор"), fresh)), talks),
      h("section.room", h("header.room-head", title, model), banner, stream,
        h("div.composer", h("div.composer-in", input, mic, stop, send),
          h("div.composer-foot", h("span", tr("Enter отправляет, Shift + Enter переносит строку")), h("label", h("span", tr("Озвучивать ответы")), speak))))));

    const grow = () => { input.style.height = "auto"; input.style.height = Math.min(200, input.scrollHeight) + "px"; };
    input.addEventListener("input", grow);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); } });
    async function submit() {
      const text = input.value.trim();
      if (!text) return input.focus();
      if (J.state.busy) return J.toast(tr("Jarvis ещё отвечает. Подождите или нажмите «Стоп»."));
      input.value = ""; grow();
      try { await J.call("chat.send", text); } catch (e) { input.value = text; grow(); J.toast(e.message, "bad"); }
    }
    async function fresh() { await J.run("chat.new"); await list(); input.focus(); }

    async function list() {
      const rows = await J.run("chat.list", find.value);
      if (!rows || J.same(talks, find.value, rows)) return;
      J.fill(talks, rows.length ? rows.map((c) => h("div.talk" + (c.current ? ".on" : ""),
        h("button", { type: "button", title: c.title, onclick: async () => { await J.run("chat.open", c.id); list(); } },
          h("span", c.title), h("small", `${J.when(c.updated)}, ${J.plural(c.count, tr("сообщение"), tr("сообщения"), tr("сообщений"))}`)),
        h("div.acts", J.iconButton("edit", tr("Переименовать"), () => rename(c)), J.iconButton("trash", tr("Удалить"), () => remove(c)))))
        : h("p.empty", find.value ? tr("Ничего не нашлось.") : tr("Здесь появятся ваши разговоры.")));
    }
    async function rename(c) {
      const v = await J.form(tr("Название разговора"), [{ key: "title", label: tr("Название"), value: c.title }]);
      if (v) { await J.run("chat.rename", c.id, v.title); list(); draw(); }
    }
    async function remove(c) {
      if (await J.confirm(tr("Удалить разговор?"), tr("«{0}» исчезнет вместе с историей. Вернуть его не получится.", c.title), tr("Удалить"))) { await J.run("chat.delete", c.id); list(); draw(); }
    }

    const files = (paths) => paths.length ? h("div.files", paths.map((p) => h("button", { type: "button", title: tr("Показать в проводнике: {0}", p), "data-ico": "", onclick: () => J.run("file.show", p) }, J.icon("file"), h("span.link", p.split("\\").pop())))) : null;
    const bubble = (m) => {
      if (m.role === "tool") return h("div.step" + (m.ok ? "" : ".failed"), h("details", h("summary", { "data-ico": "" }, J.icon(m.ok ? "check" : "close"), h("span", m.ok ? m.label : tr("{0}: не получилось", m.label))), h("pre", m.text)), files(m.files));
      if (m.role === "user") return h("div.msg.user", h("div.body", m.text), m.at ? h("div.meta", h("span", J.when(m.at, true))) : null);
      return h("article.msg.jarvis", J.markdown(m.text), h("div.meta", h("span", `${J.when(m.at, true)}, ${m.model.split("/").pop() || "Jarvis"}`),
        h("button.link", { type: "button", onclick: () => J.run("copy", m.text).then(() => J.toast(tr("Ответ скопирован"))) }, tr("Скопировать")),
        h("button.link", { type: "button", onclick: () => J.run("voice.say", m.text) }, tr("Прочитать вслух"))));
    };
    const doingText = h("span"), doing = h("div.doing", h("div.bars", h("i"), h("i"), h("i"), h("i")), doingText);

    let shown = "", lastId = null, count = 0, end = true;       // end: the newest message must be in view
    async function draw() {
      const d = await J.run("chat");
      if (!d) return;
      if (lastId !== d.id) end = true;
      const near = stream.scrollHeight - stream.scrollTop - stream.clientHeight < 140 || end;
      title.textContent = d.title || tr("Новый разговор");
      model.options([["", tr("Авто"), tr("По цепочке, с резервом")], ...d.models.options.map((r) => [r, r.split("/").pop().replace(/^\w+:/, ""), r])], d.models.current);
      speak.set(d.speak);
      const key = JSON.stringify([d.id, d.messages, d.error]);
      if (key !== shown) {
        const grown = lastId === d.id && d.messages.length > count;
        shown = key;
        J.fill(inner, d.compacted ? h("p", h("small", tr("Сообщения до {0}-го сжаты для модели. Здесь они показаны целиком.", d.compacted))) : null,
          d.messages.length ? d.messages.map(bubble) : h("div.hello", h("h2", tr("О чём поговорим?")), h("p", tr("Напишите вопрос или попросите что-нибудь сделать: найти файл, написать в Telegram, включить музыку, запустить Claude Code. Опасные действия я сначала покажу и спрошу."))),
          d.error && !d.busy ? h("div.fail", tr("Не получилось ответить: {0}", d.error)) : null);
        const last = inner.lastElementChild;
        if (grown && last) J.spring(last, { y: [16, 0], opacity: [0, 1] }, { stiffness: 420, damping: 36 });
        lastId = d.id; count = d.messages.length;
      }
      live();
      if (near) stream.scrollTop = stream.scrollHeight;
      if (el.isConnected) end = false;
      const t = d.interrupted; banner.hidden = !t;
      if (t) J.fill(banner, h("div", h("b", tr("Не закончено: {0}", t.title)), t.total || t.next ? h("small", [t.total ? tr("Готово шагов: {0} из {1}.", t.done, t.total) : "", t.next ? tr(" Дальше: {0}", t.next) : ""]) : null),
        J.button(tr("Продолжить"), () => J.run("task.resume", t.id), { kind: "primary" }),
        J.button(tr("Отменить"), async () => { await J.run("task.cancel", t.id); draw(); }));
    }
    function live() {
      const st = J.state, busy = st.busy || ["think", "do", "listen", "speak"].includes(st.scene);
      stop.hidden = !busy; send.hidden = busy;
      doingText.textContent = st.text;
      if (busy) inner.append(doing); else doing.remove();
    }

    let wait = 0;
    find.addEventListener("input", () => { clearTimeout(wait); wait = setTimeout(list, 180); });
    J.on("chat", () => { if (el.isConnected) { draw(); list(); } });
    J.on("model", (m) => model.set(m.current));
    J.on("state", () => { if (el.isConnected) { const near = stream.scrollHeight - stream.scrollTop - stream.clientHeight < 140; live(); if (near) stream.scrollTop = stream.scrollHeight; } });
    J.on("activity", (e) => { if (el.isConnected && e.kind === "tool_call") draw(); });
    return {
      el, ready: () => Promise.all([draw(), list()]),
      enter() { grow(); if (end) stream.scrollTop = stream.scrollHeight; end = false; input.focus({ preventScroll: true }); draw(); list(); },
      leave() { end = stream.scrollHeight - stream.scrollTop - stream.clientHeight < 140; },
    };
  };
})();
