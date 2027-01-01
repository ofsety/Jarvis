/* The guided connection: which keys are needed, where to get them, where to put them. The keys go into the
   user's file in Notepad; the page only sees whether a line is filled and whether the key works. */
(function () {
  "use strict";
  const { h } = J;
  const STEPS = [
    { id: "groq", title: tr("Ответы и слух"), note: tr("Groq, нужен для начала"), lines: ["GROQ_API_KEY_1"],
      why: tr("Groq отвечает на вопросы и разбирает вашу речь. Это главный ключ: с ним Jarvis уже работает."),
      keys: [{ id: "groq", site: "console.groq.com", how: tr("Войдите, проще всего через Google. Нажмите Create API Key, дайте ключу любое имя и скопируйте его. Ключ начинается с gsk_ и показывается один раз.") }] },
    { id: "cartesia", title: tr("Живой голос"), note: tr("Cartesia, по желанию"), lines: ["CARTESIA_API_KEY_1"],
      why: tr("С Cartesia Jarvis говорит почти как человек. Без этого ключа он читает ответы голосом Windows."),
      keys: [{ id: "cartesia", site: "play.cartesia.ai", how: tr("Войдите и создайте новый ключ в разделе API Keys. Скопируйте его: он начинается с sk_car_.") }] },
    { id: "spare", title: tr("Запасные модели"), note: tr("NVIDIA и OpenRouter, по желанию"), lines: ["NVIDIA_API_KEY_1", "OPENROUTER_API_KEY_1"],
      why: tr("У бесплатных сервисов есть дневной лимит. Когда он кончится у одного, ответит другой, и разговор не прервётся. Хватит и одного из двух."),
      keys: [{ id: "nvidia", site: "build.nvidia.com", how: tr("NVIDIA: войдите, нажмите Generate API Key и скопируйте ключ. Он начинается с nvapi-.") },
        { id: "openrouter", site: "openrouter.ai", how: tr("OpenRouter: войдите, создайте ключ и скопируйте его. Он начинается с sk-or-.") }] },
    { id: "telegram", title: "Telegram", note: tr("По желанию, можно позже"), lines: ["TELEGRAM_API_ID", "TELEGRAM_API_HASH"],
      why: tr("Jarvis расскажет, кто и что написал, и ответит за вас. Перед отправкой он всегда показывает адресата и текст."), keys: [] },
    { id: "local", title: tr("Ответы без интернета"), note: tr("Ollama, по желанию"), lines: [],
      why: tr("Ollama держит небольшую модель прямо на компьютере. Это запас: она ответит в чате, когда интернета нет или бесплатные лимиты кончились. Она медленнее и проще облачных."), keys: [] },
    { id: "done", title: tr("Готово"), note: "", lines: [], keys: [] },
  ];
  const STATE = {
    empty: ["quiet", tr("жду ключ"), tr("Вставили? Сохраните файл: Ctrl + S.")],
    new: ["quiet", tr("проверяю"), tr("Ключ появился в файле, спрашиваю сервис.")],
    ok: ["good", tr("работает"), ""],
    bad: ["bad", tr("не подошёл"), tr("Сервис не принял ключ. Скопируйте его ещё раз, целиком.")],
    limit: ["good", tr("верный"), tr("Бесплатный лимит пока исчерпан. Ключ заработает сам, когда лимит обновится.")],
    offline: ["quiet", tr("не проверен"), tr("Сервис не ответил. Проверьте интернет.")],
  };
  const good = (s) => s === "ok" || s === "limit";

  J.pages.setup = () => {
    let d = null, step = "", timer = 0, tele = null, entered = false, loc = null, asking = false;
    const checking = new Set();
    const list = h("ol.steps"), body = h("div.step-body"), paper = h("div.paper"), foot = h("div.step-foot"), tools = h("div.tools");
    const login = h("div.step-login");
    const el = h("div.page.setup-page", J.head(tr("Подключим Jarvis"), tr("Jarvis думает и говорит через бесплатные сервисы. Каждый выдаёт вам ключ, длинный пароль для программ. Возьмите ключ на сайте, вставьте в файл, остальное Jarvis сделает сам."), tools),
      h("div.setup-grid", list, h("section", { "aria-live": "polite" }, body, foot)));

    const service = (id) => d.services.find((s) => s.id === id);
    const passed = (id) => id === "telegram" ? tele && tele.status === "ready" : id === "local" ? loc && loc.state === "ready" : id === "done" ? false
      : STEPS.find((s) => s.id === id).keys.some((k) => good(service(k.id).state));
    const at = () => STEPS.findIndex((s) => s.id === step);
    const open = (id) => { step = id; draw(); if (id === "local") local(); el.parentElement && (el.parentElement.scrollTop = 0); };
    const finish = async () => { await J.run("setup.done"); J.go("home"); };

    function steps() {
      J.fill(list, STEPS.map((s, i) => h("li", h("button" + (s.id === step ? ".on" : ""), { type: "button", "aria-current": s.id === step ? "step" : null, onclick: () => open(s.id) },
        h("i.n" + (passed(s.id) ? ".ok" : ""), passed(s.id) ? J.icon("check") : i + 1), h("span", s.title, s.note ? h("small", s.note) : null)))));
    }

    /** The user's file as it looks in Notepad; values are never shown. */
    function file(s) {
      const filled = (name) => d.filled.includes(name);
      return J.fill(paper, h("div.paper-name", "secrets.env"), d.lines.map((name) => {
        const here = s.lines.includes(name);
        return h("div.paper-line" + (here ? ".here" : ""), h("span", name + "="), filled(name) ? h("b", { title: tr("Строка заполнена, значение скрыто") }, "••••••••") : here ? h("em", tr("вставьте сюда")) : null);
      }));
    }

    const status = (id, many) => {
      const s = service(id), [tone, word, note] = STATE[s.state], text = (!good(s.state) && s.hint) || note;
      return h("div.key-state", many ? h("b", s.name) : null, h("span.tag." + (s.hint && !good(s.state) ? "bad" : tone), s.hint && s.state === "empty" ? tr("не там") : word), text ? h("span", text) : null,
        ["offline", "bad"].includes(s.state) ? h("button.link", { type: "button", onclick: () => check(id) }, tr("Проверить ещё раз")) : null);
    };
    const site = (url, name) => h("a.btn", { href: url, "data-ico": "" }, J.icon("arrow"), h("span", tr("Открыть {0}", name)));
    const openFile = () => J.button(tr("Открыть файл"), async () => { await J.run("setup.file"); load(); }, { icon: "file", kind: "primary" });
    const put = (text) => h("li", h("p", text), openFile(), paper);

    function draw() {
      const s = STEPS[at()], ok = passed(step);
      steps();
      if (step === "done") return last();
      if (step === "local") return spare(s);
      file(s);
      const todo = s.keys.map((k) => h("li", h("p", k.how), site(service(k.id).site, k.site)));
      let inside, news = [];
      if (step !== "telegram") inside = [h("ol.todo", todo, put(tr("Откройте файл, поставьте курсор сразу после знака = и нажмите Ctrl + V. Затем сохраните файл: Ctrl + S."))),
        d.file_hint ? h("p.fail", d.file_hint) : null], news = s.keys.map((k) => status(k.id, s.keys.length > 1));
      else if (d.telegram.filled) inside = [login];
      else inside = [h("ol.todo",
        h("li", h("p", tr("Откройте сайт Telegram и введите свой номер. Код для входа придёт сообщением в Telegram.")), site(d.telegram.site, "my.telegram.org")),
        h("li", h("p", tr("Выберите API development tools. В полях App title и Short name напишите любое слово латиницей, например jarvisapp, и нажмите Create application."))),
        put(tr("Скопируйте App api_id и App api_hash в свои строки файла. Затем сохраните файл: Ctrl + S.")))], news = h("div.key-state", h("span.tag." + (d.telegram.hint ? "bad" : "quiet"), d.telegram.hint ? tr("почти") : tr("жду данные")), h("span", d.telegram.hint || tr("Вставили? Сохраните файл: Ctrl + S.")));
      if (inside[0] !== login || !body.contains(login)) J.fill(body, h("h2", s.title), h("p.lead", s.why), inside);   // a number being typed stays
      const next = STEPS[at() + 1].id, skip = step === "telegram" ? tr("Подключить позже") : tr("Пропустить");
      J.fill(foot, h("div.news", news), at() ? J.button(tr("Назад"), () => open(STEPS[at() - 1].id)) : null, h("i.push"),
        J.button(ok ? tr("Дальше") : skip, () => open(next), { kind: ok ? "primary" : "" }));
    }

    /** The model on this computer. */
    function spare(s) {
      const l = loc || {}, gb = (n) => tr("{0} ГБ", J.num(n));
      const act = (method) => async () => { const run = J.run(method); setTimeout(local, 250); await run; local(); };
      const mine = l.ram ? h("p.pc", l.vram ? tr("Ваш компьютер: {0} памяти, видеокарта {1}.", gb(l.ram), gb(l.vram)) : tr("Ваш компьютер: {0} памяти.", gb(l.ram)), " ",
        l.model && l.state !== "ready" ? tr("Подойдёт {0}, загрузка {1}.", l.model, gb(l.size)) : "") : null;
      const install = (text) => J.button(text, act("local.install"), { kind: "primary" });
      const inside = !loc ? h("p", tr("Смотрю, что подойдёт компьютеру"))
        : l.state === "weak" ? h("p", tr("Для такой модели нужно хотя бы 8 ГБ памяти. Пропустите этот шаг: в облаке Jarvis работает так же хорошо."))
          : !l.room ? h("p", tr("На диске мало места. Освободите его и вернитесь сюда."))
            : l.state === "absent" ? h("ol.todo", h("li", h("p", tr("Скачайте Ollama, около 2 ГБ, и запустите файл. Нажмите Install. Регистрация не нужна.")), h("a.btn.primary", { href: l.site, "data-ico": "" }, J.icon("arrow"), h("span", tr("Скачать Ollama")))),
              h("li", h("p", tr("Вернитесь сюда. Jarvis сам заметит Ollama и предложит поставить модель."))))
              : l.state === "stopped" ? J.button(tr("Запустить Ollama"), act("local.start"), { kind: "primary" })
                : l.state === "pulling" ? h("div.pull", h("div.meter", h("i", { style: `width:${l.percent}%` })), h("p", tr("Загружаю модель: {0}%. Можно пользоваться Jarvis дальше.", l.percent)), J.button(tr("Остановить"), act("local.stop")))
                  : l.state === "ready" ? h("p", h("span.tag.good", tr("работает")), " ", tr("{0} стоит в запасе и ответит последней, если облачные модели недоступны.", l.model))
                    : install(tr("Установить модель"));
      J.fill(body, h("h2", s.title), h("p.lead", s.why), mine, h("div.step-login", inside), l.error && l.state !== "pulling" ? h("p.fail", l.error) : null);
      const ok = l.state === "ready" || l.state === "pulling";
      J.fill(foot, J.button(tr("Назад"), () => open("telegram")), h("i.push"), J.button(ok ? tr("Дальше") : tr("Установить позже"), () => open("done"), { kind: ok ? "primary" : "" }));
    }
    async function local() {
      if (asking) return;
      asking = true;
      const fresh = await J.run("local");
      asking = false;
      if (!fresh) return;
      const same = JSON.stringify(fresh) === JSON.stringify(loc);
      loc = fresh;
      if (!same && step) step === "local" ? draw() : steps();
    }

    function last() {
      const have = d.services.filter((s) => good(s.state)).map((s) => s.name);
      if (tele && tele.status === "ready") have.push("Telegram");
      if (passed("local")) have.push("Ollama");
      const row = (name, text) => h("li", h("b", name), h("span", text));
      if (d.needs_key) J.fill(body, h("h2", tr("Остался один ключ")), h("p.lead", tr("Без ключа Groq, NVIDIA или OpenRouter Jarvis не сможет отвечать. Его можно добавить сейчас или позже: кнопка останется на главной.")));
      else J.fill(body, h("h2", tr("Jarvis готов")), have.length ? h("p.lead", tr("Подключено: {0}.", have.join(", "))) : null, h("ul.ways",
        row("Win + Alt", tr("Нажмите в любой программе и говорите.")),
        row(tr("Чат"), tr("Напишите вопрос, если говорить неудобно.")),
        row(tr("«Джарвис»"), tr("Включите на главной, и он откликнется на имя.")),
        row(tr("Настройки"), tr("Здесь можно вернуться к ключам и подключить остальное."))));
      J.fill(foot, J.button(tr("Назад"), () => open("local")), h("i.push"), d.needs_key ? J.button(tr("Позже"), finish) : null,
        d.needs_key ? J.button(tr("Добавить ключ"), () => open("groq"), { kind: "primary" }) : J.button(tr("Начать"), finish, { kind: "primary" }));
    }

    async function check(id) {
      if (checking.has(id)) return;
      checking.add(id);
      service(id).state = "new"; draw();
      await J.run("setup.check", id);
      checking.delete(id);
      load();
    }
    async function load() {
      const fresh = await J.run("setup");
      if (!fresh) return;
      if (!step) { d = fresh; if (entered) begin(); return; }
      checking.forEach((id) => { fresh.services.find((s) => s.id === id).state = "new"; });
      if (step === "local") local();
      const same = JSON.stringify(fresh) === JSON.stringify(d), had = d && d.telegram.filled;
      d = fresh;
      if (d.telegram.filled && (!had || !tele)) signIn();
      if (!d.telegram.filled) tele = null;
      if (!same && step !== "local") draw();
      d.services.filter((s) => s.state === "new").forEach((s) => check(s.id));
    }
    /** The login itself is the one of the Tools page. */
    function signIn() { tele = { status: "" }; J.telegram(login, (t) => { const before = tele && tele.status; tele = t; if (t.status !== before && step) draw(); }); }

    return {
      el,
      async ready() { entered = false; step = ""; await load(); },
      enter() {
        entered = true;
        timer = setInterval(load, 1500);
        if (d) begin(); else load();
      },
      leave() { clearInterval(timer); },
    };
    function begin() {
      J.fill(tools, d.first ? J.segments([["ru", "Русский"], ["es", "Español"]], J.lang, (v) => J.run("lang.set", v), tr("Язык")) : J.button(tr("На главную"), () => J.go("home"), { icon: "home" }));
      step = J.setupAt || (STEPS.find((s) => s.keys.length && !passed(s.id)) || STEPS[3]).id; J.setupAt = "";
      if (d.telegram.filled) signIn();
      draw(); local();
      d.services.filter((s) => s.state === "new").forEach((s) => check(s.id));
    }
  };
})();
