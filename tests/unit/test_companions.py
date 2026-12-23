"""ShareX, PowerToys, LocalSend and Sweech tools (against local stand-ins)."""
from __future__ import annotations

import http.server
import json
import ssl
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

from assistant.tools import lan, localsend, sweech
from assistant.tools._proc import ProcResult
from assistant.tools.base import ToolPermission, ToolStatus
from assistant.tools.powertoys import EVENTS, PowerToysTool
from assistant.tools.selection import select_groups
from assistant.tools.sharex import ShareXTool, newest, screenshots_dir
from assistant.tools.system import DisplayTool


def serve(handler: type, context: ssl.SSLContext | None = None):
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.handle_error = lambda *_a: None  # dropped connections are part of the tests
    if context is not None:
        server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class Base(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args) -> None: ...

    def body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def reply(self, status: int, data=b"") -> None:
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


# --- LocalSend ---------------------------------------------------------------------

@pytest.fixture
def identity(tmp_path, monkeypatch):
    mine = localsend.Identity(tmp_path / "me.pem")
    monkeypatch.setattr(localsend, "IDENTITY", mine)
    return mine


@pytest.fixture
def phone(tmp_path, identity):
    """A phone that, like current LocalSend, insists on the caller's certificate."""
    cert, fingerprint = localsend.Identity(tmp_path / "phone.pem").get()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert)
    context.load_verify_locations(identity.get()[0])
    context.verify_mode = ssl.CERT_REQUIRED
    state = SimpleNamespace(received={}, offers=[], status=200, wait=0.0, accept=None, cancelled=[])

    class Phone(Base):
        def do_POST(self) -> None:
            url = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            what = url.path.rsplit("/", 1)[1]
            raw = self.body()
            if what == "register":
                self.reply(200, {"alias": "Pixel", "deviceModel": "Pixel 8", "deviceType": "mobile",
                                 "fingerprint": fingerprint})
            elif what == "prepare-upload":
                offer = json.loads(raw)
                state.offers.append((offer, query))
                time.sleep(state.wait)
                files = offer["files"]
                accepted = {i: f"token-{i}" for i in files if state.accept is None or files[i]["fileName"] in state.accept}
                self.reply(state.status, {"sessionId": "s1", "files": accepted} if state.status == 200 else b"")
            elif what == "upload":
                assert query["sessionId"] == "s1" and query["token"] == f"token-{query['fileId']}"
                state.received[query["fileId"]] = raw
                self.reply(200)
            elif what == "cancel":
                state.cancelled.append(query["sessionId"])
                self.reply(200)

    server = serve(Phone, context)
    state.port = server.server_port
    yield state
    server.shutdown()
    server.server_close()


def finder(tmp_path, state) -> localsend.Finder:
    return localsend.Finder(lan.DeviceBook(tmp_path / "devices.json"),
                            scan=lambda: [localsend.probe("127.0.0.1", state.port)], check=localsend.probe)


class TestLocalSend:
    def test_files_and_text_arrive(self, tmp_path, phone) -> None:
        photo = tmp_path / "фото.jpg"
        photo.write_bytes(b"x" * 700_000)
        tool = localsend.SendTool(finder(tmp_path, phone))
        result = tool.execute(device="телефон", files=[str(photo)], text="привет")
        assert result.is_success, result.error
        assert phone.received == {"f0": photo.read_bytes(), "text": "привет".encode()}
        assert result.data == {"device": "Pixel", "sent": 2, "not_accepted": 0}
        offer = phone.offers[0][0]
        assert offer["files"]["f0"]["fileType"] == "image/jpeg" and offer["files"]["text"]["preview"] == "привет"

    def test_message_delivered_with_the_question(self, tmp_path, phone) -> None:
        phone.status = 204
        assert localsend.SendTool(finder(tmp_path, phone)).execute(device="Pixel", text="ссылка").is_success

    @pytest.mark.parametrize("status,words", [(403, "отклонили"), (401, "PIN"), (409, "занято")])
    def test_refusals_are_explained(self, tmp_path, phone, status, words) -> None:
        phone.status = status
        result = localsend.SendTool(finder(tmp_path, phone)).execute(device="Pixel", text="x")
        assert not result.is_success and words in result.error

    def test_partly_accepted(self, tmp_path, phone) -> None:
        for name in ("a.txt", "b.txt"):
            (tmp_path / name).write_text(name)
        phone.accept = {"a.txt"}
        result = localsend.SendTool(finder(tmp_path, phone)).execute(
            device="Pixel", files=[str(tmp_path / "a.txt"), str(tmp_path / "b.txt")])
        assert result.data["sent"] == 1 and result.data["not_accepted"] == 1

    def test_stop_while_waiting_for_accept(self, tmp_path, phone) -> None:
        phone.wait = 5
        event = threading.Event()
        threading.Timer(0.4, event.set).start()
        start = time.monotonic()
        tool = localsend.SendTool(finder(tmp_path, phone))
        assert tool.execute_with_timeout(cancel_event=event, device="Pixel",
                                         text="x").status is ToolStatus.CANCELLED
        assert time.monotonic() - start < 1.5 and phone.received == {}

    def test_same_name_other_certificate_gets_nothing(self, tmp_path, phone) -> None:
        find = finder(tmp_path, phone)
        assert find.find()
        saved = find.book.load("localsend")
        find.book.save("localsend", [{**saved[0], "fingerprint": "0" * 64}])
        result = localsend.SendTool(find).execute(device="Pixel", text="секрет")
        assert "другой сертификат" in result.error and phone.offers == []

    def test_never_guesses_between_devices(self, tmp_path) -> None:
        two = [{"name": n, "model": "", "type": "mobile", "host": "192.168.0.9", "port": 1, "protocol": "http",
                "fingerprint": ""} for n in ("Pixel", "iPhone")]
        find = localsend.Finder(lan.DeviceBook(tmp_path / "d.json"), scan=lambda: [dict(d) for d in two],
                                check=lambda *_a: None)
        sent: list = []
        tool = localsend.SendTool(find, sender=lambda *a: sent.append(a))
        assert "несколько" in tool.execute(device="телефон", text="x").error and sent == []
        assert [d["name"] for d in localsend.pick(two, "айфон")] == ["Pixel", "iPhone"]
        assert [d["name"] for d in localsend.pick(two, "iphone")] == ["iPhone"]

    def test_asks_first_and_shows_what_and_where(self, tmp_path) -> None:
        file = tmp_path / "договор.pdf"
        file.write_bytes(b"1" * 2048)
        tool = localsend.SendTool(localsend.Finder(lan.DeviceBook(tmp_path / "d.json"), scan=list))
        args = {"device": "Pixel", "files": [str(file)]}
        assert tool.permission_for(args) is ToolPermission.HIGH
        assert "Pixel" in tool.risk_note(args) and "договор.pdf (2 КБ)" in tool.risk_note(args)
        assert "Никого не видно" in tool.execute(**args).error
        assert "не найден" in tool.execute(device="Pixel", files=[str(tmp_path / "нет.txt")]).error

    def test_identity_is_kept(self, tmp_path) -> None:
        first = localsend.Identity(tmp_path / "id.pem").get()[1]
        assert localsend.Identity(tmp_path / "id.pem").get()[1] == first and len(first) == 64


class TestLan:
    def test_only_home_addresses(self) -> None:
        assert lan.is_private("192.168.0.65") and lan.is_private("10.1.2.3")
        assert not any(map(lan.is_private, ("8.8.8.8", "26.1.2.3", "example.com", "127.0.0.1", "", "::1")))

    def test_scan_skips_this_computer_and_survives_errors(self, monkeypatch) -> None:
        import ipaddress

        monkeypatch.setattr(lan, "port_open", lambda *_a: True)

        def probe(host):
            if host.endswith(".3"):
                raise ValueError
            return host

        nets = [("192.168.5.1", ipaddress.ip_network("192.168.5.0/29"))]
        assert lan.scan(1, probe, networks=nets) == [f"192.168.5.{i}" for i in (2, 4, 5, 6)]


# --- Sweech ------------------------------------------------------------------------

@pytest.fixture
def android(tmp_path, monkeypatch):
    disk: dict[str, bytes | None] = {"/sd": None, "/sd/Download": None, "/sd/Download/фото 1.jpg": b"j" * 300_000}
    state = SimpleNamespace(disk=disk, clipboard="с телефона")

    class Phone(Base):
        def do_GET(self) -> None:
            path = unquote(self.path)
            if path == "/api/info":
                self.reply(200, {"brand": "Google", "model": "Pixel", "storagePaths": {
                    "internal": {"path": "/sd", "availableBytes": 2**30, "totalBytes": 2**31}, "externals": []},
                    "directories": {"downloads": {"exists": True, "path": "/sd/Download"}}})
            elif path == "/api/clipboard":
                self.reply(200, {"content": state.clipboard})
            elif path.startswith("/api/ls") and path[7:] in disk:
                here = path[7:]
                if disk[here] is not None:
                    self.reply(200, {"name": here.rsplit("/", 1)[1], "isDir": False, "size": len(disk[here])})
                    return
                self.reply(200, {"isDir": True, "content": [
                    {"name": p.rsplit("/", 1)[1], "isDir": v is None, "size": len(v or b"")}
                    for p, v in disk.items() if p.rsplit("/", 1)[0] == here]})
            elif path.startswith("/api/fs") and disk.get(path[7:]):
                self.reply(200, disk[path[7:]])
            else:
                self.reply(404)

        def do_POST(self) -> None:
            path, raw = unquote(self.path), self.body()
            if path.startswith("/api/fs"):
                disk[path[7:]] = raw
            elif path == "/api/clipboard":
                state.clipboard = json.loads(raw)["content"]
            elif path == "/api/fileops/mkdir":
                disk[json.loads(raw)["dir"]] = None
            self.reply(200)

    server = serve(Phone)
    url = f"http://127.0.0.1:{server.server_port}"
    state.tool = sweech.SweechTool(lan.DeviceBook(tmp_path / "devices.json"), finder=lambda: [url])
    monkeypatch.setattr(state.tool, "_login", lambda: ("", ""))
    yield state
    server.shutdown()
    server.server_close()


class TestSweech:
    def test_browse_and_take_a_file(self, tmp_path, android) -> None:
        listing = android.tool.execute(action="list", path="Download").data
        assert listing["items"] == [{"name": "фото 1.jpg", "size": "293 КБ"}]
        for expected in ("фото 1.jpg", "фото 1 (1).jpg"):  # nothing is overwritten
            result = android.tool.execute(action="get", path="Download/фото 1.jpg", folder=str(tmp_path))
            assert Path(result.data["saved"]).name == expected, result.error
        assert (tmp_path / "фото 1.jpg").read_bytes() == b"j" * 300_000 and not list(tmp_path.glob("*.part"))

    def test_put_asks_and_never_overwrites(self, tmp_path, android) -> None:
        file = tmp_path / "заметка.txt"
        file.write_text("привет", encoding="utf-8")
        args = {"action": "put", "file": str(file)}
        assert android.tool.permission_for(args) is ToolPermission.HIGH
        assert android.tool.execute(**args).data == {"saved_on_phone": "/sd/Download/заметка.txt"}
        assert android.disk["/sd/Download/заметка.txt"] == "привет".encode()
        assert "уже есть" in android.tool.execute(**args).error

    def test_clipboard_and_info(self, android) -> None:
        assert android.tool.execute(action="clipboard_get").data == {"clipboard": "с телефона"}
        assert android.tool.execute(action="clipboard_set", text="на телефон").is_success
        assert android.clipboard == "на телефон"
        assert android.tool.execute(action="info").data["phone"] == "Google Pixel"

    def test_addresses_outside_home_are_refused(self) -> None:
        assert sweech.check_url("192.168.0.65") == "http://192.168.0.65:4444"
        for bad in ("http://example.com:4444", "http://8.8.8.8", "file:///c:/x", "http://localhost:4444"):
            with pytest.raises(sweech.SweechError):
                sweech.check_url(bad)

    @pytest.mark.parametrize("name,safe", [("../../evil.exe", "evil.exe"), ("a\\..\\b.txt", "b.txt"),
                                           ("con.txt", "_con.txt"), ("a:b?.txt", "a_b_.txt"), ("..", "_file")])
    def test_names_from_the_phone(self, name, safe) -> None:
        assert sweech.safe_name(name) == safe

    def test_no_phone(self, tmp_path) -> None:
        tool = sweech.SweechTool(lan.DeviceBook(tmp_path / "d.json"), finder=list)
        assert "Sweech" in tool.execute(action="info").error


# --- ShareX ------------------------------------------------------------------------

class TestShareX:
    def tool(self, tmp_path, writes: str = ""):
        calls: list[list[str]] = []

        def spawn(argv, cwd=None):
            calls.append(argv)
            if writes:
                (tmp_path / "2026-12").mkdir(exist_ok=True)
                (tmp_path / "2026-12" / writes).write_bytes(b"png")
            return 1

        return ShareXTool(spawner=spawn, folder=tmp_path, exe=r"C:\ShareX\ShareX.exe"), calls

    def test_capture_returns_the_new_file(self, tmp_path) -> None:
        tool, calls = self.tool(tmp_path, "shot.png")
        result = tool.execute(action="screen")
        assert result.data["file"].endswith("shot.png")
        assert calls == [[r"C:\ShareX\ShareX.exe", "-silent", "-ActiveMonitor"]]
        assert tool.execute(action="latest").data["file"].endswith("shot.png")

    def test_old_file_is_not_taken_for_a_new_one(self, tmp_path, monkeypatch) -> None:
        import os

        from assistant.tools import sharex

        old = tmp_path / "old.png"
        old.write_bytes(b"1")
        os.utime(old, (1, 1))
        monkeypatch.setitem(sharex.ACTIONS, "region", ("RectangleRegion", 0.6))
        tool, _calls = self.tool(tmp_path)
        assert "не выделил" in tool.execute(action="region").error
        assert newest(tmp_path) == old

    def test_upload_asks_and_pin_uses_the_last_capture(self, tmp_path) -> None:
        shot = tmp_path / "a.png"
        shot.write_bytes(b"1")
        tool, calls = self.tool(tmp_path)
        assert tool.permission_for({"action": "upload"}) is ToolPermission.HIGH
        assert "a.png" in tool.risk_note({"action": "upload"}) and "интернет" in tool.risk_note({"action": "upload"})
        assert tool.permission_for({"action": "region"}) is ToolPermission.LOW
        assert tool.execute(action="pin").is_success and calls[-1][-2:] == ["-PinToScreen", str(shot)]

    def test_custom_folder(self, tmp_path) -> None:
        assert screenshots_dir(tmp_path) == tmp_path / "Screenshots"
        (tmp_path / "ApplicationConfig.json").write_text(json.dumps(
            {"UseCustomScreenshotsPath": True, "CustomScreenshotsPath": r"D:\shots"}), encoding="utf-8")
        assert screenshots_dir(tmp_path) == Path(r"D:\shots")


# --- PowerToys ---------------------------------------------------------------------

class TestPowerToys:
    def tool(self, tmp_path, *, output: str = "", heard: bool = True, makes=None):
        (tmp_path / "bin").mkdir(exist_ok=True)
        for name in ("AdvancedPaste", "ImageResizer", "FancyZones"):
            (tmp_path / "bin" / f"PowerToys.{name}.CLI.exe").touch()
        log = SimpleNamespace(events=[], runs=[])

        def run(argv, **kw):
            log.runs.append((argv, kw))
            if makes:
                makes(argv)
            return ProcResult(0, output, "")

        awake = tmp_path / "awake.json"
        awake.write_text(json.dumps({"properties": {"mode": 0, "keepDisplayOn": False, "intervalHours": 0,
                                                    "intervalMinutes": 1, "other": 5}, "name": "Awake"}))
        return PowerToysTool(folder=tmp_path, runner=run, signaller=lambda e: log.events.append(e) or heard,
                             running=lambda: True, spawner=lambda *a, **k: 1, awake=awake), log, awake

    def test_events(self, tmp_path) -> None:
        tool, log, _awake = self.tool(tmp_path)
        assert tool.execute(action="color_picker").is_success and log.events == [EVENTS["color_picker"][0]]
        off, _log, _awake = self.tool(tmp_path, heard=False)
        assert "выключен" in off.execute(action="ruler").error

    def test_keep_awake(self, tmp_path) -> None:
        tool, _log, awake = self.tool(tmp_path)
        tool.execute(action="keep_awake", minutes=90)
        props = json.loads(awake.read_text())["properties"]
        assert (props["mode"], props["intervalHours"], props["intervalMinutes"], props["other"]) == (2, 1, 30, 5)
        tool.execute(action="keep_awake")
        assert json.loads(awake.read_text())["properties"]["mode"] == 1
        tool.execute(action="awake_off")
        assert json.loads(awake.read_text())["properties"]["mode"] == 0

    def test_text_from_image(self, tmp_path) -> None:
        image = tmp_path / "a.png"
        image.touch()
        tool, log, _awake = self.tool(tmp_path, output='{"status":"success","output":"Привет"}')
        assert tool.execute(action="text_from_image", file=str(image)).data == {"text": "Привет"}
        assert log.runs[0][1]["stdin"] == ""  # an open stdin makes these programs wait

    def test_resize_makes_copies(self, tmp_path) -> None:
        image = tmp_path / "a.png"
        image.write_bytes(b"1")

        def make(argv):
            (Path(argv[argv.index("-d") + 1]) / f"{argv[argv.index('-n') + 1]}.png").write_bytes(b"2")

        tool, _log, _awake = self.tool(tmp_path, makes=make)
        files = [Path(tool.execute(action="resize_images", files=[str(image)], max_side=800).data["files"][0]).name
                 for _ in range(2)]
        assert files == ["a_800.png", "a_800 (1).png"] and image.read_bytes() == b"1"

    def test_not_installed(self, monkeypatch) -> None:
        from assistant.tools import powertoys

        monkeypatch.setattr(powertoys, "root", lambda: None)
        assert "не установлены" in PowerToysTool().execute(action="ruler").error


class TestDisplay:
    def test_brightness_and_theme(self) -> None:
        asked: list = []
        tool = DisplayTool(lambda v, c: asked.append((v, c)) or 40, lambda dark: asked.append(dark))
        assert tool.execute(change=-20).data == {"brightness": 40}
        assert tool.execute(theme="dark").data == {"theme": "dark"} and asked == [(None, -20), True]
        assert tool.execute().data == {"brightness": 40}


@pytest.mark.parametrize("text,group", [
    ("скинь этот файл на телефон", "phone"), ("забери фото с телефона", "phone"), ("сделай скриншот", "screen"),
    ("запиши экран", "screen"), ("не давай компьютеру засыпать два часа", "powertoys"), ("включи пипетку", "powertoys"),
    ("закрепи это окно поверх остальных", "powertoys"), ("сделай экран ярче, прибавь яркость", "system"),
    ("сделай экран потемнее", "system"), ("вытащи текст из картинки", "powertoys"),
    ("включи тёмную тему", "system"), ("уменьши эти картинки", "powertoys"), ("распознай текст с картинки", "powertoys"),
])
def test_groups_for_plain_requests(text, group) -> None:
    assert group in select_groups(text)


def test_all_registered() -> None:
    from assistant.app import register_tools
    from assistant.tools.registry import ToolRegistry

    reg = ToolRegistry()
    register_tools(reg, None)
    assert {"sharex", "powertoys", "localsend_send", "localsend_devices", "localsend_app", "sweech",
            "display_settings", "more_tools"} <= set(reg.list_names())
