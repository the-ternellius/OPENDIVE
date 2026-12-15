"""The VLA hand: a hot Dexter-1 session.

Opening a Dexter session costs a websocket handshake, a view negotiation, a warm-up frame and a server-side session
begin - hundreds of milliseconds to seconds. OPENDIVE opens it as soon as the user starts talking (or at launch) and
keeps it alive with keepalives, so the first pointer action of a task starts on the next frame. The live 30 fps
ScreenCaptureKit stream the session runs is also the source of the planner's screenshots: no extra capture cost.
"""

from __future__ import annotations

import io
import logging
import os
import shutil
import threading
from pathlib import Path

from dexter_client.session import KeyStatus, LiveBackend
from dexter_client.setup import LocalServer, ServerAddress
from vla_client.session import ENDED_PHASES, EndRule, Phase, PointerHow, Refused

from opendive.config import DEXTER_SERVER_SOURCE

log = logging.getLogger(__name__)

KEEPALIVE_S = 10.0
LOG_DIR = Path.home() / "Library" / "Logs" / "OPENDIVE"


class VlaUnavailable(RuntimeError):
    pass


class VlaHand:
    def __init__(self, url: str, key: str | None = None) -> None:
        self.url = url
        self.address = ServerAddress(url, key)
        self.backend = LiveBackend(self.address, KeyStatus(), takeover_s=1.0)
        self.session = None
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.keepalive_thread: threading.Thread | None = None
        self.last_error: str | None = None  # why the last session could not start (shown in the UI)

    # -- lifecycle

    def ensure_open(self) -> None:
        """Start a session in the background if none is live. Never blocks on the network."""
        with self.lock:
            if self.session is not None and self.session.state().phase not in ENDED_PHASES:
                return
            if self.session is not None:
                self._close_quietly(self.session)
            session = self.backend.new_session()
            try:
                session.open()
            except Exception as error:
                self.last_error = " ".join(str(error).split())[:200]
                raise
            self.last_error = None
            self.session = session
            self.closed.clear()
            if self.keepalive_thread is None or not self.keepalive_thread.is_alive():
                self.keepalive_thread = threading.Thread(target=self._keepalive, name="vla-keepalive", daemon=True)
                self.keepalive_thread.start()

    def _keepalive(self) -> None:
        while not self.closed.wait(KEEPALIVE_S):
            session = self.session
            if session is not None:
                try:
                    session.keepalive()
                except Exception:  # noqa: BLE001
                    log.debug("keepalive failed", exc_info=True)

    def phase(self) -> str:
        session = self.session
        if session is None:
            return f"failed: {self.last_error}" if self.last_error else "closed"
        state = session.state()
        return state.phase.value if state.detail is None else f"{state.phase.value}: {state.detail}"

    def ready(self) -> bool:
        session = self.session
        return session is not None and session.state().phase is Phase.READY

    def model_name(self) -> str | None:
        session = self.session
        return session.state().model if session is not None else None

    def wait_ready(self, timeout_s: float) -> bool:
        deadline = threading.Event()
        timer = threading.Timer(timeout_s, deadline.set)
        timer.start()
        try:
            while not deadline.is_set():
                session = self.session
                if session is None:
                    return False
                phase = session.state().phase
                if phase is Phase.READY:
                    return True
                if phase in ENDED_PHASES:
                    return False
                deadline.wait(0.02)
            return False
        finally:
            timer.cancel()

    def close(self) -> None:
        self.closed.set()
        with self.lock:
            session, self.session = self.session, None
        if session is not None:
            self._close_quietly(session)

    @staticmethod
    def _close_quietly(session) -> None:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            log.debug("closing the VLA session failed", exc_info=True)

    # -- actions

    def pointer(self, instruction: str, timeout_s: float, end: str, stopped: threading.Event) -> tuple[bool, str]:
        """Play one instruction. Returns (succeeded, how)."""
        self.ensure_open()
        if not self.wait_ready(min(30.0, timeout_s + 15.0)):
            raise VlaUnavailable(f"the Dexter-1 session is not ready ({self.phase()})")
        assert self.session is not None
        rule = EndRule.STATUS if end == "status" else EndRule.RELEASE
        try:
            result = self.session.play_pointer(instruction, None, timeout_s, stopped, rule)
        except Refused as error:
            raise VlaUnavailable(str(error)) from error
        ok = result.how in (PointerHow.RELEASED, PointerHow.COMPLETE)
        return ok, f"{result.how.value} after {result.seconds:g} s"

    def frame_jpeg(self, max_side: int = 1280, quality: int = 60) -> bytes | None:
        """The newest frame of the live stream, scaled for the planner."""
        session = self.session
        if session is None or session.state().phase in ENDED_PHASES:
            return None
        try:
            jpeg = session.frame(None)
        except Exception:  # noqa: BLE001
            return None
        from PIL import Image

        image = Image.open(io.BytesIO(jpeg)).convert("RGB")
        if max(image.size) <= max_side:
            return jpeg
        image.thumbnail((max_side, max_side))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=quality)
        return buffer.getvalue()


def local_server(port: int = 8765) -> LocalServer:
    """The Dexter-1 server on this Mac (MLX). First start downloads the server and the 0.8B weights."""
    uv = shutil.which("uv")
    if uv is None:
        raise VlaUnavailable("uv is needed to run the Dexter-1 server: https://docs.astral.sh/uv/")
    return LocalServer(server_command(uv, port), LOG_DIR, url=f"ws://127.0.0.1:{port}/ws")


def server_command(uv: str, port: int, fast: bool | None = None) -> list[str]:
    """The command that runs the Dexter-1 server on this Mac.

    By default it goes through dexter_fast.py (our load-time patch: the unchanged frame and text tokens are reused
    between steps, about 2x faster while the pointer moves over a still screen). OPENDIVE_DEXTER_FAST=0 runs the
    stock `dexter-server` command instead.
    """
    if fast is None:
        fast = os.environ.get("OPENDIVE_DEXTER_FAST", "1") != "0"
    launcher = [str(Path(__file__).with_name("dexter_fast.py"))] if fast else []
    program = ["python", *launcher] if fast else ["dexter-server"]
    return [uv, "tool", "run", "--python", "3.13", "--from", DEXTER_SERVER_SOURCE, *program,
            "serve", "--host", "127.0.0.1", "--port", str(port), "--device", "mlx"]  # fmt: skip
