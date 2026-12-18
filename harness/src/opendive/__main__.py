"""opendive CLI.

  opendive serve                 run the harness for the OPENDIVE app (ws://127.0.0.1:8777)
  opendive serve --demo          canned plan, no model, nothing touches the screen: try the UI
  opendive run "task"            run one task headless, events on stderr
  opendive run "task" --dry-run  plan only (nothing touches the screen): measures planner speed
  opendive dexter-server         start the Dexter-1 server on this Mac (MLX)
  opendive doctor                check permissions, planner credentials and the Dexter-1 server
  opendive game --seconds 30     the game hand (Open-P2P) plays the game you switch to within 3 s, then a report
  opendive game --bench 300      time the game hand's policy on a dummy frame (nothing is captured or pressed)
  opendive game-hand-server      run the game hand's policy process in the foreground (torch, in its own env)
  opendive game-hand-weights     convert (or --download) the Open-P2P checkpoint into ~/.opendive/models/open-p2p
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import statistics
import sys
from dataclasses import replace
from typing import Any

from opendive.config import ActionSpeed, ModelSpeed, Settings
from opendive.events import EventBus, console_printer
from opendive.hands import DEXTER_INSTALL_HINT, dexter_client_installed, make_hand


def build(settings: Settings, *, dry_run: bool = False, link_confirm=None):
    from opendive.agent import Agent
    from opendive.executor import Executor, UserMouse
    from opendive.planner import make_planner

    bus = EventBus()
    planner = make_planner(settings)
    if dry_run:
        desktop: Any = DryDesktop()
        hand = None
        user_mouse = None
    else:
        from opendive import desktop as real_desktop

        desktop = real_desktop
        hand = make_hand(settings.dexter_url, settings.dexter_key)
        user_mouse = UserMouse()
        user_mouse.start()

    async def ask_terminal(step_id: str, label: str, reason: str) -> bool:
        answer = await asyncio.to_thread(input, f"\nOPENDIVE wants to: {label}  ({reason}). Allow? [y/N] ")
        return answer.strip().lower() in ("y", "yes", "д", "да")

    async def approve_dry(step_id: str, label: str, reason: str) -> bool:
        print(f"  [would ask the user: {label} - {reason}]", file=sys.stderr)
        return True

    confirm = link_confirm or (approve_dry if dry_run else ask_terminal)
    executor = Executor(settings, desktop, hand, bus, lambda *a: confirm(*a), user_mouse)
    from opendive.watcher import ScreenWatcher

    watcher = ScreenWatcher(desktop)
    agent = Agent(settings, planner, executor, desktop, hand, bus, watcher=watcher)
    watcher.active = lambda: agent.busy() or bool(executor.drawings)
    watcher.start()
    return agent, bus


class DryDesktop:
    """Stands in for the Mac in --dry-run: a fixed, plausible screen; every action 'succeeds' instantly."""

    class App:
        name, pid, bundle_id = "Finder", 1, "com.apple.finder"

    def frontmost_app(self):
        return self.App()

    def snapshot(self, pid):
        return []

    def main_display_size(self):
        return 1512.0, 982.0

    def mouse_position(self):
        return 756.0, 491.0

    def window_title(self, pid):
        return "Desktop"

    def menu_titles(self, pid):
        return ["File", "Edit", "View", "Go", "Window", "Help"]

    def running_apps(self):
        return ["Finder", "Safari", "Mail", "Notes", "Calendar", "Messages"]

    def screenshot_jpeg(self, *a, **k):
        return None

    def find(self, target, role=None, elements=None):
        return None

    def __getattr__(self, name):
        def noop(*args, **kwargs):
            if name == "open_app":
                return self.App()
            return None

        return noop


class DryHand:
    def pointer(self, instruction, timeout_s, end, stop):
        return True, "simulated"


async def _run_task(settings: Settings, task: str, dry_run: bool, repeat: int) -> int:
    agent, bus = build(settings, dry_run=dry_run)
    if dry_run:
        agent.executor.hand = DryHand()
    bus.tap(console_printer)
    metrics: list[dict] = []
    bus.tap(lambda e: metrics.append(e) if e["type"] == "metrics" else None)
    await agent.prewarm()
    try:
        for _ in range(repeat):
            summary = await agent.run(task)
            print(f"\n=> {summary}", file=sys.stderr)
    finally:
        if agent.hand is not None and hasattr(agent.hand, "close"):
            agent.hand.close()
    if len(metrics) > 1:
        for key in ("ttft_ms", "first_action_ms", "total_ms"):
            values = [m[key] for m in metrics if m.get(key) is not None]
            if values:
                print(f"{key:>16}: median {statistics.median(values):.0f} ms  (n={len(values)})", file=sys.stderr)
    return 0


async def _serve(settings: Settings, local_dexter: bool, dry_run: bool = False) -> int:
    from opendive.server import LinkServer

    link_holder: dict[str, LinkServer] = {}

    async def confirm(*args):
        return await link_holder["link"].confirm(*args)

    agent, bus = build(settings, dry_run=dry_run, link_confirm=confirm)
    if dry_run:
        agent.executor.hand = DryHand()
        agent.hand = None
    link = LinkServer(settings, agent, bus, demo=settings.provider == "demo")
    agent.voice_answer = link.voice_answer
    link_holder["link"] = link
    if local_dexter and settings.dexter_url:
        asyncio.create_task(asyncio.to_thread(_start_local_dexter))
    # The app opens in Ask. Never warm a hosted prompt with the desktop at startup.
    try:
        await link.serve_forever()
    finally:
        if agent.hand is not None:
            agent.hand.close()
    return 0


def _start_local_dexter() -> None:
    from opendive.vla import local_server

    server = local_server()
    server.ensure_running(1800.0, lambda waited: logging.info("waiting for Dexter-1 server: %.0f s", waited))
    logging.info("Dexter-1 server is up")


def _port_free(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex(("127.0.0.1", port)) != 0


def _dexter_server(port: int) -> int:
    from opendive import brains
    from opendive.vla import local_server

    chosen = next((p for p in range(port, port + 20) if _port_free(p)), None)
    if chosen is None:
        print(f"no free port in {port}-{port + 19}", file=sys.stderr)
        return 1
    if chosen != port:
        print(f"port {port} is taken by another program; using {chosen}", file=sys.stderr)
    url = f"ws://127.0.0.1:{chosen}/ws"
    brains.remember_settings(brains.Store(), dexter_url=url)
    print(f"Dexter-1 will listen on {url} (saved to settings; OPENDIVE picks it up on restart or Settings → Apply)",
          file=sys.stderr)  # fmt: skip
    print("first start downloads the server and the 0.8B weights from Hugging Face (SteelmanLabs/Dexter-1-0.8B)",
          file=sys.stderr)  # fmt: skip
    command = local_server(chosen).command
    print("starting:", " ".join(command), file=sys.stderr)
    os.execvp(command[0], command)
    return 0


def _run_policy_env(module: str, args: list[str], extra: tuple[str, ...] = ()) -> int:
    """Run one of opendive.p2p's torch modules in the game hand's own uv environment, in the foreground."""
    from opendive import game_hand

    try:
        command = game_hand.server_command(*args, module=module, extra=extra)
    except game_hand.GameHandUnavailable as error:
        print(error, file=sys.stderr)
        return 1
    print("starting:", " ".join(command), file=sys.stderr)
    os.execvpe(command[0], command, game_hand.server_env())
    return 0


def _doctor(settings: Settings) -> int:
    ok = True

    def line(good: bool, text: str, hint: str = "") -> None:
        nonlocal ok
        ok &= good
        print(f"{'✅' if good else '❌'} {text}" + (f"\n   → {hint}" if hint and not good else ""))

    from opendive import desktop

    line(desktop.is_trusted(), "Accessibility access",
         "System Settings → Privacy & Security → Accessibility: allow the app that runs opendive (Terminal / OPENDIVE)")  # fmt: skip
    line(desktop.screen_capture_allowed(), "Screen Recording access",
         "System Settings → Privacy & Security → Screen & System Audio Recording: allow the same app")  # fmt: skip
    print(f"ℹ️  planner: {settings.provider} / {settings.model} (fastest: {settings.model_fastest or settings.model})")
    if settings.provider == "anthropic":
        import anthropic

        try:
            client = anthropic.Anthropic(api_key=settings.api_key) if settings.api_key else anthropic.Anthropic()
            client.with_options(timeout=10.0, max_retries=0).models.retrieve(settings.model)
            line(True, f"Anthropic credentials work and {settings.model} is available")
        except anthropic.NotFoundError:
            line(False, f"model {settings.model} not found", "set OPENDIVE_MODEL")
        except Exception as error:  # noqa: BLE001 - missing credentials raise before any request
            line(False, f"Anthropic credentials ({type(error).__name__})",
                 "run `ant auth login`, or set ANTHROPIC_API_KEY (in ~/.opendive/env)")  # fmt: skip
    if settings.dexter_url and not dexter_client_installed():
        line(False, "the Dexter-1 client is not installed", DEXTER_INSTALL_HINT)
    elif settings.dexter_url:
        from vla_client.session import probe_server

        result = probe_server(settings.dexter_url, settings.dexter_key)
        line(result.found, f"Dexter-1 server at {settings.dexter_url}",
             "start it with `opendive dexter-server` (MLX on this Mac) or point OPENDIVE_DEXTER_URL to a GPU box")  # fmt: skip
    else:
        print("ℹ️  Dexter-1 is off: fast paths only (OPENDIVE_DEXTER_URL=off)")
    return 0 if ok else 1


def main() -> None:
    parser = argparse.ArgumentParser(prog="opendive", description="OPENDIVE: open, ultra-fast computer use for macOS")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--fastest", action="store_true", help="Model speed: Fastest")
    parser.add_argument("--action-speed", choices=[s.value for s in ActionSpeed])
    parser.add_argument("--no-vla", action="store_true", help="do not use Dexter-1 (fast paths only)")
    parser.add_argument("--no-vision", action="store_true", help="send the planner no screenshot")
    sub = parser.add_subparsers(dest="command", required=True)
    p_serve = sub.add_parser("serve")
    p_serve.add_argument("--local-dexter", action="store_true", help="also start the Dexter-1 MLX server")
    p_serve.add_argument("--port", type=int)
    p_serve.add_argument("--dry-run", action="store_true", help="plan and show, but never touch the screen")
    p_serve.add_argument("--demo", action="store_true", help="canned plan, no model and no screen actions: try the UI")
    p_run = sub.add_parser("run")
    p_run.add_argument("task")
    p_run.add_argument("--dry-run", action="store_true", help="plan only; nothing touches the screen")
    p_run.add_argument("--repeat", type=int, default=1)
    p_dexter = sub.add_parser("dexter-server")
    p_dexter.add_argument("--port", type=int, default=8765)
    sub.add_parser("doctor")
    p_bench = sub.add_parser("bench", help="the reaction test: a 16x16 grid, the blue square clicked again and again")
    p_bench.add_argument("--seconds", type=float, default=60)
    p_bench.add_argument("--record", metavar="FILE.mov", help="film the run (a .mov under ~/Movies)")
    p_bench.add_argument("--clock", choices=("command", "paint", "flush"), default="command",
                         help="command: Nexting's timing; paint: Rikinshah787's; flush: AshtonVaughan's")
    p_game = sub.add_parser("game", help="the game hand (Open-P2P) plays the game in front, then reports")
    p_game.add_argument("--seconds", type=float, default=30.0)
    p_game.add_argument("--countdown", type=float, default=3.0, help="seconds to switch to the game")
    p_game.add_argument("--mouse-scale", type=float, help="policy pixels to points (default 1, or OPENDIVE_GAME_MOUSE_SCALE)")
    p_game.add_argument("--any-app", action="store_true", help="play even if the app in front did not change")
    p_game.add_argument("--bench", type=int, metavar="STEPS", help="only time the policy on a dummy frame")
    p_game_server = sub.add_parser("game-hand-server", help="the game hand's policy process, in the foreground")
    p_game_server.add_argument("--bench", type=int, metavar="STEPS", help="time the policy in its process, then exit")
    p_game_server.add_argument("--idle-exit", type=float, default=0.0, help="exit after this long without a game")
    p_game_server.add_argument("--dtype", choices=("bf16", "fp32"), default="bf16")
    p_game_server.add_argument("--no-compile", action="store_true")
    p_weights = sub.add_parser("game-hand-weights", help="the Open-P2P checkpoint -> ~/.opendive/models/open-p2p")
    p_weights.add_argument("--checkpoint", help="the upstream .ckpt (default: the Hugging Face cache)")
    p_weights.add_argument("--download", action="store_true", help="fetch the checkpoint from Hugging Face first (2.2 GB)")
    p_weights.add_argument("--force", action="store_true")
    args = parser.parse_args()

    from opendive import privacy

    log_format = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format=log_format, stream=sys.stderr)
    for handler in logging.getLogger().handlers:  # tracebacks included: a provider's error may quote the key
        handler.setFormatter(privacy.RedactingFormatter(log_format))
    for noisy in ("httpx", "httpcore", "websockets", "anthropic", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    settings = Settings.from_env()
    from opendive import brains

    settings = brains.apply(settings, brains.Store())  # the brain chosen in the app's Settings window wins
    if args.fastest:
        settings = replace(settings, model_speed=ModelSpeed.FASTEST)
    if args.action_speed:
        settings = replace(settings, action_speed=ActionSpeed(args.action_speed))
    if args.no_vla:
        settings = replace(settings, dexter_url=None)
    if args.no_vision:
        settings = replace(settings, vision=False)

    match args.command:
        case "serve":
            if args.port:
                settings = replace(settings, port=args.port)
            if args.demo:
                settings = replace(settings, provider="demo", dexter_url=None)
            code = asyncio.run(_serve(settings, args.local_dexter, dry_run=args.dry_run or args.demo))
        case "run":
            code = asyncio.run(_run_task(settings, args.task, args.dry_run, max(1, args.repeat)))
        case "dexter-server":
            code = _dexter_server(args.port)
        case "doctor":
            code = _doctor(settings)
        case "bench":
            from opendive import bench

            code = bench.run(args.seconds, args.clock, record=args.record)
        case "game":
            from opendive import game_hand

            if args.bench:
                try:
                    print(game_hand.bench(args.bench))
                    code = 0
                except game_hand.GameHandUnavailable as error:
                    print(f"game hand: {error}", file=sys.stderr)
                    code = 1
            else:
                scale = args.mouse_scale if args.mouse_scale is not None else game_hand.MOUSE_SCALE
                code = game_hand.cli(args.seconds, args.countdown, scale, args.any_app)
        case "game-hand-server":
            from opendive import p2p

            server_args = ["--socket", str(p2p.SOCKET), "--weights", str(p2p.WEIGHTS), "--dtype", args.dtype]
            server_args += ["--idle-exit", f"{args.idle_exit:g}"] if args.idle_exit else []
            server_args += ["--bench", str(args.bench)] if args.bench else []
            server_args += ["--no-compile"] if args.no_compile else []
            code = _run_policy_env("opendive.p2p.server", server_args)
        case "game-hand-weights":
            weights_args = (["--checkpoint", args.checkpoint] if args.checkpoint else []) + \
                (["--download"] if args.download else []) + (["--force"] if args.force else [])  # fmt: skip
            code = _run_policy_env("opendive.p2p.convert", weights_args, ("huggingface_hub",) if args.download else ())
        case _:
            code = 2
    sys.exit(code)


if __name__ == "__main__":
    main()
