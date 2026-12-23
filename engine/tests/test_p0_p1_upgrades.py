"""Unit tests for P0/P1 upgrades: router, safety, failover, needs_input, fuzzy resolver, tools, state."""

from __future__ import annotations

import asyncio
import sys
import unittest
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "runtime" / "python_windows"))

from deskpilot_engine.config import EngineSettings, ExecutionMode, Platform
from deskpilot_engine.dsl import ActionNode
from deskpilot_engine.planner import PlannerLoop
from deskpilot_engine.policy import Decision, evaluate_action
from deskpilot_engine.providers import FailoverProvider, PlannerRequest, ProviderCallError, ProviderTiming, StreamChunk
from deskpilot_engine.router import route_instant
from deskpilot_engine.router.fuzzy_resolver import normalize_app_name, normalize_command
from deskpilot_engine.session.conversation_state import ConversationState
from deskpilot_win.tools.office_com import validate_cell_ref
from deskpilot_win.tools.window_ops import apply_window_state
from deskpilot_win.tools.youtube_resolver import YouTubeResolveError, validate_youtube_watch_url


@dataclass
class _StubProvider:
    name_val: str
    chunks: list[str] = field(default_factory=list)
    error: ProviderCallError | None = None
    timing: ProviderTiming = field(default_factory=ProviderTiming)

    @property
    def name(self) -> str:
        return self.name_val

    async def stream_turn(self, request: PlannerRequest) -> AsyncIterator[StreamChunk]:
        if self.error is not None:
            raise self.error
        for i, text in enumerate(self.chunks):
            yield StreamChunk(text=text, offset=i, attempt=0)


class TestP0P1Upgrades(unittest.TestCase):
    def test_fast_router_new_tab_and_instant_keys(self) -> None:
        tab = route_instant("open new tab", platform=Platform.WINDOWS)
        self.assertIsNotNone(tab)
        self.assertEqual(tab.verb, "chord")  # type: ignore[union-attr]
        self.assertEqual(tab.args["keys"], ["ctrl", "t"])  # type: ignore[union-attr]

        self.assertIsNone(route_instant("open tab", platform=Platform.WINDOWS))

        bs = route_instant("backspace", platform=Platform.WINDOWS)
        self.assertIsNotNone(bs)
        self.assertEqual(bs.args["keys"], ["backspace"])  # type: ignore[union-attr]

        ent = route_instant("press enter", platform=Platform.WINDOWS)
        self.assertIsNotNone(ent)
        self.assertEqual(ent.args["keys"], ["enter"])  # type: ignore[union-attr]

        sel = route_instant("select all", platform=Platform.WINDOWS)
        self.assertIsNotNone(sel)
        self.assertEqual(sel.args["keys"], ["ctrl", "a"])  # type: ignore[union-attr]

        bs_filler = route_instant("backspace on.", platform=Platform.WINDOWS)
        self.assertIsNotNone(bs_filler)
        self.assertEqual(bs_filler.args["keys"], ["backspace"])  # type: ignore[union-attr]

    def test_voice_hallucination_filter(self) -> None:
        from deskpilot_win.voice_runner import is_hallucinated_transcript, is_low_confidence_stt

        self.assertFalse(is_hallucinated_transcript("open notepad"))
        self.assertFalse(is_hallucinated_transcript("open excel and select blank workbook"))
        self.assertTrue(
            is_hallucinated_transcript(
                "open notepad, close, open, open, close, open, close, open, close, open, close"
            )
        )
        self.assertTrue(is_hallucinated_transcript(" ".join(["word"] * 16)))
        self.assertTrue(is_low_confidence_stt(-1.5, 0.2))
        self.assertTrue(is_low_confidence_stt(-0.3, 0.85))
        self.assertFalse(is_low_confidence_stt(-0.25, 0.1))

    def test_policy_confirms_data_loss_buttons(self) -> None:
        for label in ("Don't Save", "Discard", "Replace", "Overwrite"):
            node = ActionNode(verb="tap", args={"element_id": 1}, raw="tap @1", line_index=0)
            res = evaluate_action(
                node,
                mode=ExecutionMode.CONTROL,
                platform=Platform.WINDOWS,
                target_element={"id": 1, "role": "button", "name": label},
            )
            self.assertEqual(res.decision, Decision.CONFIRM, f"Expected CONFIRM for {label!r}")

    def test_planner_returns_needs_input_when_only_asking_question(self) -> None:
        prov = _StubProvider(
            name_val="stub",
            chunks=['reply "Which song?"\ncomplete "waiting for user choice"\n'],
        )
        replies: list[str] = []

        async def _dispatch(aid: str, node: ActionNode, sim: bool) -> dict:
            return {"ok": True}

        async def _approve(aid: str, node: ActionNode, res) -> bool:
            return True

        async def _reply(msg: str) -> None:
            replies.append(msg)

        loop = PlannerLoop(
            provider=prov,
            settings=EngineSettings(),
            platform=Platform.WINDOWS,
            mode=ExecutionMode.CONTROL,
            dispatch_fn=_dispatch,
            approval_fn=_approve,
            reply_fn=_reply,
        )
        report = asyncio.run(loop.run("play song", elements=[]))
        self.assertEqual(report.status, "needs_input")
        self.assertEqual(report.executed, 0)
        self.assertEqual(replies, ["Which song?"])

    def test_failover_provider_switches_on_429(self) -> None:
        bad = _StubProvider(name_val="groq", error=ProviderCallError("HTTP 429 RPD", status=429))
        good = _StubProvider(name_val="gemini", chunks=['complete "ok"\n'])
        fo = FailoverProvider([bad, good])
        req = PlannerRequest(goal="test", platform="windows", mode="control", frame_jpeg=None, elements=[])

        async def _collect() -> list[str]:
            return [c.text async for c in fo.stream_turn(req)]

        out = asyncio.run(_collect())
        self.assertEqual(out, ['complete "ok"\n'])
        self.assertEqual(fo.active_provider, "gemini")

    def test_fuzzy_resolver_phonetic_and_close_match(self) -> None:
        m1 = normalize_command("close gamble")
        self.assertIsNotNone(m1)
        self.assertEqual(m1.text, "close camera")  # type: ignore[union-attr]

        m2 = normalize_command("open not bad")
        self.assertIsNotNone(m2)
        self.assertEqual(m2.text, "open notepad")  # type: ignore[union-attr]

        m3 = normalize_app_name("dexer")
        self.assertIsNotNone(m3)
        self.assertEqual(m3.text, "excel")  # type: ignore[union-attr]

    def test_conversation_state_tracks_and_expires_questions(self) -> None:
        st = ConversationState(question_ttl_s=30.0)
        st.record_user("open youtube", now=10.0)
        st.record_assistant("Which song?", now=11.0)
        self.assertEqual(st.active_question(now=20.0), "Which song?")
        self.assertIn("pending_question: Which song?", st.render_notes(now=20.0))
        self.assertEqual(st.active_question(now=50.0), "")

    def test_deterministic_tools_validation(self) -> None:
        self.assertEqual(validate_cell_ref("a2"), "A2")
        with self.assertRaises(ValueError):
            validate_cell_ref("A2:B3;DROP")
        self.assertEqual(
            validate_youtube_watch_url("https://www.youtube.com/watch?v=abc123"),
            "https://www.youtube.com/watch?v=abc123",
        )
        with self.assertRaises(YouTubeResolveError):
            validate_youtube_watch_url("http://evil.example/watch?v=1")
        bad_win = apply_window_state("invalid_action", hwnd=1)
        self.assertFalse(bad_win.ok)


if __name__ == "__main__":
    unittest.main()
