"""Tapframe · quick planner/action loop and synthetic click benchmark."""
from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
import uuid
from time import perf_counter

import httpx

import lab
from agent import PROVIDERS, decide, elapsed, encode, make_plan


async def run_lab(client, args):
    benchmark = args.mode == "bench"
    live = benchmark or args.live
    trials = args.runs if benchmark else 3
    label = "BENCH" if benchmark else ("LIVE" if live else "OFFLINE")
    print("Tapframe /", label, "·", f"{args.provider} / {args.actor}" if live else "pixel detector, NO API timing")
    start = perf_counter()
    plan_ms = 0.0
    info = {"provider": args.provider if live else "offline", "width": args.width,
            "actor": args.actor if live else "blue-pixel detector",
            "planner": args.planner if live and not benchmark else None,
            "thinking": live and not benchmark and not args.quick}
    if benchmark:
        plan = {"action": "Click the center of the solid blue circle now.",
                "constraint": "Only a single C x y command."}
    else:
        plan, reply = await make_plan(client, args.planner, lab.TASK, [], quick=args.quick)
        plan_ms = reply.api_ms
        print(f"Planner   {plan_ms:.1f} ms   ·   routed {', '.join(plan)}")
    print("Trial  Prediction       TTFT      API     Step    Error    Result")
    rows, history = [], []
    hits = 0
    try:
        for i in range(1, trials+1):
            image, target = lab.board(args.seed, i)
            step = perf_counter()
            url = encode(image, args.width)
            prep_ms = elapsed(step)
            action, reply = await decide(client, args.actor, plan, history, url)
            hit, error = lab.score(action, target)
            step_ms = elapsed(step)
            hits += int(hit)
            command = action.line() if action.kind == "C" else action.kind
            rows.append(dict(
                trial=i, command=command, target=target, hit=hit, error_px=error,
                point=action.point(lab.SIZE) if action.kind == "C" else None,
                jpeg_ms=prep_ms, ttft_ms=reply.ttft_ms, api_ms=reply.api_ms,
                step_ms=step_ms, tokens_in=reply.tokens_in, tokens_out=reply.tokens_out,
            ))
            distance = "-" if error is None else f"{error:.1f}px"
            print(f"{i:>4}   {command:<13} {reply.ttft_ms:>7.1f}  {reply.api_ms:>7.1f}"
                  f"  {step_ms:>7.1f}  {distance:>7}    {'HIT' if hit else 'MISS'}", flush=True)
            if not benchmark:
                history.append(f"{command} -> {'hit' if hit else 'miss'}")
                if not hit:
                    raise RuntimeError("Missed the target. See the report for the predicted point.")
        if not benchmark:
            end, _ = lab.board(args.seed, trials+1, cleared=True)
            final, _ = await decide(client, args.actor, plan, history, encode(end, args.width))
            if final.kind != "DONE":
                raise RuntimeError("Expected DONE on the cleared board")
            info["total_ms"] = elapsed(start)
            print(f"DONE · Planner + {trials} clicks + verification {info['total_ms']:.1f} ms")
    finally:
        if rows:
            print(lab.stats(rows))
            path = lab.report(rows, label, args.seed, plan_ms, info)
            print("Report:", path, "and", path.with_suffix(".json"))
    return hits == trials


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    demo = sub.add_parser("demo", help="3 targets, one plan, final verification. Offline by default.")
    demo.add_argument("--live", action="store_true", help="Call DeepSeek with synthetic images")
    bench = sub.add_parser("bench", help="Live action latency and hit rate, synthetic frames only")
    bench.add_argument("-n", "--runs", type=int, default=10, help="1 to 100 API calls")
    mac = sub.add_parser("mac", help="Send focused window region to your provider. Preview by default.")
    mac.add_argument("task", help="Task for the selected app")
    mac.add_argument("--bundle", default="com.apple.TextEdit", help="Target app bundle ID")
    mac.add_argument("--steps", type=int, default=6)
    mac.add_argument("--execute", action="store_true", help="Allow real clicks, typing and keys")
    for p in (demo, bench, mac):
        p.add_argument("--provider", choices=PROVIDERS, default="go", help="go (OpenCode Go), opencode (usage-based) or deepseek")
        p.add_argument("--actor", help="Action model ID")
        p.add_argument("--width", type=int, default=1024, help="Max image edge, 320 to 2048")
        if p is not mac:
            p.add_argument("--seed", type=int, default=42)
        if p is not bench:
            p.add_argument("--planner", help="Planner model ID")
            p.add_argument("--quick", action="store_true", help="Disable planner thinking for simple tasks")
    args = parser.parse_args(argv or ["demo"])
    default_model = PROVIDERS[args.provider][2]
    args.actor = args.actor or default_model
    if args.mode != "bench":
        args.planner = args.planner or default_model
    if not 320 <= args.width <= 2048:
        parser.error("--width must be between 320 and 2048")
    if args.mode == "bench" and not 1 <= args.runs <= 100:
        parser.error("Use 1 to 100 trials")
    if args.mode == "mac" and not 1 <= args.steps <= 30:
        parser.error("Use 1 to 30 steps")
    return args


async def main(args):
    if args.mode == "mac" and sys.platform != "darwin":
        raise RuntimeError("Desktop mode requires macOS. Try demo or bench.")
    offline = args.mode == "demo" and not args.live
    if offline:
        options = {"transport": httpx.MockTransport(lab.offline_api)}
    else:
        url, env, _ = PROVIDERS[args.provider]
        key = os.environ.get(env, "").strip()
        if not key and sys.stdin.isatty():
            key = getpass.getpass(f"{env} for {args.provider} (hidden, not saved): ").strip()
        if not key:
            raise RuntimeError(f"Set {env} or run in an interactive terminal")
        headers = {"Authorization": f"Bearer {key}", "User-Agent": "Tapframe/0.1"}
        if args.provider in ("go", "opencode"):
            headers["x-opencode-session"] = str(uuid.uuid4())
        options = {"base_url": url, "headers": headers}
    async with httpx.AsyncClient(timeout=httpx.Timeout(60, connect=10), **options) as client:
        if args.mode == "mac":
            from mac import desktop
            await desktop(client, args)
        elif not await run_lab(client, args):
            return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main(arguments(sys.argv[1:]))))
    except KeyboardInterrupt:
        sys.exit(130)
    except httpx.HTTPStatusError as exc:
        sys.exit(f"Provider HTTP {exc.response.status_code}. Check key, balance, model or request limits.")
    except (RuntimeError, ValueError, OSError, httpx.HTTPError) as exc:
        sys.exit(f"Stopped: {exc}")
