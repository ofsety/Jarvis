/* Model text → DOM. Everything is inserted as text nodes, so nothing in an answer can become markup. */
(function () {
  "use strict";
  const { h } = J;
  const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))|(https?:\/\/[^\s<>"')\]]+)|(\*[^*\s][^*\n]*\*)/g;

  function inline(text) {
    const out = [];
    let at = 0;
    for (const m of text.matchAll(INLINE)) {
      if (m.index > at) out.push(text.slice(at, m.index));
      const t = m[0];
      if (m[1]) out.push(h("code", t.slice(1, -1)));
      else if (m[2]) out.push(h("b", t.slice(2, -2)));
      else if (m[3]) { const [, label, url] = t.match(/^\[([^\]]+)\]\((.+)\)$/); out.push(h("a", { href: url, title: url }, label)); }
      else if (m[4]) { const url = t.replace(/[.,;:!?]+$/, ""); out.push(h("a", { href: url }, url), t.slice(url.length)); }
      else out.push(h("em", t.slice(1, -1)));
      at = m.index + t.length;
    }
    out.push(text.slice(at));
    return out;
  }
  const lines = (list) => list.flatMap((l, i) => (i ? [h("br"), ...inline(l)] : inline(l)));

  function code(text, lang) {
    const copy = h("button.icon-btn", { type: "button", title: tr("Скопировать"), "aria-label": tr("Скопировать код"), "data-ico": "" }, J.icon("copy"));
    copy.addEventListener("click", async () => { await J.call("copy", text); copy.replaceChildren(J.icon("check")); J.playIcon(copy.firstChild); setTimeout(() => copy.replaceChildren(J.icon("copy")), 1500); });
    return h("div.code", h("header", h("span", lang || tr("код")), copy), h("pre", h("code", text)));
  }

  J.markdown = (text) => {
    const root = h("div.md"), rows = String(text || "").replace(/\r/g, "").split("\n");
    let i = 0, para = [];
    const flush = () => { if (para.length) root.append(h("p", lines(para))); para = []; };
    while (i < rows.length) {
      const row = rows[i];
      const fence = row.match(/^\s*```\s*([\w+#.-]*)/);
      if (fence) {
        flush(); const body = []; i++;
        while (i < rows.length && !/^\s*```\s*$/.test(rows[i])) body.push(rows[i++]);
        i++; root.append(code(body.join("\n"), fence[1])); continue;
      }
      const head = row.match(/^#{1,6}\s+(.+)/);
      if (head) { flush(); root.append(h("h3", inline(head[1]))); i++; continue; }
      if (/^\s*([-*•]|\d+[.)])\s+/.test(row)) {
        flush(); const numbered = /^\s*\d/.test(row), list = h(numbered ? "ol" : "ul");
        if (numbered) list.start = parseInt(row.trim(), 10);
        while (i < rows.length && /^\s*([-*•]|\d+[.)])\s+/.test(rows[i])) list.append(h("li", inline(rows[i++].replace(/^\s*([-*•]|\d+[.)])\s+/, ""))));
        root.append(list); continue;
      }
      if (/^\s*>/.test(row)) { flush(); const q = []; while (i < rows.length && /^\s*>/.test(rows[i])) q.push(rows[i++].replace(/^\s*>\s?/, "")); root.append(h("blockquote", lines(q))); continue; }
      if (/^\s*\|.*\|\s*$/.test(row) && /^\s*\|[\s:|-]+\|\s*$/.test(rows[i + 1] || "")) {
        flush(); const cells = (r) => r.trim().slice(1, -1).split("|").map((c) => c.trim());
        const table = h("table", h("tr", cells(row).map((c) => h("th", inline(c))))); i += 2;
        while (i < rows.length && /^\s*\|.*\|\s*$/.test(rows[i])) table.append(h("tr", cells(rows[i++]).map((c) => h("td", inline(c)))));
        root.append(table); continue;
      }
      if (!row.trim()) flush(); else para.push(row);
      i++;
    }
    flush();
    return root;
  };
})();
