"""A native reaction test, measured the way other open-source agents publish theirs.

Nexting-ai's and Rikinshah787's open-skydive numbers come from native test windows: a 16 x 16 grid where one square
lights up at a time, timed until the click the window receives. As in Rikinshah787's src/bench.rs, the window repaints
continuously at the display's rate (so a ProMotion screen stays at 120 Hz) and the clock starts once the new square
has been painted. --clock command starts the clock at the draw command instead (Nexting-ai's way: "the time from
submitting each draw command to receiving the correct click"). --on-change also repaints only when the square moves
(strictest: macOS then lowers the refresh rate between changes). --clock flush draws each new square at once and
hands it to the window server (displayIfNeeded, then a CATransaction flush) and starts the clock after that, with no
continuous repaint: AshtonVaughan/Skydive's way, which publishes 12.87 ms on a 75 Hz screen. A web page adds the browser's own
rendering (Safari draws pages at about 60 fps) to every reaction, so this window lets OPENDIVE be compared on the same
terms. The web replica of OpenAI's test (docs/bench/click-test.html) stays the comparison with Skydive.

    python -m opendive.reaction_test --seconds 60 --grid 16 [--start-after 3]

The window title shows the live result ("Reaction test · 120 hits · avg 31 ms · median 29 ms"); the full result,
with every reaction, goes to ~/Library/Logs/OPENDIVE/reaction-test.json.
"""

from __future__ import annotations

import argparse
import json
import random
import time
from pathlib import Path

import objc
from AppKit import (
    NSApp,
    NSApplication,
    NSApplicationActivationPolicyRegular,
    NSBackingStoreBuffered,
    NSColor,
    NSMakeRect,
    NSRectFill,
    NSTimer,
    NSView,
    NSWindow,
    NSWindowStyleMaskClosable,
    NSWindowStyleMaskTitled,
)

RESULT = Path.home() / "Library" / "Logs" / "OPENDIVE" / "reaction-test.json"
SIDE = 640  # points


class Board(NSView):
    def initWithFrame_(self, frame):
        self = objc.super(Board, self).initWithFrame_(frame)
        if self is None:
            return None
        self.grid, self.cell, self.drawn_at, self.reactions = 16, -1, 0.0, []
        self.continuous, self.pending = True, False  # pending: the new square is not painted yet
        self.clock_from_paint = True  # False: from the draw command (Nexting-ai's way)
        self.flush = False  # draw and flush each new square at once; the clock starts after the flush
        self.hits = self.misses = 0
        self.missed: list = []  # (when, clicked cell, the target's cell, x, y in the view) per miss
        self.times = []  # (drawn_at, handled, event timestamp) per hit, time.monotonic / system uptime
        self.skip, self.refresh = 3, 120.0
        self.running, self.ends_at = False, 0.0
        return self

    def isFlipped(self):
        return True

    def acceptsFirstMouse_(self, event):
        return True

    def drawRect_(self, rect):
        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.04, 0.07, 0.13, 1).set()
        NSRectFill(self.bounds())
        step = SIDE / self.grid
        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.23, 0.27, 0.38, 1).set()
        for k in range(self.grid + 1):
            NSRectFill(NSMakeRect(k * step, 0, 1, SIDE))
            NSRectFill(NSMakeRect(0, k * step, SIDE, 1))
        if self.running and self.cell >= 0:
            NSColor.colorWithCalibratedRed_green_blue_alpha_(0.18, 0.55, 1.0, 1).set()
            col, row = self.cell % self.grid, self.cell // self.grid
            NSRectFill(NSMakeRect(col * step + 1, row * step + 1, step - 1, step - 1))
            if self.pending and self.continuous:
                self.pending = False
                if self.clock_from_paint:
                    self.drawn_at = time.monotonic()  # the square counts as shown once it has been painted

    def light(self):
        cell = self.cell
        while cell == self.cell:
            cell = random.randrange(self.grid * self.grid)
        self.cell = cell
        self.setNeedsDisplay_(True)
        self.pending = True
        if self.flush:
            from Quartz import CATransaction

            self.displayIfNeeded()
            CATransaction.flush()
        self.drawn_at = time.monotonic()  # the draw command (the clock's start with --on-change; else when painted)

    def mouseDown_(self, event):
        now = time.monotonic()
        if not self.running:
            return
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        step = SIDE / self.grid
        cell = int(point.y // step) * self.grid + int(point.x // step)
        if cell == self.cell:
            self.hits += 1
            self.reactions.append((now - self.drawn_at) * 1000)
            self.times.append((self.drawn_at, now, float(event.timestamp())))  # the system's own time of the event
            self.light()
        else:
            self.misses += 1
            self.missed.append((round(now, 3), cell, self.cell, round(point.x), round(point.y)))
        self.show()

    def show(self):
        done = " · done" if not self.running and self.hits else ""
        title = f"Reaction test{done} · {self.hits} hits"
        if self.reactions:
            ordered = sorted(self.reactions)
            title += f" · avg {sum(ordered) / len(ordered):.0f} ms · median {ordered[len(ordered) // 2]:.0f} ms"
        title += f" · misses {self.misses}"
        self.window().setTitle_(title)

    def repaint_(self, timer):
        self.setNeedsDisplay_(True)

    def start_(self, timer):
        self.running = True
        self.light()
        self.show()

    def finish_(self, timer):
        self.running = False
        # the application object as it is now: the module's NSApp was bound before it existed (None), so test windows
        # stayed open, each repainting 120 times a second, and slowed the window server for every run after them
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            5.0, NSApplication.sharedApplication(), "terminate:", None, False)
        self.setNeedsDisplay_(True)
        self.show()
        counted = self.reactions[self.skip:]  # after the warm-up hits, as Nexting averages
        ordered = sorted(counted)
        frame_ms = 1000.0 / self.refresh
        frames: dict[str, int] = {}
        for r in counted:  # how many display frames each reaction took: the result moves a whole frame at a time
            key = str(max(1, round(r / frame_ms)))
            frames[key] = frames.get(key, 0) + 1
        RESULT.parent.mkdir(parents=True, exist_ok=True)
        RESULT.write_text(json.dumps({
            "grid": self.grid, "hits": self.hits, "misses": self.misses, "missed": self.missed[:200], "warm_up_skipped": self.skip,
            "refresh_hz": self.refresh, "frames": dict(sorted(frames.items(), key=lambda kv: int(kv[0]))),
            "avg_all_ms": round(sum(self.reactions) / len(self.reactions), 2) if self.reactions else None,
            "clock": ("after drawing and flushing the square, repaint on change" if self.flush else
                      ("from the paint" if self.clock_from_paint else "from the draw command")
                      + (", continuous repaint" if self.continuous else ", repaint on change")),
            "avg_ms": round(sum(ordered) / len(ordered), 2) if ordered else None,
            "median_ms": round(ordered[len(ordered) // 2], 2) if ordered else None,
            "p90_ms": round(ordered[int(len(ordered) * 0.9)], 2) if ordered else None,
            "reactions_ms": [round(r, 2) for r in self.reactions],
            "times": self.times,
        }, indent=1))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--grid", type=int, default=16)
    parser.add_argument("--start-after", type=float, default=3)
    parser.add_argument("--on-change", action="store_true", help="repaint only on changes; clock from the draw command")
    parser.add_argument("--skip", type=int, default=3, help="warm-up hits left out of the averages (Nexting: 3)")
    parser.add_argument("--clock", choices=("paint", "command", "flush"), default="paint",
                        help="start each reaction when the square is painted (Rikinshah787), at the draw command "
                             "(Nexting) or after drawing it and flushing it to the window server (AshtonVaughan)")
    args = parser.parse_args()
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyRegular)
    window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(300, 200, SIDE, SIDE), NSWindowStyleMaskTitled | NSWindowStyleMaskClosable, NSBackingStoreBuffered, False)
    board = Board.alloc().initWithFrame_(NSMakeRect(0, 0, SIDE, SIDE))
    board.grid = args.grid
    board.skip = max(0, args.skip)
    from AppKit import NSScreen

    board.refresh = float(NSScreen.mainScreen().maximumFramesPerSecond() or 60)
    board.flush = args.clock == "flush"
    board.continuous = not args.on_change and not board.flush
    board.clock_from_paint = board.continuous and args.clock == "paint"
    if board.continuous:  # repaint every frame, like an immediate-mode test window
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(1 / 120, board, "repaint:", None, True)
    window.setContentView_(board)
    window.setTitle_("Reaction test")
    window.center()
    window.makeKeyAndOrderFront_(None)
    app.activateIgnoringOtherApps_(True)
    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(args.start_after, board, "start:", None, False)
    NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(args.start_after + args.seconds, board, "finish:", None, False)
    NSApp.run()


if __name__ == "__main__":
    main()
