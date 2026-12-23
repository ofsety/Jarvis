"""Local network helpers for the phone tools (LocalSend, Sweech).

Only private home-type networks are looked at (RFC 1918), only outgoing
connections are made (nothing listens, so Windows Firewall has nothing to
ask), and only when the user asked for the phone.
"""
from __future__ import annotations

import ipaddress
import json
import socket
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, TypeVar

from assistant.i18n import tr

T = TypeVar("T")
_PRIVATE = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
#: A bigger network is not a home one: do not scan it.
MAX_HOSTS = 1022


def is_private(host: str) -> bool:
    """A literal address of a private network (never a name: it could point anywhere)."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in net for net in _PRIVATE)


def own_networks() -> list[tuple[str, ipaddress.IPv4Network]]:
    """``(this computer's address, network)`` of every private network that is up."""
    import psutil

    stats = psutil.net_if_stats()
    out = []
    for name, addresses in psutil.net_if_addrs().items():
        if not getattr(stats.get(name), "isup", False):
            continue
        for addr in addresses:
            if addr.family == socket.AF_INET and addr.netmask and is_private(addr.address):
                net = ipaddress.ip_network(f"{addr.address}/{addr.netmask}", strict=False)
                if net.num_addresses - 2 <= MAX_HOSTS:
                    out.append((addr.address, net))
    return out


def port_open(host: str, port: int, timeout: float = 0.8) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def scan(port: int, probe: Callable[[str], T | None], *, networks: Any = None) -> list[T]:
    """Ask every neighbour with an open ``port``; ``probe`` returns what it is or None."""
    networks = own_networks() if networks is None else networks
    own = {ip for ip, _net in networks}
    hosts = list(dict.fromkeys(str(h) for _ip, net in networks for h in net.hosts() if str(h) not in own))
    if not hosts:
        return []

    def look(host: str) -> T | None:
        try:
            return probe(host) if port_open(host, port) else None
        except Exception:  # a neighbour that speaks something else
            return None

    with ThreadPoolExecutor(min(128, len(hosts)), thread_name_prefix="lan") as pool:
        return [found for found in pool.map(look, hosts) if found is not None]


class DeviceBook:
    """Devices seen before: ``~/.config/jarvis/devices.json`` (names and addresses, no secrets)."""

    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            from assistant.config.providers import user_config_path

            path = user_config_path().with_name("devices.json")
        self.path = path

    def load(self, kind: str) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [d for d in data.get(kind, []) if isinstance(d, dict)]
        except (OSError, ValueError, AttributeError):
            return []

    def save(self, kind: str, devices: list[dict[str, Any]]) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data[kind] = devices
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def local_files(raw: Any) -> tuple[list[Path], str]:
    """Existing files from a tool argument, or an explanation of what is wrong."""
    import os

    items = [raw] if isinstance(raw, str) else list(raw or [])
    files: list[Path] = []
    for item in items:
        path = Path(os.path.expandvars(os.path.expanduser(str(item))))
        if path.is_dir():
            return [], tr("{0} — папка; укажи файлы (или сначала упакуй её в архив)", path)
        if not path.is_file():
            return [], tr("Файл не найден: {0}", path)
        files.append(path)
    return files, ""


def human_size(size: float) -> str:
    for unit in (tr("Б"), tr("КБ"), tr("МБ")):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return tr("{0} ГБ", f'{size:.1f}')
