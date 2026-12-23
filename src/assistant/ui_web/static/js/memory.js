/* Memory: facts, contacts, projects, tasks, checkpoints. Everything can be edited by hand. */
(function () {
  "use strict";
  const { h } = J;
  const TABS = [["facts", tr("Обо мне")], ["contacts", tr("Контакты")], ["projects", tr("Проекты")], ["tasks", tr("Задачи")], ["checkpoints", tr("Снимки работы")]];
  const NOTE = { facts: tr("Предпочтения, правила и факты, которые вы просили запомнить. Обычные реплики сюда не попадают."), contacts: tr("Jarvis пишет только тем, кого однозначно нашёл здесь. Адресата и текст он покажет до отправки."),
    projects: tr("Проекты, решения и следующие шаги по ним."), tasks: tr("Поручения из нескольких шагов."), checkpoints: tr("По снимку следующая модель продолжает с того же места.") };
  const APPS = [["telegram", "Telegram"], ["discord", "Discord"], ["email", tr("Почта")], ["other", tr("Другое")]];
  J.pages.memory = () => {
    let tab = "facts", data = null;
    const find = h("input", { type: "search", placeholder: tr("Поиск"), "aria-label": tr("Поиск в памяти") }), note = h("p"), box = h("div"), add = J.button(tr("Добавить"), () => edit(null), { icon: "plus", kind: "primary" });
    const tabs = J.segments(TABS, tab, (v) => { tab = v; find.value = ""; load(); }, tr("Раздел памяти"));
    const el = h("div.page", h("header.page-head", h("div", h("h1", tr("Память")), note)), h("div.bar", tabs, h("div.find", find), h("div.push", add)), box);

    const acts = (row, extra) => h("div.acts", extra, J.iconButton("edit", tr("Изменить"), () => edit(row)), J.iconButton("trash", tr("Удалить"), () => remove(row)));
    async function remove(row, kind = tab) {
      const name = row.name || row.title || row.content;
      if (await J.confirm(tr("Удалить?"), tr("«{0}». Вернуть не получится.", name.slice(0, 160)), tr("Удалить"))) { await J.run("memory.delete", kind, row.id); load(); }
    }
    async function save(kind, item) { if (item) { await J.run("memory.save", kind, item); load(); } }
    async function edit(row) {
      const r = row || {}, title = row ? tr("Изменить") : tr("Добавить");
      if (tab === "facts") {
        const v = await J.form(row ? tr("Изменить запись") : tr("Что запомнить"), [{ key: "content", label: tr("Текст"), type: "area", value: r.content }, { key: "type", label: tr("Что это"), type: "select", options: data.types, value: r.type || "preference" },
          { key: "temporary", label: tr("Забыть через время"), type: "check", value: r.temporary }, { key: "days", label: tr("Через сколько дней"), type: "number", value: r.expires ? Math.max(1, Math.ceil((new Date(r.expires) - Date.now()) / 864e5)) : 7 }]);
        save("facts", v && { ...v, id: r.id });
      } else if (tab === "contacts") {
        const v = await J.form(tr("{0} контакт", title), [{ key: "name", label: tr("Имя"), value: r.name }, { key: "app", label: tr("Где"), type: "select", options: APPS, value: r.app || "telegram" }, { key: "username", label: tr("Ник или адрес"), value: r.username }, { key: "note", label: tr("Заметка"), value: r.note }]);
        save("contacts", v && { ...v, id: r.id });
      } else {
        const v = await J.form(tr("{0} проект", title), [{ key: "name", label: tr("Название"), value: r.name }, { key: "path", label: tr("Папка"), value: r.path }, { key: "tech", label: tr("Технологии"), value: r.tech, note: tr("через запятую") }, { key: "aliases", label: tr("Как ещё называете"), value: r.aliases, note: tr("через запятую") }, { key: "description", label: tr("Описание"), type: "area", value: r.description }]);
        save("projects", v && { ...v, id: r.id });
      }
    }
    const EMPTY = { facts: tr("Пока ничего. Скажите «Джарвис, запомни…» или добавьте запись сами."), contacts: tr("Контактов нет. Добавьте человека, чтобы писать ему голосом."), projects: tr("Проектов нет. Добавьте папку, над которой работаете."), tasks: tr("Больших поручений пока не было."), checkpoints: tr("Снимков ещё нет. Они появляются при смене модели и сжатии истории.") };
    const DRAW = {
      facts: (r) => h("div.item", h("div", h("p", r.content), h("small", `${J.cap(r.type_text)}, ${J.when(r.created)}${r.expires ? tr(", забуду: {0}", J.when(r.expires)) : ""}`)), acts(r)),
      contacts: (r) => h("div.item", h("div", h("p", h("b", r.name), ` ${r.username}`), h("small", [(APPS.find(([k]) => k === r.app) || [0, r.app])[1], r.note ? `, ${r.note}` : ""])), acts(r)),
      projects: (r) => h("section.block", h("div.block-head", h("h2", r.name), r.tech ? h("p", r.tech) : null, acts(r)), h("div.block-body", r.description ? h("p", r.description) : null, r.path ? h("small", r.path) : null,
        r.notes.map((n) => h("div.item", h("div", h("p", n.done ? h("s", n.content) : n.content), h("small", J.cap(n.kind))), h("div.acts", n.done ? null : J.iconButton("check", tr("Готово"), () => save("note", { id: n.id, done: true })), J.iconButton("trash", tr("Удалить"), () => remove(n, "note"))))),
        h("div", { style: "margin-top:12px" }, J.button(tr("Добавить заметку"), async () => { const v = await J.form(tr("Заметка к проекту"), [{ key: "content", label: tr("Текст"), type: "area" }, { key: "kind", label: tr("Что это"), type: "select", options: data.kinds, value: "note" }]); save("note", v && { ...v, project: r.id }); }, { icon: "plus" })))),
      tasks: (r) => { const el2 = h("div.item", h("div", h("p", r.title), h("small", [J.cap(r.status_text), r.total ? tr(", шагов {0} из {1}", r.done, r.total) : "", `, ${J.when(r.updated)}`, r.next && r.status !== "completed" ? tr(". Дальше: {0}", r.next) : ""])),
        h("div.acts", ["interrupted", "failed"].includes(r.status) ? J.iconButton("play", tr("Продолжить"), async () => { if ((await J.run("task.resume", r.id)) !== undefined) J.go("chat"); }) : null, J.iconButton("down", tr("Подробности"), async (e) => { const old = el2.querySelector(".detail"); if (old) return old.remove(); const t = await J.run("memory.task", r.id); if (t) el2.append(h("div.detail", [t.request, t.steps.map((s) => `${{ done: "[x]", failed: "[!]" }[s.status] || "[ ]"} ${s.text}`).join("\n"), t.actions.join("\n")].filter(Boolean).join("\n\n") || tr("Подробностей нет."))); void e; }), J.iconButton("trash", tr("Удалить"), () => remove(r)))); return el2; },
      checkpoints: (r) => { const el2 = h("div.item", h("div", h("p", r.task || tr("Разговор без задачи")), h("small", [J.when(r.created, true), r.reason ? `, ${r.reason}` : "", r.model ? `, ${r.model}` : ""])), h("div.acts", J.iconButton("down", tr("Показать"), () => { const old = el2.querySelector(".detail"); if (old) old.remove(); else el2.append(h("div.detail", r.text)); }))); return el2; },
    };
    async function load() {
      const want = tab, d = await J.run("memory", tab, find.value);
      if (!d || want !== tab || J.same(box, tab, find.value, d)) return;
      data = d; note.textContent = NOTE[tab]; add.hidden = !["facts", "contacts", "projects"].includes(tab);
      J.fill(box, d.rows.length ? h(tab === "projects" ? "div" : "div.list", d.rows.map(DRAW[tab])) : J.empty(find.value ? tr("Ничего не нашлось.") : EMPTY[tab]));
    }
    let t = 0; find.addEventListener("input", () => { clearTimeout(t); t = setTimeout(load, 180); });
    J.on("chat", () => el.isConnected && !document.querySelector("dialog") && load());
    return { el, ready: load };
  };
})();
