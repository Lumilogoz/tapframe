"""A synthetic click task. No OS input or screen capture, even in live mode."""
import base64
import io
import json
import math
import random
import statistics
from html import escape
from pathlib import Path

import httpx
from PIL import Image, ImageChops, ImageDraw, ImageFont

from agent import Action

TASK = "Click the center of the solid blue circle each time it appears. Finish only when CLEARED is visible."
SIZE = (1024, 640)
RADIUS = 34
BLUE = (27, 87, 255)
MOCK_PLAN = """<plan><note>Local fixture only</note><action>Click each blue circle</action>
<constraint>Ignore other colors</constraint><expect>CLEARED is visible</expect>
<replan>Layout no longer resembles a board</replan></plan>"""


def board(seed, index, cleared=False):
    """One blue target and three distractors. Positions vary by seed and trial."""
    rng = random.Random(f"{seed}/{index}")
    canvas = Image.new("RGB", SIZE, "#f4f5f7")
    draw = ImageDraw.Draw(canvas)
    big = ImageFont.load_default(size=27)
    small = ImageFont.load_default(size=18)
    draw.text((42, 25), "Tapframe", fill="#172034", font=big)
    draw.text((980, 43), f"TRIAL  /  {index:02d}", anchor="rm", fill="#596779", font=small)
    draw.rounded_rectangle((36, 90, 988, 556), 22, fill="white", outline="#d3dbe6")
    if cleared:
        draw.text((512, 315), "CLEARED", anchor="mm", font=big, fill="#147253")
        return canvas, None
    draw.text((42, 597), "Click the blue circle", anchor="lm", fill="#394357", font=small)
    points = []
    for color in (BLUE, "#f27846", "#f5c451", "#26ba91"):
        while True:
            x, y = rng.randint(100, 924), rng.randint(150, 494)
            if all(math.dist((x, y), p) > 120 for p in points):
                break
        points.append((x, y))
        r = RADIUS
        draw.ellipse((x-r, y-r, x+r, y+r), fill=color)
    return canvas, points[0]


def offline_api(request):
    """Exercise the real request/stream/parser pipeline with a tiny blue-pixel detector."""
    body = json.loads(request.content)
    thinking = body["thinking"]["type"] == "enabled"
    if body["messages"][0]["content"].startswith("Plan a short GUI task"):
        text = MOCK_PLAN
    else:
        uri = body["messages"][1]["content"][1]["image_url"]["url"]
        image = Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1])))
        red, _, blue = image.convert("RGB").split()
        box = ImageChops.subtract(blue, red).point(lambda d: 255 if d > 140 else 0).getbbox()
        if box:
            x, y, right, bottom = box
            text = f"C {round((x+right-1)*500/(image.width-1))} {round((y+bottom-1)*500/(image.height-1))}"
        else:
            text = "DONE"
    events = [{"delta": {"role": "assistant"}}]
    if thinking:
        events.append({"delta": {"reasoning_content": "ignored fixture"}})
    events.extend({"delta": {"content": text[i:i+4]}} for i in range(0, len(text), 4))
    events.append({"delta": {}, "finish_reason": "stop"})
    payload = "".join('data: ' + json.dumps({"choices": [e]}) + '\n\n' for e in events)
    return httpx.Response(200, text=payload + "data: [DONE]\n\n")


def score(action: Action, target):
    if action.kind != "C":
        return False, None
    dist = math.dist(action.point(SIZE), target)
    return dist <= RADIUS, round(dist, 1)


def stats(rows):
    if not rows:
        return ""
    def summary(key):
        values = sorted(r[key] for r in rows)
        return f"{statistics.median(values):.1f} / {values[math.ceil(0.95*len(values))-1]:.1f}"
    return (f"Hits {sum(r['hit'] for r in rows)}/{len(rows)}   ·   p50 / p95 (ms)   "
            f"TTFT {summary('ttft_ms')}   ·   Frame to action {summary('step_ms')}")


def report(rows, label, seed, plan_ms, info):
    """Regenerate only synthetic boards, keeping screen data out of reports."""
    folder = Path("reports")
    folder.mkdir(exist_ok=True)
    name = "offline" if label == "OFFLINE" else "benchmark" if label == "BENCH" else "live"
    path = folder / f"{name}.html"
    style = """
    body{max-width:1080px;margin:4vh auto;padding:0 24px;color:#152237;background:#f4f5f7;
    font:16px/1.6 system-ui,sans-serif;font-variant-numeric:tabular-nums}
    h1{font-size:36px;letter-spacing:-1px;margin:12px 0}small{color:#46566b}
    section{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr));gap:18px}
    article{background:white;border:1px solid #d9dee8;border-radius:16px;padding:14px}
    img{display:block;width:100%;border-radius:10px} b{float:right}
    code{color:#43516a} .hit{color:#007253} .miss{color:#ba3e12}
    """
    header = "Offline pixel detector · no model timing" if label == "OFFLINE" else escape(f"{info['provider']} · {info['actor']} · synthetic targets")
    out = [f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
           f'<title>Tapframe · {label}</title><style>{style}</style><small>{header} / seed {seed}</small>'
           f'<h1>Tapframe · {label}</h1><p>{stats(rows)}</p>'
           f'<p>Planner {plan_ms:.1f} ms &nbsp; / &nbsp; Crosshairs mark predicted clicks.</p><section>']
    for row in rows:
        image, _ = board(seed, row["trial"])
        point = row["point"]
        if point:
            x, y = point
            draw = ImageDraw.Draw(image)
            for color, width in (("white", 7), ("#101928", 3)):
                draw.line((x-22, y, x+22, y), fill=color, width=width)
                draw.line((x, y-22, x, y+22), fill=color, width=width)
        image.thumbnail((640, 400))
        buf = io.BytesIO()
        image.save(buf, "PNG")
        data = base64.b64encode(buf.getvalue()).decode()
        status = "hit" if row["hit"] else "miss"
        out.append(f'<article><img src="data:image/png;base64,{data}" alt="Trial {row["trial"]}">'
                   f'<p><code>{escape(row["command"])}</code><b class="{status}">{status.upper()}</b></p>'
                   f'<small>TTFT {row["ttft_ms"]:.1f} ms · Step {row["step_ms"]:.1f} ms</small></article>')
    path.write_text("".join(out) + "</section>", encoding="utf-8")
    path.with_suffix(".json").write_text(json.dumps(
        {"mode": label, **info, "seed": seed, "plan_ms": plan_ms, "rows": rows}, indent=2), encoding="utf-8")
    return path
