"""WakeWordListener plumbing: thread-safe commands, no pipe deadlock, watchdog.

The child process is replaced by a thread that talks over a real
multiprocessing pipe, so the tests need no microphone.
"""

from __future__ import annotations

import threading
import time

from assistant.voice.wakeword import WakeConfig, WakeWordListener


class FakeProc:
    def __init__(self, target, conn) -> None:
        self.stop = threading.Event()
        self.thread = threading.Thread(target=target, args=(conn, self.stop), daemon=True)
        self.exitcode = None

    def start(self) -> None:
        self.thread.start()

    def is_alive(self) -> bool:
        return self.thread.is_alive()

    def terminate(self) -> None:
        self.stop.set()

    def join(self, timeout=None) -> None:
        self.thread.join(timeout)
        if not self.thread.is_alive():
            self.exitcode = 0


class FakeListener(WakeWordListener):
    def __init__(self, child, **kw) -> None:
        super().__init__(WakeConfig(), **kw)
        self.child = child
        self.spawned = 0

    @staticmethod
    def _release_child_end(child) -> None:
        pass  # the fake child is a thread of this process: it owns this end

    def _make_process(self, conn):
        self.spawned += 1
        return FakeProc(self.child, conn)


def chatty_child(received: list):
    """Sends a level event every 2 ms and records every command."""

    def run(conn, stop) -> None:
        conn.send(("ready", []))
        try:
            while not stop.is_set():
                while conn.poll():
                    cmd = conn.recv()
                    if cmd[0] == "quit":
                        return
                    received.append(cmd)
                conn.send(("level", 1))
                time.sleep(0.002)
        except (EOFError, OSError):
            pass
        finally:
            conn.close()

    return run


def wait_until(cond, timeout=5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def test_commands_from_many_threads_arrive_intact() -> None:
    received: list = []
    listener = FakeListener(chatty_child(received))
    listener.start()
    try:
        pcm = bytes(range(256)) * 400  # 100 KB, more than one pipe buffer

        def burst(n: int) -> None:
            for i in range(20):
                listener.play(n * 100 + i, pcm, 24000)
                listener.stop_play()

        threads = [threading.Thread(target=burst, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert wait_until(lambda: len(received) == 240)
        plays = [c for c in received if c[0] == "play"]
        assert len(plays) == 120 and all(c[3] == pcm for c in plays)
        assert sorted(c[1] for c in plays) == sorted(n * 100 + i for n in range(6) for i in range(20))
    finally:
        listener.stop()


def test_handler_sending_from_reader_does_not_deadlock() -> None:
    """The real hang: the reader answered events (stop_play) while a long
    answer was being written; both sides blocked and the mic froze."""
    received: list = []
    listener = FakeListener(chatty_child(received))
    levels = []

    def on_event(ev) -> None:
        if ev[0] == "level":
            levels.append(ev)
            listener.stop_play()  # what barge-in / wake does from the reader

    listener.on_event = on_event
    listener.start()
    try:
        pcm = b"\x01\x02" * 400_000  # ~17 s of 24 kHz audio, as one answer
        for i in range(5):
            listener.play(i, pcm, 24000)
        assert wait_until(lambda: sum(1 for c in received if c[0] == "play") == 5, 15.0)
        before = len(levels)
        assert wait_until(lambda: len(levels) > before + 20)  # events still flow
    finally:
        listener.stop()


def test_watchdog_restarts_a_hung_child() -> None:
    def hung_child(conn, stop) -> None:
        conn.send(("ready", []))
        stop.wait(10)  # stops reading and sending, like the frozen PyAudio loop
        conn.close()

    events: list = []
    listener = FakeListener(hung_child, on_event=events.append)
    listener.STALL_S = 0.4
    listener.MAX_RESTARTS = 2
    listener.start()
    try:
        assert wait_until(lambda: any(e[0] == "error" for e in events), 10.0)
        kinds = [e[0] for e in events]
        assert kinds.count("warning") == 2
        assert kinds.count("ready") == 3  # the first child and two replacements
        assert listener.spawned == 3
        assert wait_until(lambda: events[-1][0] == "stopped")
    finally:
        listener.stop()


def test_a_healthy_child_is_not_restarted() -> None:
    events: list = []
    listener = FakeListener(chatty_child([]), on_event=events.append)
    listener.STALL_S = 0.3
    listener.start()
    try:
        time.sleep(1.2)
        assert listener.spawned == 1
        assert not any(e[0] in ("warning", "error") for e in events)
    finally:
        listener.stop()


def test_stop_ends_threads_and_emits_stopped() -> None:
    events: list = []
    listener = FakeListener(chatty_child([]), on_event=events.append)
    listener.start()
    assert wait_until(lambda: any(e[0] == "ready" for e in events))
    listener.stop()
    assert wait_until(lambda: events[-1][0] == "stopped")
    assert not listener.running
    listener.stop_play()  # after stop: harmless


def test_a_child_that_never_gets_ready_is_restarted() -> None:
    def stuck_child(conn, stop) -> None:  # opening the stream hangs
        stop.wait(10)
        conn.close()

    events: list = []
    listener = FakeListener(stuck_child, on_event=events.append)
    listener.READY_S = 0.3
    listener.MAX_RESTARTS = 1
    listener.start()
    try:
        assert wait_until(lambda: any(e[0] == "error" for e in events), 10.0)
        assert listener.spawned == 2
    finally:
        listener.stop()
