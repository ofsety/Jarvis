"""Audio management: recording, playback, and interruption.

NOTE on segfaults: ``PyAudio``/PortAudio is a native (C) library. On some
Windows machines ``p.open(input=True)`` segfaults the whole process (bad
driver / exclusive-mode device / Git-Bash + MINGW quirk) and no Python
try/except can catch it. GUI recording therefore runs in a CHILD PROCESS
(see ``record_isolated``): if PortAudio dies, only the child dies and the
GUI shows an error instead of closing.
"""
from __future__ import annotations

import logging
import math
import multiprocessing as _mp
import struct
import threading
from array import array
from enum import Enum
from typing import Any

from assistant.i18n import tr
from assistant.voice.config import AudioConfig

logger = logging.getLogger(__name__)


def _record_child(pipe, config_dict: dict, duration: float | None, stop=None) -> None:  # type: ignore[no-untyped-def]
    """Target of the isolated recording process. Sends bytes back via pipe."""
    try:
        import pyaudio

        cfg = AudioConfig(**config_dict)
        p = pyaudio.PyAudio()
        try:
            kwargs: dict = {
                "format": pyaudio.paInt16,
                "channels": cfg.channels,
                "rate": cfg.sample_rate,
                "input": True,
                "frames_per_buffer": cfg.chunk_size,
            }
            if cfg.input_device is not None:
                if isinstance(cfg.input_device, int):
                    kwargs["input_device_index"] = cfg.input_device
                else:
                    needle = str(cfg.input_device).strip().lower()
                    for index in range(p.get_device_count()):
                        info = p.get_device_info_by_index(index)
                        if info.get("maxInputChannels", 0) <= 0:
                            continue
                        if needle in str(info.get("name", "")).lower():
                            kwargs["input_device_index"] = index
                            break
            stream = p.open(**kwargs)
            chunks: list[bytes] = []
            max_frames = None
            if duration:
                max_frames = int(duration * cfg.sample_rate / cfg.chunk_size)
            frames = 0
            while True:
                if max_frames is not None and frames >= max_frames:
                    break
                if stop is not None and stop.is_set():
                    break
                try:
                    data = stream.read(cfg.chunk_size, exception_on_overflow=False)
                except OSError:
                    break
                chunks.append(data)
                frames += 1
            try:
                stream.stop_stream()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
            pipe.send_bytes(b"".join(chunks))
        finally:
            try:
                p.terminate()
            except Exception:
                pass
    except BaseException as exc:  # noqa: BLE001 - must report back, not crash silently
        try:
            pipe.send(f"CHILD-ERROR: {type(exc).__name__}: {exc}")
        except Exception:
            pass
    finally:
        try:
            pipe.close()
        except Exception:
            pass


def _devices_child(pipe) -> None:  # type: ignore[no-untyped-def]
    """List input devices in a child process (PyAudio may segfault)."""
    try:
        import pyaudio

        p = pyaudio.PyAudio()
        try:
            default_name = ""
            try:
                default_name = str(p.get_default_input_device_info().get("name", ""))
            except Exception:
                default_name = ""
            devices: list[dict] = []
            for index in range(p.get_device_count()):
                info = p.get_device_info_by_index(index)
                if info.get("maxInputChannels", 0) <= 0:
                    continue
                devices.append({
                    "index": index,
                    "name": str(info.get("name", "")),
                    "channels": info.get("maxInputChannels", 0),
                    "is_default": str(info.get("name", "")) == default_name,
                })
            pipe.send({"devices": devices, "error": ""})
        finally:
            try:
                p.terminate()
            except Exception:
                pass
    except BaseException as exc:  # noqa: BLE001
        try:
            pipe.send({"devices": [], "error": f"{type(exc).__name__}: {exc}"})
        except Exception:
            pass
    finally:
        try:
            pipe.close()
        except Exception:
            pass


def list_input_devices_isolated(timeout: float = 10.0) -> tuple[list[dict], str]:
    """Enumerate microphones in a child process.

    Returns ``(devices, error)``. A PortAudio segfault kills only the child;
    the parent gets an error string instead of dying.
    """
    try:
        parent, child = _mp.Pipe(duplex=False)
    except Exception as exc:
        return [], f"pipe: {exc}"
    proc = _mp.Process(target=_devices_child, args=(child,), daemon=True)
    try:
        proc.start()
    except Exception as exc:
        return [], f"devices process: {exc}"
    try:
        child.close()
    except Exception:
        pass
    try:
        if not parent.poll(timeout):
            try:
                proc.terminate()
            except Exception:
                pass
            proc.join(3.0)
            return [], tr("список микрофонов не отвечает {0}с (драйвер?)", f'{timeout:.0f}')
        payload = parent.recv()
    except EOFError:
        code = proc.exitcode
        proc.join(3.0)
        if code is not None and code < 0:
            return [], (tr("опрос микрофонов упал: процесс убит сигналом {0} (Segfault в драйвере "
                           "PortAudio/WASAPI)",
                           -code))
        return [], tr("опрос микрофонов упал (код {0})", code)
    except Exception as exc:
        return [], f"devices pipe: {exc}"
    finally:
        try:
            proc.join(3.0)
        except Exception:
            pass
        try:
            parent.close()
        except Exception:
            pass
    if isinstance(payload, dict):
        return list(payload.get("devices", [])), str(payload.get("error", ""))
    return [], tr("devices pipe: неожиданный ответ")


def new_stop_event():  # type: ignore[no-untyped-def]
    """Cross-process event: set it to end a :func:`record_isolated` early
    (push-to-talk release)."""
    return _mp.Event()


def record_isolated(config: AudioConfig | None = None,
                    duration: float | None = 12.0,
                    timeout: float | None = None,
                    stop_event=None) -> tuple[bytes, str]:  # type: ignore[no-untyped-def]
    """Record microphone audio in a child process.

    Returns ``(pcm_bytes, error)``. ``error`` is ``""`` on success. When the
    child segfaults / hangs / raises, the parent survives and gets a text
    reason instead of dying with the child. ``duration`` is the maximum;
    setting ``stop_event`` (from :func:`new_stop_event`) ends it sooner.
    """
    cfg = config or AudioConfig()
    limit = (duration or 12.0) + 8.0
    if timeout is not None:
        limit = timeout
    try:
        parent, child = _mp.Pipe(duplex=False)
    except Exception as exc:
        return b"", f"pipe: {exc}"
    proc = _mp.Process(
        target=_record_child,
        args=(child, {
            "sample_rate": cfg.sample_rate, "channels": cfg.channels,
            "chunk_size": cfg.chunk_size, "format_bits": cfg.format_bits,
            "input_device": cfg.input_device, "output_device": cfg.output_device,
        }, duration, stop_event),
        daemon=True,
    )
    try:
        proc.start()
    except Exception as exc:
        return b"", f"record process: {exc}"
    try:
        child.close()
    except Exception:
        pass
    try:
        if not parent.poll(limit):
            try:
                proc.terminate()
            except Exception:
                pass
            proc.join(3.0)
            if proc.is_alive():
                try:
                    proc.kill()
                except Exception:
                    pass
            return b"", tr("микрофон не отвечает {0}с (драйвер/эксклюзивный режим?)", f'{limit:.0f}')
        payload = parent.recv()
    except EOFError:
        code = proc.exitcode
        proc.join(3.0)
        if code is not None and code < 0:
            return b"", (tr("запись упала: процесс убит сигналом {0} (Segfault в драйвере "
                            "PortAudio/WASAPI)",
                            -code))
        if code:
            return b"", tr("запись упала: дочерний процесс вышел с кодом {0}", code)
        return b"", tr("запись упала без данных (драйвер микрофона?)")
    except Exception as exc:
        return b"", f"record pipe: {exc}"
    finally:
        try:
            proc.join(3.0)
        except Exception:
            pass
        try:
            parent.close()
        except Exception:
            pass
    if isinstance(payload, str):
        return b"", payload
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload), ""
    return b"", tr("record pipe: неожиданный ответ {0}", type(payload).__name__)



class AudioState(Enum):
    """State of audio processing."""
    IDLE = "idle"
    RECORDING = "recording"
    PLAYING = "playing"
    PAUSED = "paused"
    STOPPED = "stopped"


class AudioManager:
    """Manages audio recording and playback."""

    def __init__(self, config: AudioConfig | None = None) -> None:
        self._config = config or AudioConfig()
        self._state = AudioState.IDLE
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._audio_buffer: list[bytes] = []
        self._lock = threading.Lock()

    @property
    def state(self) -> AudioState:
        return self._state

    @property
    def is_recording(self) -> bool:
        return self._state == AudioState.RECORDING

    @property
    def is_playing(self) -> bool:
        return self._state == AudioState.PLAYING

    @property
    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def stop(self) -> None:
        """Stop current operation."""
        self._stop_event.set()
        self._state = AudioState.STOPPED

    def pause(self) -> None:
        """Pause current operation."""
        self._pause_event.set()
        self._state = AudioState.PAUSED

    def resume(self) -> None:
        """Resume paused operation."""
        self._pause_event.clear()
        if self._state == AudioState.PAUSED:
            self._state = AudioState.IDLE

    def _resolve_input_device(self, p) -> int | None:
        """Resolve ``AudioConfig.input_device`` to a PyAudio device index.

        The field was declared but never handed to PyAudio, so a machine whose
        default input is silent (a muted laptop mic array, for example) could
        not be rescued by pointing at another device.

        Returns the index to use, or None to keep the system default.
        """
        device = self._config.input_device
        if device is None:
            return None

        if isinstance(device, int):
            return device

        needle = str(device).strip().lower()
        for index in range(p.get_device_count()):
            info = p.get_device_info_by_index(index)
            if info.get("maxInputChannels", 0) <= 0:
                continue
            if needle in str(info.get("name", "")).lower():
                return index
        logger.warning("Input device %r not found, using the system default", device)
        return None

    def list_input_devices(self) -> list[dict[str, Any]]:
        """Enumerate devices that can capture audio."""
        try:
            import pyaudio
        except ImportError:
            return []

        devices: list[dict[str, Any]] = []
        p = pyaudio.PyAudio()
        try:
            default_name = ""
            try:
                default_name = str(p.get_default_input_device_info().get("name", ""))
            except Exception:
                default_name = ""
            for index in range(p.get_device_count()):
                info = p.get_device_info_by_index(index)
                if info.get("maxInputChannels", 0) <= 0:
                    continue
                devices.append({
                    "index": index,
                    "name": str(info.get("name", "")),
                    "channels": info.get("maxInputChannels", 0),
                    "is_default": str(info.get("name", "")) == default_name,
                })
        finally:
            p.terminate()
        return devices

    def measure_level(self, duration: float = 2.0) -> dict[str, Any]:
        """Record briefly and report the captured level.

        Used to tell "the microphone is muted" apart from "the room is quiet",
        which otherwise look identical: an empty transcript either way.
        """
        data = self.record(duration=duration)
        peak = rms = 0
        width = self._config.format_bits // 8
        # A cut-off last sample would not fit the array: drop it.
        samples = array("i" if width == 4 else "h", data[:len(data) - len(data) % width])
        if samples:
            peak = max(max(samples), -min(samples))
            rms = int(math.sqrt(sum(s * s for s in samples) / len(samples)))
        return {
            "bytes": len(data),
            "peak": peak,
            "rms": rms,
            # Speech sits far above this; a muted or disconnected input stays
            # in the low tens.
            "silent": peak < 100,
        }

    def record(self, duration: float | None = None) -> bytes:
        """Record audio from microphone.

        NOTE: ``stop()`` sets ``RECORDING`` state, so a previous STOP press
        must not poison the next recording: reset state and flags first.
        """
        self._stop_event.clear()
        self._pause_event.clear()
        self._audio_buffer = []
        self._state = AudioState.IDLE
        self._state = AudioState.RECORDING
        self._audio_buffer = []

        try:
            import pyaudio
        except ImportError:
            logger.warning("PyAudio not installed, returning empty audio")
            self._state = AudioState.IDLE
            return b""

        try:
            p = pyaudio.PyAudio()
            kwargs: dict[str, Any] = {
                "format": pyaudio.paInt16,
                "channels": self._config.channels,
                "rate": self._config.sample_rate,
                "input": True,
                "frames_per_buffer": self._config.chunk_size,
            }
            device = self._resolve_input_device(p)
            if device is not None:
                kwargs["input_device_index"] = device
            stream = p.open(**kwargs)

            max_frames = None
            if duration:
                max_frames = int(duration * self._config.sample_rate / self._config.chunk_size)

            frames_recorded = 0
            while not self._stop_event.is_set():
                if max_frames and frames_recorded >= max_frames:
                    break
                try:
                    data = stream.read(self._config.chunk_size, exception_on_overflow=False)
                    self._audio_buffer.append(data)
                    frames_recorded += 1
                except OSError as exc:
                    logger.warning("Audio read error: %s", exc)
                    break

            stream.stop_stream()
            stream.close()
            p.terminate()
        except Exception as exc:
            logger.error("Recording error: %s", exc)

        self._state = AudioState.IDLE
        return b"".join(self._audio_buffer)

    def record_until_silence(
        self,
        timeout: float = 30.0,
        silence_threshold: float = 0.8,
        energy_threshold: int | None = None,
        min_duration: float = 0.3,
    ) -> bytes:
        """Record from microphone until a pause of silence is detected.

        Recording starts immediately and finishes when no speech energy has
        been detected for ``silence_threshold`` seconds, or when ``timeout``
        seconds elapse, whichever comes first.

        Args:
            timeout: Hard limit on total recording duration in seconds
            silence_threshold: Silence duration that ends the recording
            energy_threshold: Minimum energy to consider as speech. When None,
                a dynamic threshold derived from the noise floor is used.
            min_duration: Minimum recording duration, so a very short utterance
                is not cut off before the user starts speaking

        Returns:
            Raw PCM audio bytes (16-bit mono at the configured sample rate).
            Empty bytes if PyAudio is unavailable or nothing was recorded.
        """
        try:
            import pyaudio
        except ImportError:
            logger.warning("PyAudio not installed, returning empty audio")
            return b""

        self._stop_event.clear()
        self._pause_event.clear()
        self._state = AudioState.RECORDING
        self._audio_buffer = []

        frames_per_silence = int(silence_threshold * self._config.sample_rate / self._config.chunk_size)
        max_frames = int(timeout * self._config.sample_rate / self._config.chunk_size)
        min_frames = int(min_duration * self._config.sample_rate / self._config.chunk_size)

        # Adaptive threshold: starts permissive and tightens once speech is
        # detected, so quiet microphones still trigger detection.
        threshold = energy_threshold if energy_threshold is not None else 800
        dynamic = energy_threshold is None
        speech_seen = False
        noise_floor = 0
        silent_frames = 0
        frames_recorded = 0

        try:
            p = pyaudio.PyAudio()
            kwargs: dict[str, Any] = {
                "format": pyaudio.paInt16,
                "channels": self._config.channels,
                "rate": self._config.sample_rate,
                "input": True,
                "frames_per_buffer": self._config.chunk_size,
            }
            device = self._resolve_input_device(p)
            if device is not None:
                kwargs["input_device_index"] = device
            stream = p.open(**kwargs)

            while not self._stop_event.is_set():
                if frames_recorded >= max_frames:
                    break

                try:
                    data = stream.read(self._config.chunk_size, exception_on_overflow=False)
                except OSError as exc:
                    logger.warning("Audio read error: %s", exc)
                    break

                self._audio_buffer.append(data)
                frames_recorded += 1

                energy = self._calculate_energy(data)

                if dynamic:
                    if energy > threshold:
                        speech_seen = True
                        # Track the loudest sustained level as the speech floor
                        noise_floor = max(noise_floor, energy)
                        threshold = max(energy_threshold or 800, int(noise_floor * 0.35))
                    elif not speech_seen and frames_recorded < min_frames:
                        # Estimate ambient noise before the user speaks
                        noise_floor = (noise_floor * 0.9) + (energy * 0.1)
                        threshold = max(300, int(noise_floor * 2.5) + 300)

                if energy > threshold:
                    speech_seen = True
                    silent_frames = 0
                else:
                    silent_frames += 1

                if speech_seen and silent_frames >= frames_per_silence:
                    break

            stream.stop_stream()
            stream.close()
            p.terminate()
        except Exception as exc:
            logger.error("Record-until-silence error: %s", exc)

        self._state = AudioState.IDLE
        return b"".join(self._audio_buffer)

    def play(self, audio_data: bytes, blocking: bool = True) -> None:
        """Play audio data."""
        if not audio_data:
            return

        self._state = AudioState.PLAYING
        self._stop_event.clear()

        try:
            import pyaudio
        except ImportError:
            logger.warning("PyAudio not installed, cannot play audio")
            self._state = AudioState.IDLE
            return

        try:
            p = pyaudio.PyAudio()
            stream = p.open(
                format=p.get_format_from_width(self._config.format_bits // 8),
                channels=self._config.channels,
                rate=self._config.sample_rate,
                output=True,
            )

            chunk_size = self._config.chunk_size
            offset = 0

            while offset < len(audio_data) and not self._stop_event.is_set():
                chunk = audio_data[offset:offset + chunk_size]
                stream.write(chunk)
                offset += chunk_size

            stream.stop_stream()
            stream.close()
            p.terminate()
        except Exception as exc:
            logger.error("Playback error: %s", exc)

        self._state = AudioState.IDLE

    @staticmethod
    def _calculate_energy(audio_data: bytes) -> int:
        """Calculate audio energy level."""
        count = len(audio_data) // 2
        if count == 0:
            return 0
        shorts = struct.unpack(f"{count}h", audio_data[:count * 2])
        return sum(abs(s) for s in shorts) // count

    def __repr__(self) -> str:
        return f"<AudioManager state={self._state.value}>"