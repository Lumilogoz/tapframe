"""No key, display or network required."""
import asyncio
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from PIL import Image, ImageDraw

import agent
import lab
import mac
import tapframe


class GuardTests(unittest.TestCase):
    def test_route_only_public_fields(self):
        routed = agent.route(lab.MOCK_PLAN)
        self.assertEqual(set(routed), {"action", "constraint", "expect", "replan"})
        self.assertNotIn("fixture", str(routed))
        self.assertEqual(agent.route("```xml\n" + lab.MOCK_PLAN + "\n```"), routed)

    def test_bad_plan_rejected(self):
        for invalid in ("<plan/>", "<!DOCTYPE plan>" + lab.MOCK_PLAN,
                        lab.MOCK_PLAN.replace("<plan>", "<plan><action>extra</action>"),
                        lab.MOCK_PLAN.replace("Ignore", "<nested/>Ignore"), "<plan>"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                agent.route(invalid)

    def test_command_boundary(self):
        for invalid in ("C 1001 0", "C 20 -5", "C 1 2\nK ENTER", "T text\nC 5 2",
                        "T \x1b", "T " + "x" * 161, "K CMD", "K ENTER please", "shell echo"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                agent.parse(invalid)
        for line in ("C 500 350", "T 你好 world", "K ENTER", "WAIT", "REPLAN", "STOP", "DONE"):
            self.assertEqual(agent.parse(line).line(), line)

    def test_window_mapping(self):
        win = mac.Window(1, 2, (30, 50, 831, 451))
        self.assertEqual(win.point(agent.parse("C 0 0")), (30, 50))
        self.assertEqual(win.point(agent.parse("C 1000 1000")), (830, 450))
        self.assertEqual(win.point(agent.parse("C 500 500")), (430, 250))

    def test_target_changed(self):
        before = Image.new("RGB", (800, 400), "white")
        after = before.copy()
        ImageDraw.Draw(after).rectangle((389, 190, 412, 208), fill="red")
        click = agent.parse("C 500 500")
        self.assertFalse(mac.changed(before, before, click))
        self.assertTrue(mac.changed(before, after, click))
        self.assertTrue(mac.changed(before, before.resize((400, 200)), click))

    def test_baseline_reproducible(self):
        self.assertEqual(lab.board(42, 8)[1], lab.board(42, 8)[1])
        self.assertNotEqual(lab.board(42, 8)[1], lab.board(42, 9)[1])


class LoopTests(unittest.IsolatedAsyncioTestCase):
    async def test_route_survives_real_serialization(self):
        bodies = []
        def api(request):
            bodies.append(json.loads(request.content))
            return lab.offline_api(request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
            plan, _ = await agent.make_plan(client, "planner", "private task", [])
            frame, target = lab.board(8, 3)
            action, _ = await agent.decide(client, "actor", plan, list(range(20)), agent.encode(frame, 320))
        self.assertTrue(lab.score(action, target)[0])
        self.assertEqual([b["thinking"]["type"] for b in bodies], ["enabled", "disabled"])
        self.assertNotIn("fixture", str(bodies[-1]))
        self.assertNotIn("private task", str(bodies[-1]))
        blocks = bodies[-1]["messages"][1]["content"]
        self.assertEqual(json.loads(blocks[0]["text"])["recent"], [16, 17, 18, 19])
        self.assertTrue(blocks[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))

    async def test_quick_plan_and_provider(self):
        args = tapframe.arguments(["demo", "--quick", "--live"])
        self.assertEqual((args.provider, args.actor), ("go", "deepseek-v4.1-flash"))
        seen = []
        def api(request):
            seen.append(request)
            return lab.offline_api(request)
        url, _, _ = agent.PROVIDERS[args.provider]
        async with httpx.AsyncClient(base_url=url, transport=httpx.MockTransport(api)) as client:
            await agent.make_plan(client, args.planner, "test", [], quick=args.quick)
        self.assertEqual(str(seen[0].url), "https://opencode.ai/inference/go/openai/v1/chat/completions")
        self.assertEqual(json.loads(seen[0].content)["thinking"]["type"], "disabled")

    async def test_incomplete_response_does_not_execute(self):
        for ending in ("", 'data: [DONE]\n\n',
                       'data: {"choices":[{"finish_reason":"length"}]}\n\ndata: [DONE]\n\n'):
            def truncated(request):
                return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"C 1 2"}}]}\n\n'+ending)
            async with httpx.AsyncClient(transport=httpx.MockTransport(truncated)) as client:
                with self.assertRaises(ValueError):
                    await agent.complete(client, "actor", False, {})

    async def test_usage_with_final_delta(self):
        def api(request):
            events = ['data: {"choices":[{"delta":{"content":"C 20"}}]}',
                      'data: {"choices":[{"delta":{"content":" 40"}}]}',
                      'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
                      '"usage":{"prompt_tokens":775,"completion_tokens":5}}', 'data: [DONE]']
            return httpx.Response(200, text="\n\n".join(events))
        async with httpx.AsyncClient(transport=httpx.MockTransport(api)) as client:
            reply = await agent.complete(client, "actor", False, {})
        self.assertEqual((reply.text, reply.tokens_in, reply.tokens_out), ("C 20 40", 775, 5))
        self.assertLessEqual(reply.ttft_ms, reply.api_ms)

    async def test_takeover_cancels_pending_action(self):
        device = mac.Mac.__new__(mac.Mac)
        cancelled = asyncio.Event()

        async def pending():
            try:
                await asyncio.sleep(8)
            finally:
                cancelled.set()

        with patch.object(device, "guard", side_effect=[None, RuntimeError("takeover")]):
            with self.assertRaisesRegex(RuntimeError, "takeover"):
                await device.watch(pending())
        self.assertTrue(cancelled.is_set())

    async def test_demo_and_benchmark(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(await tapframe.main(tapframe.arguments([])), 0)
                async with httpx.AsyncClient(transport=httpx.MockTransport(lab.offline_api)) as client:
                    self.assertTrue(await tapframe.run_lab(client, tapframe.arguments(["bench", "-n", "5"])))
            for name, count in (("offline", 3), ("benchmark", 5)):
                data = json.loads(Path(f"reports/{name}.json").read_text())
                self.assertEqual(len(data["rows"]), count)
                self.assertTrue(all(r["hit"] for r in data["rows"]))
                self.assertEqual(Path(f"reports/{name}.html").read_text().count("<article>"), count)

    async def test_preview_never_dispatches(self):
        args = tapframe.arguments(["mac", "Click the circle"])
        with patch("mac.sys.platform", "darwin"), patch("mac.Mac") as cls, \
             patch("mac.asyncio.sleep"), contextlib.redirect_stdout(io.StringIO()):
            dev = cls.return_value
            async def capture():
                return lab.board(42, 1)[0]
            dev.capture = capture
            dev.watch = lambda coro: coro
            dev.window = mac.Window(1, 1, (0, 0, 1024, 640))
            async with httpx.AsyncClient(transport=httpx.MockTransport(lab.offline_api)) as client:
                await mac.desktop(client, args)
            dev.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
