"""Companion overlay state model, secure-region annotation guard, and optional Tkinter preview."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from enum import Enum


class CompanionState(str, Enum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    WORKING = "working"
    PAUSED = "paused"
    ERROR = "error"
    DONE = "done"


@dataclass(frozen=True)
class AnnotationRect:
    kind: str  # "ring" | "box" | "shade" | "marker"
    x: int
    y: int
    w: int
    h: int
    label: str = ""


def rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by


@dataclass
class OverlayStateModel:
    """Manages floating status badge, approval countdown, and annotation safety."""

    state: CompanionState = CompanionState.IDLE
    status_text: str = "Ready"
    annotations: list[AnnotationRect] = field(default_factory=list)
    active_approval_summary: str | None = None
    active_approval_seconds: int = 0

    def add_annotation(
        self,
        rect: AnnotationRect,
        *,
        secure_regions: list[tuple[int, int, int, int]] = (),  # type: ignore[assignment]
        frame_size: tuple[int, int] = (1920, 1080),
    ) -> bool:
        """Clamp annotation to frame bounds and refuse drawing over password/secure fields."""
        fw, fh = frame_size
        x = max(0, min(rect.x, fw))
        y = max(0, min(rect.y, fh))
        w = max(0, min(rect.w, fw - x))
        h = max(0, min(rect.h, fh - y))
        if w == 0 or h == 0:
            return False
        for sec in secure_regions:
            if rects_overlap((x, y, w, h), sec):
                return False
        self.annotations.append(AnnotationRect(rect.kind, x, y, w, h, rect.label[:120]))
        return True

    def clear_annotations(self) -> None:
        self.annotations.clear()

    def show_approval(self, summary: str, timeout_s: int = 30) -> None:
        self.state = CompanionState.PAUSED
        self.active_approval_summary = summary[:160]
        self.active_approval_seconds = max(5, min(120, timeout_s))

    def clear_approval(self) -> None:
        self.active_approval_summary = None
        self.active_approval_seconds = 0


def run_preview_ui() -> int:
    """Optional standalone Tkinter companion & approval pill visual preview."""
    import tkinter as tk

    root = tk.Tk()
    root.title("DeskPilot Companion Preview")
    root.attributes("-topmost", True)
    root.geometry("320x140+40+40")
    root.configure(bg="#111827")

    badge = tk.Label(root, text="● DeskPilot — Idle", fg="#34D399", bg="#111827", font=("Segoe UI", 11, "bold"))
    badge.pack(pady=(16, 6))
    sub = tk.Label(root, text="Silent Mode • Zero Password Access", fg="#9CA3AF", bg="#111827", font=("Segoe UI", 9))
    sub.pack(pady=(0, 12))

    states = [
        ("● Idle", "#34D399"),
        ("● Listening…", "#60A5FA"),
        ("● Thinking…", "#A78BFA"),
        ("● Working", "#FBBF24"),
        ("● Paused (Confirm)", "#F97316"),
        ("● Done", "#10B981"),
    ]
    idx = {"v": 0}

    def cycle() -> None:
        idx["v"] = (idx["v"] + 1) % len(states)
        txt, col = states[idx["v"]]
        badge.config(text=f"DeskPilot — {txt}", fg=col)

    tk.Button(root, text="Cycle State", command=cycle, bg="#1F2937", fg="#F9FAFB", relief="flat", padx=12, pady=4).pack()
    root.mainloop()
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--preview", action="store_true")
    a = p.parse_args()
    raise SystemExit(run_preview_ui() if a.preview else 0)
