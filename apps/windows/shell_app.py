"""Clean-room Windows desktop shell, onboarding readiness checker, and command console."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "engine" / "src"))
sys.path.insert(0, str(ROOT / "runtime" / "python_windows"))

from deskpilot_engine.config import ExecutionMode, Platform
from deskpilot_engine.policy import evaluate_action
from deskpilot_engine.router import route_instant
from deskpilot_win.win32_types import is_windows


def compute_readiness() -> dict[str, object]:
    """Generate machine-readable onboarding readiness status (zero secrets included)."""
    problems: list[str] = []
    if not is_windows():
        problems.append("non_windows_host")
    return {
        "platform": sys.platform,
        "engine_version": "0.1.0",
        "default_mode": ExecutionMode.SIMULATE.value,
        "egress_consent_required": True,
        "problems": problems,
        "ready_for_demo": True,
    }


def write_readiness_file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(compute_readiness(), indent=2), encoding="utf-8")
    return path


def run_gui() -> int:
    import tkinter as tk
    from tkinter import scrolledtext

    root = tk.Tk()
    root.title("DeskPilot — Windows Control Shell")
    root.geometry("560x380")
    root.configure(bg="#0F172A")

    tk.Label(root, text="DeskPilot (Clean-Room)", fg="#F8FAFC", bg="#0F172A", font=("Segoe UI", 14, "bold")).pack(
        anchor="w", padx=16, pady=(14, 2)
    )
    tk.Label(
        root,
        text="Offline Demo Active • Zero Screen Data Leaves This Device",
        fg="#34D399",
        bg="#0F172A",
        font=("Segoe UI", 9),
    ).pack(anchor="w", padx=16, pady=(0, 10))

    mode_var = tk.StringVar(value=ExecutionMode.SIMULATE.value)
    mode_frame = tk.Frame(root, bg="#0F172A")
    mode_frame.pack(fill="x", padx=16, pady=4)
    tk.Label(mode_frame, text="Mode:", fg="#CBD5E1", bg="#0F172A", font=("Segoe UI", 10)).pack(side="left", padx=(0, 8))
    for m in (ExecutionMode.SIMULATE, ExecutionMode.SILENT, ExecutionMode.CONTROL, ExecutionMode.COACH):
        tk.Radiobutton(
            mode_frame,
            text=m.value.title(),
            variable=mode_var,
            value=m.value,
            bg="#0F172A",
            fg="#E2E8F0",
            selectcolor="#1E293B",
            activebackground="#0F172A",
            activeforeground="#FFFFFF",
        ).pack(side="left", padx=6)

    input_frame = tk.Frame(root, bg="#0F172A")
    input_frame.pack(fill="x", padx=16, pady=10)
    cmd_var = tk.StringVar(value="Please scroll down 2")
    entry = tk.Entry(input_frame, textvariable=cmd_var, font=("Segoe UI", 11), bg="#1E293B", fg="#F8FAFC", insertbackground="#FFFFFF")
    entry.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=4)

    log = scrolledtext.ScrolledText(root, height=11, bg="#020617", fg="#93C5FD", font=("Consolas", 9), relief="flat")
    log.pack(fill="both", expand=True, padx=16, pady=(4, 14))
    log.insert("end", "Readiness: " + json.dumps(compute_readiness()) + "\n")

    def on_run() -> None:
        text = cmd_var.get().strip()
        mode = ExecutionMode(mode_var.get())
        node = route_instant(text, platform=Platform.WINDOWS, active_app="chrome.exe")
        if node is None:
            log.insert("end", f"[{mode.value}] '{text}' -> routed to streaming PlannerLoop\n")
        else:
            verdict = evaluate_action(node, mode=mode, platform=Platform.WINDOWS)
            log.insert("end", f"[{mode.value}] '{text}' -> {node.raw} | policy={verdict.decision.value} ({verdict.layer})\n")
        log.see("end")

    tk.Button(input_frame, text="Run Dry Check", command=on_run, bg="#2563EB", fg="#FFFFFF", relief="flat", padx=12, pady=5).pack(
        side="right"
    )
    root.mainloop()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="DeskPilot Windows Control Shell")
    parser.add_argument("--check", action="store_true", help="Print readiness JSON and exit")
    args = parser.parse_args()
    if args.check:
        print(json.dumps(compute_readiness(), indent=2))
        return 0
    return run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
