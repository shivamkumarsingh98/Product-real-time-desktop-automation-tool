"""Deterministic parameterized workflow recorder and replay resolver.

Security invariants:
- NO raw coordinates, transient element IDs, raw typed values, or secrets are saved.
- Each step stores semantic (role + label) and optional word index from the user prompt.
- Every replayed step still passes through the full Safety Policy Engine.
- Ambiguous or missing UI elements fall back cleanly to the AI planner.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..dsl import ActionNode


@dataclass(frozen=True)
class WorkflowStep:
    kind: str  # "tap_element" | "fill_from_prompt_word" | "planner_handoff"
    role: str = ""
    label: str = ""
    prompt_word_index: int | None = None  # 1-based index into request tokens


@dataclass(frozen=True)
class SavedWorkflow:
    name: str
    target_app: str
    steps: list[WorkflowStep] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    @classmethod
    def from_json(cls, raw: str) -> SavedWorkflow:
        data = json.loads(raw)
        steps = [WorkflowStep(**s) for s in data.get("steps", [])]
        return cls(name=str(data["name"]), target_app=str(data["target_app"]), steps=steps)


_RUN_RE = re.compile(r"^run\s+([a-z0-9][a-z0-9 _-]{0,48})$", re.I)


def parse_workflow_trigger(text: str) -> str | None:
    m = _RUN_RE.match(text.strip())
    return m.group(1).strip().lower() if m else None


def build_candidate_workflow(
    *,
    name: str,
    target_app: str,
    prompt_text: str,
    executed_actions: list[tuple[ActionNode, dict[str, Any] | None]],
) -> SavedWorkflow | None:
    """Distill a successful app_only run into a secret-free reviewable workflow."""
    words = prompt_text.strip().split()
    steps: list[WorkflowStep] = []

    for node, el in executed_actions:
        if el is None or el.get("is_password") is True:
            return None
        role = str(el.get("role", "")).lower().strip()
        label = str(el.get("name", "")).strip()
        if not role or not label:
            steps.append(WorkflowStep(kind="planner_handoff"))
            continue

        if node.verb == "tap":
            steps.append(WorkflowStep(kind="tap_element", role=role, label=label))
        elif node.verb == "fill":
            typed = str(node.args.get("text", "")).strip()
            match_idx = next((i + 1 for i, w in enumerate(words) if w.lower() == typed.lower()), None)
            if match_idx is None:
                # Avoid baking arbitrary raw values into reusable workflows.
                steps.append(WorkflowStep(kind="planner_handoff"))
            else:
                steps.append(
                    WorkflowStep(kind="fill_from_prompt_word", role=role, label=label, prompt_word_index=match_idx)
                )
        else:
            steps.append(WorkflowStep(kind="planner_handoff"))

    return SavedWorkflow(name=name.strip().lower(), target_app=target_app, steps=steps) if steps else None


def resolve_workflow_step(
    step: WorkflowStep,
    *,
    elements: list[dict[str, Any]],
    prompt_args: list[str],
    expected_app: str | None = None,
    active_app: str | None = None,
) -> ActionNode | None:
    """Resolve one saved step to an ActionNode, or None to hand back to the AI planner."""
    if expected_app and active_app:
        exp_norm = expected_app.strip().lower().removesuffix(".exe").removesuffix(".app")
        act_norm = active_app.strip().lower().removesuffix(".exe").removesuffix(".app")
        if exp_norm != act_norm:
            return None
    if step.kind == "planner_handoff":
        return None
    matches = [
        el
        for el in elements
        if not el.get("is_password")
        and el.get("enabled", True) is True
        and str(el.get("role", "")).lower() == step.role
        and str(el.get("name", "")).strip().lower() == step.label.lower()
    ]
    if len(matches) != 1:
        return None
    el_id = int(matches[0]["id"])
    if step.kind == "tap_element":
        return ActionNode(verb="tap", args={"element_id": el_id}, raw=f"tap @{el_id}", line_index=0)
    if step.kind == "fill_from_prompt_word" and step.prompt_word_index is not None:
        idx = step.prompt_word_index - 1
        if 0 <= idx < len(prompt_args):
            value = prompt_args[idx]
            escaped = value.replace("\\", "\\\\").replace('"', '\\"')
            return ActionNode(
                verb="fill", args={"element_id": el_id, "text": value}, raw=f'fill @{el_id} "{escaped}"', line_index=0
            )
    return None


def save_workflow(directory: Path, wf: SavedWorkflow) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^a-z0-9_-]", "_", wf.name.lower())
    target = directory / f"{safe_name}.json"
    target.write_text(wf.to_json(), encoding="utf-8")
    return target
