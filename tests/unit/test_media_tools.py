"""Media keys, volume and the Spotify web player (with a fake page)."""

from __future__ import annotations

from assistant.tools import media
from assistant.tools.media import MediaControlTool, SpotifyTool


class Volume:
    def __init__(self) -> None:
        self.level, self.muted = 40, False

    def get(self):
        return self.level, self.muted

    def set(self, p):
        self.level = max(0, min(100, p))

    def mute(self, on):
        self.muted = on


def test_media_keys_and_volume() -> None:
    pressed, vol = [], Volume()
    tool = MediaControlTool(volume=vol, press=pressed.append)
    assert tool.execute(action="play_pause").is_success and pressed == [0xB3]
    tool.execute(action="next")
    assert pressed[-1] == 0xB0
    assert tool.execute(action="louder").data["volume"] == 50
    assert tool.execute(action="quieter", value=30).data["volume"] == 20
    assert tool.execute(action="volume", value=150).data["volume"] == 100
    assert tool.execute(action="mute").data["muted"] is True


class FakePage:
    def __init__(self, logged_in=True, row=True) -> None:
        self.logged_in, self.row = logged_in, row
        self.log: list = []

    def wait_value(self, js, ready, timeout=15):
        if js == media._JS_STATE:
            return {"logged_in": self.logged_in, "login_button": not self.logged_in}
        if js == media._JS_FIRST_ROW:
            return {"title": "Bohemian Rhapsody", "artists": ["Queen"], "href": "/track/x"} if self.row else None
        return None

    def evaluate(self, js):
        return {"now": ["Bohemian Rhapsody", "Queen"], "playing": True}

    def navigate(self, url):
        self.log.append(("nav", url))

    def show(self):
        self.log.append(("show",))

    def dblclick(self, sel):
        self.log.append(("dblclick", sel))
        return True

    def context_menu(self, sel):
        self.log.append(("menu", sel))
        return True

    def click_text(self, texts, scope="body", partial=False, exclude=()):
        self.log.append(("click", texts[0]))
        assert "создать плейлист" in exclude or scope != media.PLAYLIST_MENU
        return texts[0] != "Нет такого"

    def insert_text(self, sel, text):
        self.log.append(("type", text))
        return True

    def texts(self, sel):
        return ["Вечер", "Спорт"]

    def press_escape(self):
        self.log.append(("esc",))


class Driver:
    def __init__(self, page) -> None:
        self._page = page

    def page(self, url, match):
        return self._page


def test_spotify_asks_to_log_in() -> None:
    page = FakePage(logged_in=False)
    res = SpotifyTool(Driver(page)).execute(action="play", query="queen")
    assert not res.is_success and "войти" in res.error and ("show",) in page.log


def test_spotify_search_and_play() -> None:
    page = FakePage()
    res = SpotifyTool(Driver(page)).execute(action="play", query="bohemian rhapsody")
    assert res.is_success and res.data["playing"] == "Bohemian Rhapsody" and res.data["artists"] == ["Queen"]
    assert ("nav", "https://open.spotify.com/search/bohemian%20rhapsody/tracks") in page.log
    assert ("dblclick", '[data-testid="tracklist-row"]') in page.log


def test_spotify_not_found() -> None:
    res = SpotifyTool(Driver(FakePage(row=False))).execute(action="play", query="xyzzy")
    assert not res.is_success and "не нашлось" in res.error


def test_spotify_add_current_to_playlist() -> None:
    page = FakePage()
    res = SpotifyTool(Driver(page)).execute(action="add_to_playlist", playlist="Вечер")
    assert res.is_success
    from assistant.tools.media import NOW_WIDGET

    assert ("menu", NOW_WIDGET) in page.log
    assert ("click", "Добавить в плейлист") in page.log and ("click", "Вечер") in page.log


def test_spotify_unknown_playlist_lists_existing() -> None:
    page = FakePage()
    res = SpotifyTool(Driver(page)).execute(action="add_to_playlist", playlist="Нет такого")
    assert not res.is_success and "Вечер" in res.error
    assert ("type", "Нет такого") in page.log  # the menu's search field was tried


def test_spotify_like_by_query() -> None:
    page = FakePage()
    assert SpotifyTool(Driver(page)).execute(action="like", query="queen").is_success
    assert ("click", "Добавить в плейлист «Любимые треки»") in page.log
