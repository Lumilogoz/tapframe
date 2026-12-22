"""Optional macOS adapter. Imports macOS dependencies only on a desktop run."""
from __future__ import annotations

import asyncio
import sys
import subprocess
from dataclasses import dataclass
from time import perf_counter

from PIL import ImageChops, ImageGrab, ImageStat

from agent import Action, decide, elapsed, encode, make_plan

KEY_CODES = {"ENTER": 36, "TAB": 48, "LEFT": 123, "RIGHT": 124, "DOWN": 125, "UP": 126}


@dataclass(frozen=True)
class Window:
    pid: int
    number: int
    box: tuple[int, int, int, int]  # left, top, right, bottom in logical points

    def point(self, action):
        left, top, right, bottom = self.box
        x, y = action.point((right-left, bottom-top))
        return left+x, top+y


def changed(old, new, action):
    """Check overall drift and the click neighborhood. A heuristic, not a UI lock."""
    if old.size != new.size:
        return True
    diff = ImageChops.difference(old.convert("RGB"), new.convert("RGB")).convert("L")
    if ImageStat.Stat(diff.resize((128, 96))).mean[0] > 3:
        return True
    if action.kind == "C":
        x, y = action.point(old.size)
        patch = diff.crop((max(0, x-26), max(0, y-26), x+27, y+27))
        return ImageStat.Stat(patch).mean[0] > 6
    return False


class Mac:
    def __init__(self, bundle, execute):
        if sys.platform != "darwin":
            raise RuntimeError("mac mode requires macOS. Try 'demo' on this platform.")
        try:
            import Quartz as q
            from AppKit import NSWorkspace
        except ImportError as e:
            raise RuntimeError("Install requirements-mac.txt first") from e
        self.q, self.workspace, self.bundle = q, NSWorkspace.sharedWorkspace(), bundle
        if not q.CGPreflightScreenCaptureAccess():
            q.CGRequestScreenCaptureAccess()
            raise RuntimeError("Grant Screen Recording to your terminal, relaunch it, then retry")
        if execute and not q.CGPreflightPostEventAccess():
            q.CGRequestPostEventAccess()
            raise RuntimeError("Grant Accessibility to your terminal, relaunch it, then retry")
        self.window = self.front()
        self.anchor = self.cursor()

    def front(self):
        q = self.q
        app = self.workspace.frontmostApplication()
        if not app or str(app.bundleIdentifier()) != self.bundle:
            raise RuntimeError(f"Expected {self.bundle} in the foreground. Stopped.")
        pid = app.processIdentifier()
        flags = q.kCGWindowListOptionOnScreenOnly | q.kCGWindowListExcludeDesktopElements
        for info in q.CGWindowListCopyWindowInfo(flags, q.kCGNullWindowID):
            if info[q.kCGWindowLayer] != 0 or info.get(q.kCGWindowAlpha, 1) == 0:
                continue
            if info[q.kCGWindowOwnerPID] != pid:
                raise RuntimeError("Another app covers the front window")
            bounds = info[q.kCGWindowBounds]
            x, y, w, h = (round(bounds[k]) for k in ("X", "Y", "Width", "Height"))
            main = q.CGDisplayBounds(q.CGMainDisplayID()).size
            if min(x, y) < 0 or min(w, h) < 100 or x+w > main.width or y+h > main.height:
                raise RuntimeError("Keep one normal window entirely on the main display")
            return Window(pid, info[q.kCGWindowNumber], (x, y, x+w, y+h))
        raise RuntimeError("No visible foreground window")

    def cursor(self):
        p = self.q.CGEventGetLocation(self.q.CGEventCreate(None))
        return round(p.x), round(p.y)

    def guard(self):
        q = self.q
        state = q.kCGEventSourceStateCombinedSessionState
        if q.CGEventSourceKeyState(state, 53) or self.cursor() != self.anchor:
            raise RuntimeError("Manual input detected. Stopped.")
        if self.front() != self.window:
            raise RuntimeError("Window changed. Stopped.")

    async def capture(self):
        self.guard()
        try:
            image = await asyncio.to_thread(ImageGrab.grab, bbox=self.window.box)
        except subprocess.CalledProcessError as e:
            raise RuntimeError("Screen capture failed. Check Screen Recording permission.") from e
        self.guard()
        return image.convert("RGB")

    async def watch(self, awaitable):
        """Poll for takeover even while the cloud request is in flight."""
        task = asyncio.create_task(awaitable)
        try:
            while not task.done():
                self.guard()
                await asyncio.wait([task], timeout=0.08)
            self.guard()
            return await task
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def post(self, action: Action):
        q = self.q
        self.guard()
        if action.kind == "C":
            point = self.window.point(action)
            for kind in (q.kCGEventMouseMoved, q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp):
                event = q.CGEventCreateMouseEvent(None, kind, point, q.kCGMouseButtonLeft)
                q.CGEventPost(q.kCGHIDEventTap, event)
            self.anchor = point
        elif action.kind in ("K", "T"):
            units = [None] if action.kind == "K" else list(action.value)
            code = KEY_CODES[action.value] if action.kind == "K" else 0
            for char in units:
                self.guard()
                for down in (True, False):
                    event = q.CGEventCreateKeyboardEvent(None, code, down)
                    if char is not None:
                        q.CGEventKeyboardSetUnicodeString(event, len(char.encode("utf-16-le"))//2, char)
                    q.CGEventPost(q.kCGHIDEventTap, event)
        else:
            raise ValueError("Unsupported desktop event")


async def desktop(client, args):
    if sys.platform != "darwin":
        raise RuntimeError("Desktop mode requires macOS")
    print(f"Uploading visible {args.bundle} window area to {args.provider}. "
          f"{'EXECUTION ENABLED' if args.execute else 'PREVIEW ONLY'}")
    print("Focus the target in 5 s. Keep the pointer still. Move it to stop.", flush=True)
    await asyncio.sleep(5)
    mac = Mac(args.bundle, args.execute)
    history, plan, replans = [], None, 0
    for step in range(1, args.steps+1):
        if plan is None:
            context = encode(await mac.capture(), args.width)
            plan, reply = await mac.watch(make_plan(client, args.planner, args.task, history, context, quick=args.quick))
            print(f"Planner {reply.api_ms:.0f} ms · {ascii(plan['action'])}")
        start = perf_counter()
        frame = await mac.capture()
        image = encode(frame, args.width)
        capture_ms = elapsed(start)
        action, reply = await mac.watch(decide(client, args.actor, plan, history, image))
        decision_ms = elapsed(start)
        print(f"{step:02d}  {ascii(action.line())}  capture+JPEG {capture_ms:.0f}  "
              f"TTFT {reply.ttft_ms:.0f}  API {reply.api_ms:.0f}  decision {decision_ms:.0f} ms")
        if not args.execute:
            if action.kind == "C":
                print("Predicted display point:", mac.window.point(action))
            print("Preview complete. No input posted.")
            return
        if action.kind == "DONE":
            print("Model reported completion. Check the target window.")
            return
        if action.kind == "STOP":
            raise RuntimeError("Model requested a stop")
        if action.kind == "REPLAN":
            if replans >= 1:
                raise RuntimeError("Replanning limit reached")
            replans += 1
            history.append("REPLAN")
            plan = None
            continue
        if action.kind == "WAIT":
            await mac.watch(asyncio.sleep(0.4))
            continue
        if history[-2:] == [action.line()] * 2:
            raise RuntimeError("Repeated action. Stopped.")
        if changed(frame, await mac.capture(), action):
            print("Frame changed, dropping stale command")
            continue
        mac.post(action)
        print(f"      Frame to dispatch {elapsed(start):.0f} ms")
        history.append(action.line())
        await asyncio.sleep(0.15)
    raise RuntimeError("Step limit reached, stopped without confirmed completion")
