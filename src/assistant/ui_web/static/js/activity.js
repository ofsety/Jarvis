/* Activity feed and logs. */
(function () {
  "use strict";
  const { h } = J;
  J.pages.activity = () => {
    const rows = h("div.list"), task = h("p"), stop = J.button(tr("Остановить"), () => J.run("stop"), { icon: "stop" });
    let kind = "", ready = false;
    const filter = J.select([["", tr("Все события")]], "", (v) => { kind = v; load(); }, tr("Показать"));
    filter.style.width = "260px";
    const el = h("div.page", J.head(tr("Активность"), tr("Что Jarvis делал: инструменты, смены моделей, ошибки, разрешения."), filter), h("div.bar", task, h("div.push", stop)), rows);
    const line = (e) => h("div.item", h("p", e.message || e.title, e.message ? h("small", e.title) : null), h("small", J.when(e.at, true)));
    async function load() {
      const d = await J.run("activity", kind);
      if (!d || J.same(rows, kind, d, J.state.busy)) return;
      if (!ready) { ready = true; filter.options([["", tr("Все события")], ...d.kinds]); }
      task.textContent = d.task ? tr("Сейчас: {0}, {1}{2}.", d.task.title, d.task.status, d.task.total ? tr(", шагов {0} из {1}", d.task.done, d.task.total) : "") : tr("Сейчас задач нет.");
      stop.hidden = !d.task && !J.state.busy;
      J.fill(rows, d.rows.length ? d.rows.map(line) : J.empty(tr("Событий пока нет.")));
    }
    J.on("activity", (e) => { if (!el.isConnected || (kind && e.kind !== kind)) return; const n = line(e); rows.prepend(n); rows._key = ""; J.spring(n, { opacity: [0, 1], x: [-14, 0] }); });
    return { el, ready: load };
  };

  // The log file is JSON lines; people read "time, message", anything else stays as it is.
  function logLine(raw) {
    let o = null;
    try { o = JSON.parse(raw); } catch { /* traceback or plain text */ }
    if (!o || typeof o !== "object" || !o.message) {
      return h("div" + (/\b(ERROR|CRITICAL)\b/.test(raw) ? ".e" : /\bWARNING\b/.test(raw) ? ".w" : ""), raw || " ");
    }
    const at = new Date(o.ts), two = (n) => String(n).padStart(2, "0");
    const time = isNaN(at) ? "" : `${two(at.getDate())}.${two(at.getMonth() + 1)} ${two(at.getHours())}:${two(at.getMinutes())}:${two(at.getSeconds())}`;
    const cls = o.level === "ERROR" || o.level === "CRITICAL" ? ".e" : o.level === "WARNING" ? ".w" : "";
    return h("div.log" + cls, h("time", time), h("span", String(o.message), h("small", String(o.logger || "")), o.exception || o.exc_info ? h("pre", String(o.exception || o.exc_info)) : null));
  }

  J.pages.logs = () => {
    const box = h("div.logbox"), where = h("p");
    let last = "", t = 0;
    const el = h("div.page", h("header.page-head", h("div", h("h1", tr("Логи")), where)), box);
    async function load() {
      const d = await J.run("logs");
      if (!d || d.text === last || String(getSelection())) return;
      const stage = el.parentElement, end = !last || (stage && stage.scrollHeight - stage.scrollTop - stage.clientHeight < 120);
      last = d.text; where.textContent = tr("{0}. Последние 400 строк, ключи скрыты.", d.path);
      J.fill(box, d.text.trimEnd().split("\n").map(logLine));
      if (end && stage) stage.scrollTop = stage.scrollHeight;
    }
    let seen = false;
    return { el, ready: load, enter() { if (!seen) { seen = true; const s = el.parentElement; s.scrollTop = s.scrollHeight; } t = setInterval(load, 2500); }, leave() { clearInterval(t); } };
  };
})();
