/* Texts of the page. The Russian text is the key; lang.js (made by host.py) brings the current language. */
(function () {
  "use strict";
  const { strings } = window.JARVIS_LANG;
  /** tr("text with {0} and {1}", a, b) */
  window.tr = (text, ...args) => {
    const found = Object.hasOwn(strings, text) ? strings[text] : text;
    return args.length ? found.replace(/\{(\d+)\}/g, (_, i) => String(args[i])) : found;
  };
})();
