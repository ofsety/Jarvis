"""System Monitor: CPU, memory, disks, battery, network, GPU, top processes.

Read-only (SAFE). Uses psutil; the GPU is read from ``nvidia-smi`` when it
is installed (Quadro/GeForce), otherwise it is reported as unavailable.
"""
from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

from assistant.i18n import tr
from assistant.tools import _proc
from assistant.tools.base import Tool, ToolPermission, ToolResult

GB = 1024 ** 3


def _gb(value: float) -> float:
    return round(value / GB, 1)


def gpu_status(runner: Any = None) -> list[dict[str, Any]] | None:
    exe = _proc.find_program("nvidia-smi", (r"%ProgramFiles%\NVIDIA Corporation\NVSMI\nvidia-smi.exe",
                                            r"%SystemRoot%\System32\nvidia-smi.exe"))
    if not exe:
        return None
    res = (runner or _proc.run)(
        [exe, "--query-gpu=name,utilization.gpu,memory.used,memory.total,temperature.gpu",
         "--format=csv,noheader,nounits"], timeout=8)
    if not res.ok:
        return None
    gpus = []
    for line in res.stdout.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 5:
            continue

        def num(v: str) -> float | None:
            try:
                return float(v)
            except ValueError:
                return None
        gpus.append({"name": parts[0], "load_percent": num(parts[1]), "memory_used_mb": num(parts[2]),
                     "memory_total_mb": num(parts[3]), "temperature_c": num(parts[4])})
    return gpus


def top_processes(psutil: Any, sort: str = "cpu", limit: int = 8) -> list[dict[str, Any]]:
    procs = list(psutil.process_iter(["pid", "name", "memory_info"]))
    for p in procs:  # first call primes the per-process CPU counters
        try:
            p.cpu_percent(None)
        except Exception:
            pass
    time.sleep(0.4)
    ncpu = psutil.cpu_count() or 1
    rows = []
    for p in procs:
        try:
            cpu = p.cpu_percent(None) / ncpu
            mem = p.info["memory_info"].rss if p.info.get("memory_info") else 0
        except Exception:
            continue
        if p.info["pid"] == 0:
            continue
        rows.append({"pid": p.info["pid"], "name": p.info.get("name") or "?",
                     "cpu_percent": round(cpu, 1), "memory_mb": round(mem / 2 ** 20)})
    key = "memory_mb" if sort.startswith("mem") else "cpu_percent"
    rows.sort(key=lambda r: r[key], reverse=True)
    return rows[:limit]


def collect(psutil: Any, include: set[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "cpu" in include:
        freq = psutil.cpu_freq()
        out["cpu"] = {"percent": psutil.cpu_percent(interval=0.4), "cores": psutil.cpu_count(logical=False),
                      "threads": psutil.cpu_count(), "freq_mhz": round(freq.current) if freq else None}
    if "memory" in include:
        vm = psutil.virtual_memory()
        out["memory"] = {"used_gb": _gb(vm.used), "total_gb": _gb(vm.total), "percent": vm.percent,
                         "available_gb": _gb(vm.available)}
        try:  # needs Windows performance counters, which may be disabled
            out["memory"]["swap_percent"] = psutil.swap_memory().percent
        except Exception:
            pass
    if "disk" in include:
        disks = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts or not part.fstype:
                continue
            try:
                u = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            disks.append({"mount": part.mountpoint, "free_gb": _gb(u.free), "total_gb": _gb(u.total),
                          "percent": u.percent})
        out["disks"] = disks
    if "battery" in include:
        bat = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
        if bat is None:
            out["battery"] = None
        else:
            left = None
            if bat.secsleft not in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN) and bat.secsleft > 0:
                left = str(timedelta(seconds=int(bat.secsleft)))
            out["battery"] = {"percent": round(bat.percent), "plugged": bool(bat.power_plugged),
                              "time_left": left}
    if "network" in include:
        a = psutil.net_io_counters()
        time.sleep(0.5)
        b = psutil.net_io_counters()
        out["network"] = {"down_kbps": round((b.bytes_recv - a.bytes_recv) * 2 / 1024, 1),
                          "up_kbps": round((b.bytes_sent - a.bytes_sent) * 2 / 1024, 1),
                          "total_received_gb": _gb(b.bytes_recv), "total_sent_gb": _gb(b.bytes_sent)}
    if "uptime" in include:
        out["uptime"] = str(timedelta(seconds=int(time.time() - psutil.boot_time())))
    return out


class SystemStatusTool(Tool):
    name = "system_status"
    group = "monitor"
    description = ("Состояние компьютера: CPU, память, диски, батарея, сеть, GPU, аптайм; "
                   "processes=cpu|memory — самые нагружающие процессы.")
    permission = ToolPermission.SAFE
    timeout = 20.0
    parameters = {
        "type": "object",
        "properties": {
            "parts": {"type": "array", "items": {"type": "string", "enum": [
                "cpu", "memory", "disk", "battery", "network", "gpu", "uptime"]},
                "description": "Что показать (по умолчанию cpu, memory, disk, battery, gpu)"},
            "processes": {"type": "string", "enum": ["", "cpu", "memory"]},
        },
        "required": [],
    }

    def __init__(self, psutil_module: Any = None, gpu: Any = None) -> None:
        self._psutil = psutil_module
        self._gpu = gpu or gpu_status

    def execute(self, **kwargs: Any) -> ToolResult:
        ps = self._psutil
        if ps is None:
            try:
                import psutil as ps  # type: ignore
            except ImportError:
                return ToolResult.failure(tr("Нужен пакет psutil (pip install psutil)"), tool_name=self.name)
        parts = set(kwargs.get("parts") or ["cpu", "memory", "disk", "battery", "gpu"])
        data = collect(ps, parts)
        if "gpu" in parts:
            data["gpu"] = self._gpu() or tr("нет данных (nvidia-smi не найден)")
        sort = str(kwargs.get("processes") or "")
        if sort:
            data["top_processes"] = top_processes(ps, sort)
        return ToolResult.success(data=data, tool_name=self.name)


def register_monitor_tools(registry: Any, session: Any = None) -> None:
    registry.register(SystemStatusTool())
