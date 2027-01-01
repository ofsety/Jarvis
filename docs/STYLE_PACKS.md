# Style packs

A style pack is a folder that adds a whole interface style: colors, font, CSS, animation, a picture or a video in the
background. Jarvis finds it at the start and shows it next to the built-in styles. The `data/` folder is not in git, so
a pack stays on your computer.

```
data/styles/ice/
  style.json     required
  style.css      loaded after the styles of the program
  style.js       loaded after the scripts of the page
  card.jpg       any .jpg .png .webp .webm .mp4 .woff2
```

The name of the folder is the key of the style: 2 to 24 characters, `a-z`, `0-9` and `-`. Only files with these
extensions that lie directly in the folder are served. A script of a pack runs inside the Jarvis page: it has no network
and no access to files, but it can call everything the page can. Install only packs you trust.

## style.json

```json
{
  "name": {"ru": "Лёд", "es": "Hielo"},
  "note": "Cold and quiet",
  "font": "forum",
  "image": "card.jpg",
  "base": "ice",
  "bases": {
    "ice": {"name": "Ice", "paper": "#f3f5f8", "ink": "#20242e", "accent": "#1f3a78"}
  }
}
```

| Field | Meaning |
|---|---|
| `name`, `note` | text, or a text for each language |
| `font` | a font set from `FONT_SETS` in `ui_web/theme.py` |
| `image` | picture on the Appearance page |
| `bases` | base colors of the pack. Without them the style takes the built-in ones |
| `base` | the one it starts with |
| `use_bases` | which base colors can be chosen, if not simply its own |
| `voice` | the voice Jarvis has in this style, for each language: `{"en": "fish:<id>"}` or an id of Cartesia. Another voice picked while this style is on is kept for this style only |
| `greetings` | what Jarvis may say when he is called in this style, up to 8 short phrases for each language: `{"en": ["The ice holds."]}` |
| `rename` | other names for the built-in styles: `{"classic": "Moon"}` |
| `former` | older keys in the settings: `{"old-key": "ice"}` keeps what was chosen under the old key |

A pack with a mistake is skipped; the reason is on the Logs page.

## CSS

Everything belongs under `[data-style=ice]`. The variables `--paper`, `--ink`, `--accent` and `--light` (the color of
the current state) are set by the program. The style also applies to the figure over the desktop (`.over`).

## Script

The script may describe how the style moves. Every field is optional:

```js
J.packs.ice = {
  spring: { duration: .9, ease: [.22, 1, .36, 1] },   // Motion options for controls
  slow: 2400,                                         // drawing the chart, ms
  seat: { x: .5, size: .275 },                        // place of the figure on the Home page
  overlay: { ms: 1000, ease: "outCubic", y: 26 },     // how the figure over the desktop comes in
  type(el, text) { el.textContent = text; },          // how new text appears
};
```

A pack can also replace `J.backdrop`, which puts something behind the interface and an opening before it: `opens()`,
`open()` (a promise), `sync(page)` and `bare(on)`. The built-in styles have their own openings in `js/entrance.js`. The file names of the pack are in `J.look.files.ice`, their address is
`styles/ice/<file>`.
