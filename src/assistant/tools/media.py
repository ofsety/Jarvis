"""Music and sound: media keys, system volume, Spotify.

* ``media_control`` presses the Windows media keys (play/pause, next,
  previous) — they reach whatever plays: Spotify, the browser, a player —
  and sets the system volume (pycaw: exact percent, mute).
* ``spotify`` drives the Spotify web player in the Jarvis Chrome window
  (assistant/tools/webdrive.py): search and play a song, like it, add it to
  a playlist. Since February 2026 the Spotify Web API needs a Premium owner
  and a developer app, so the player page is used instead; the user logs in
  there once (the window is shown and Jarvis says so). Nothing is bought or
  subscribed to: Jarvis never clicks anything in payment or account pages.
"""
from __future__ import annotations

import logging
import time
import urllib.parse
from typing import Any, Callable

from assistant.i18n import tr
from assistant.tools.base import Tool, ToolPermission, ToolResult

logger = logging.getLogger(__name__)

VK = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1, "stop": 0xB2}


def press_key(vk: int) -> None:
    import ctypes

    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP


class SystemVolume:
    """Master volume of the default output device (pycaw)."""

    def _endpoint(self) -> Any:
        from pycaw.pycaw import AudioUtilities

        return AudioUtilities.GetSpeakers().EndpointVolume

    def get(self) -> tuple[int, bool]:
        ep = self._endpoint()
        return round(ep.GetMasterVolumeLevelScalar() * 100), bool(ep.GetMute())

    def set(self, percent: int) -> None:
        ep = self._endpoint()
        ep.SetMasterVolumeLevelScalar(max(0, min(100, percent)) / 100, None)
        if percent > 0:
            ep.SetMute(0, None)

    def mute(self, on: bool) -> None:
        self._endpoint().SetMute(1 if on else 0, None)


class MediaControlTool(Tool):
    name = "media_control"
    group = "media"
    description = ("Музыка и звук: action = play_pause | next | previous | stop (медиаклавиши: работают для "
                   "Spotify, браузера, плееров) | volume (value — проценты 0..100) | louder | quieter "
                   "(value — на сколько процентов, по умолчанию 10) | mute | unmute | status.")
    permission = ToolPermission.LOW
    has_side_effects = False  # «ещё громче» twice is meant twice
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["play_pause", "next", "previous", "stop", "volume", "louder",
                                              "quieter", "mute", "unmute", "status"]},
        "value": {"type": "integer"}}, "required": ["action"]}

    def __init__(self, volume: SystemVolume | None = None, press: Callable[[int], None] | None = None) -> None:
        self.volume = volume or SystemVolume()
        self._press = press or press_key

    def execute(self, **kwargs: Any) -> ToolResult:
        action = str(kwargs.get("action") or "")
        try:
            if action in VK:
                self._press(VK[action])
                return ToolResult.success(data={"pressed": action}, tool_name=self.name)
            level, muted = self.volume.get()
            if action == "volume":
                self.volume.set(int(kwargs.get("value", level)))
            elif action in ("louder", "quieter"):
                step = abs(int(kwargs.get("value") or 10))
                self.volume.set(level + step if action == "louder" else level - step)
            elif action in ("mute", "unmute"):
                self.volume.mute(action == "mute")
            elif action != "status":
                return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)
            level, muted = self.volume.get()
            return ToolResult.success(data={"volume": level, "muted": muted}, tool_name=self.name)
        except Exception as exc:
            return ToolResult.failure(tr("Звук недоступен: {0}: {1}", type(exc).__name__, exc), tool_name=self.name)


# --- Spotify web player -----------------------------------------------------------

SPOTIFY = "https://open.spotify.com"

#: JavaScript helpers run in the page (selectors: Spotify's data-testid attributes, texts in ru/en).
_JS_STATE = """(() => {
  const login = document.querySelector('[data-testid="login-button"]');
  const user = document.querySelector('[data-testid="user-widget-link"], [data-testid="user-widget-avatar"]');
  return {logged_in: !login && !!user, login_button: !!login};
})()"""

_JS_FIRST_ROW = """(() => {
  const row = document.querySelector('[data-testid="tracklist-row"]');
  if (!row) return null;
  const title = row.querySelector('a[href*="/track/"] div, a[href*="/track/"]');
  const artists = [...row.querySelectorAll('a[href*="/artist/"]')].map(a => a.textContent.trim());
  const link = row.querySelector('a[href*="/track/"]');
  return {title: title ? title.textContent.trim() : row.innerText.split('\\n')[0],
          artists: [...new Set(artists)], href: link ? link.getAttribute('href') : ''};
})()"""

NOW_WIDGET = '[data-testid="now-playing-widget-v2"], [data-testid="now-playing-widget"]'
_JS_NOW_PLAYING = """(() => {
  const w = document.querySelector('%s');
  const btn = document.querySelector('[data-testid="control-button-playpause"]');
  let title = '', artists = [];
  if (w) {
    const t = w.querySelector('[data-testid="context-item-link"], [data-testid="context-item-info-title"]');
    title = t ? t.textContent.trim() : '';
    artists = [...w.querySelectorAll('[data-testid="now-playing-widget-v2-byline"] a, '
      + '[data-testid="context-item-info-artist"]')].map(a => a.textContent.trim()).filter(Boolean);
  }
  if (!title && document.title.includes(' • ')) {  // «Song • Artist» while playing
    const [a, b] = document.title.split(' • ');
    title = a.trim(); artists = artists.length ? artists : [b.trim()];
  }
  return {title, artists: [...new Set(artists)],
          playing: btn ? /pause|пауз|pausa/i.test(btn.getAttribute('aria-label') || '') : null};
})()""" % NOW_WIDGET


class SpotifyTool(Tool):
    name = "spotify"
    group = "media"
    description = ("Spotify (веб-плеер в окне Chrome Jarvis): action = play (query — песня/исполнитель: найти и "
                   "включить) | like (в «Любимые треки»: текущую или query) | add_to_playlist (playlist — "
                   "название; текущая песня или query) | now (что играет) | open. Если не выполнен вход — "
                   "окно откроется, попроси пользователя войти в Spotify, затем повтори.")
    permission = ToolPermission.LOW
    timeout = 60.0
    parameters = {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["play", "like", "add_to_playlist", "now", "open"]},
        "query": {"type": "string"}, "playlist": {"type": "string"}}, "required": ["action"]}

    def __init__(self, driver: Any = None) -> None:
        if driver is None:
            from assistant.tools.webdrive import WebDriver

            driver = WebDriver()
        self.driver = driver

    def execute(self, **kwargs: Any) -> ToolResult:
        from assistant.tools.cdp import CDPError

        action = str(kwargs.get("action") or "")
        try:
            page = self.driver.page(SPOTIFY, "open.spotify.com")
            state = page.wait_value(_JS_STATE, lambda s: s and (s["logged_in"] or s["login_button"]), 15)
            if not state or not state.get("logged_in"):
                page.show()
                return ToolResult.failure(
                    tr("Нужно войти в Spotify: окно Chrome Jarvis открыто на open.spotify.com — пусть пользователь "
                       "войдёт (один раз), потом повтори"), tool_name=self.name)
            if action == "open":
                page.show()
                return ToolResult.success(data={"opened": SPOTIFY}, tool_name=self.name)
            if action == "now":
                return ToolResult.success(data=page.evaluate(_JS_NOW_PLAYING) or {}, tool_name=self.name)
            if action == "play":
                return self._play(page, str(kwargs.get("query") or ""))
            if action == "like":
                return self._like(page, str(kwargs.get("query") or ""))
            if action == "add_to_playlist":
                return self._add_to_playlist(page, str(kwargs.get("playlist") or ""), str(kwargs.get("query") or ""))
            return ToolResult.failure(tr("Неизвестное действие {0}", action), tool_name=self.name)
        except CDPError as exc:
            return ToolResult.failure(f"Spotify: {exc}", tool_name=self.name)

    def _search(self, page: Any, query: str) -> dict[str, Any] | None:
        if not query.strip():
            raise_error(tr("нужно название песни"))
        page.navigate(f"{SPOTIFY}/search/{urllib.parse.quote(query.strip())}/tracks")
        return page.wait_value(_JS_FIRST_ROW, bool, 15)

    def _play(self, page: Any, query: str) -> ToolResult:
        row = self._search(page, query)
        if not row:
            return ToolResult.failure(tr("В Spotify не нашлось «{0}»", query), tool_name=self.name)
        # double click on the first row = play it (as a user does)
        page.dblclick('[data-testid="tracklist-row"]')
        time.sleep(1.5)
        now = page.evaluate(_JS_NOW_PLAYING) or {}
        return ToolResult.success(data={"playing": row.get("title"), "artists": row.get("artists"),
                                        "player": now}, tool_name=self.name)

    def _like(self, page: Any, query: str = "") -> ToolResult:
        if query.strip():
            if not self._search(page, query):
                return ToolResult.failure(tr("В Spotify не нашлось «{0}»", query), tool_name=self.name)
            target = '[data-testid="tracklist-row"]'
        else:
            target = NOW_WIDGET
        if not page.context_menu(target):
            return ToolResult.failure(tr("Сейчас ничего не играет"), tool_name=self.name)
        if not page.click_text(LIKE_ITEMS, scope='[data-testid="context-menu"]'):
            already = any(t.split("\n")[0].lower().startswith(("удалить из", "remove from", "eliminar de", "quitar de"))
                          and ("любим" in t.lower() or "liked" in t.lower() or "que te gustan" in t.lower())
                          for t in page.texts('[data-testid="context-menu"] [role="menuitem"]'))
            page.press_escape()
            if already:
                return ToolResult.success(data={"liked": True, "note": tr("уже в любимых")}, tool_name=self.name)
            return ToolResult.failure(tr("В меню трека нет пункта «Любимые треки»"), tool_name=self.name)
        return ToolResult.success(data={"liked": True, "song": query or tr("текущая")}, tool_name=self.name)

    def _pick_playlist(self, page: Any, playlist: str) -> bool:
        if _pick_playlist_on(page, playlist):
            return True
        # long lists: narrow with the menu's own search field, then pick
        if page.insert_text(PLAYLIST_SEARCH, playlist):
            time.sleep(1.0)
            return _pick_playlist_on(page, playlist)
        return False

    def _add_to_playlist(self, page: Any, playlist: str, query: str) -> ToolResult:
        if not playlist.strip():
            return ToolResult.failure(tr("Нужно название плейлиста"), tool_name=self.name)
        if query.strip():
            if not self._search(page, query):
                return ToolResult.failure(tr("В Spotify не нашлось «{0}»", query), tool_name=self.name)
            target = '[data-testid="tracklist-row"]'
        else:
            target = NOW_WIDGET
        if not page.context_menu(target):
            return ToolResult.failure(tr("Не удалось открыть меню трека"), tool_name=self.name)
        if not page.click_text(["Добавить в плейлист", "Add to playlist", "Añadir a la playlist", "Añadir a playlist",
                                "Añadir a una playlist"], scope='[data-testid="context-menu"]'):
            page.press_escape()
            return ToolResult.failure(tr("В меню нет пункта «Добавить в плейлист»"), tool_name=self.name)
        time.sleep(0.8)
        # the playlist list is a second [role=menu] next to the track menu, with a search field
        if not self._pick_playlist(page, playlist):
            names = [n.split("\n")[0] for n in page.texts(PLAYLIST_MENU + ' [role="menuitem"]')]
            names = [n for n in names if n.lower() not in NEVER_CLICK and n not in MENU_ITEMS]
            page.press_escape()
            page.press_escape()
            return ToolResult.failure(tr("Плейлист «{0}» не найден. Есть: {1}", playlist, ', '.join(names[:20])),
                                      tool_name=self.name)
        return ToolResult.success(data={"added_to": playlist, "song": query or tr("текущая")}, tool_name=self.name)


LIKE_ITEMS = ["Добавить в плейлист «Любимые треки»", "Добавить в любимые треки", "Save to your Liked Songs",
              "Add to Liked Songs", "Guardar en tus Canciones que te gustan", "Añadir a Canciones que te gustan"]
PLAYLIST_MENU = '[role="menu"]'
PLAYLIST_SEARCH = 'input[placeholder="Поиск плейлиста"], input[placeholder="Find a playlist"], '\
                  'input[placeholder="Buscar una playlist"]'
#: Menu items that must never be hit while looking for a playlist by name.
NEVER_CLICK = ("создать плейлист", "create playlist", "поиск плейлиста", "find a playlist", "crear playlist",
               "buscar una playlist")
MENU_ITEMS = {"Добавить в плейлист", "Добавить в плейлист «Любимые треки»", "Добавить в очередь", "К радио по треку",
              "К исполнителю", "К альбому", "Посмотреть сведения", "Поделиться",
              "Открыть в приложении для компьютера"}


def _pick_playlist_on(page: Any, playlist: str) -> bool:
    for partial in (False, True):  # exact name first: «Рэп» must not hit «Дота рэп»
        if page.click_text([playlist], scope=PLAYLIST_MENU, partial=partial, exclude=NEVER_CLICK + tuple(
                m.lower() for m in MENU_ITEMS)):
            return True
    return False


def raise_error(text: str) -> None:
    from assistant.tools.cdp import CDPError

    raise CDPError(text)


def register_media_tools(registry: Any, session: Any = None) -> None:
    registry.register(MediaControlTool())
    registry.register(SpotifyTool())
