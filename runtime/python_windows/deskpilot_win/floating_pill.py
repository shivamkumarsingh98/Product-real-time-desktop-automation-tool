"""Clean frameless top-center floating pill overlay for DeskPilot (zero terminal needed)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from typing import Callable

from .app_logging import LOG_FILE, get_app_logger


class FloatingPillUI:
    """Always-on-top draggable pill showing Idle / Listening / Thinking / Stop + quick Logs button."""

    def __init__(
        self,
        *,
        on_toggle_listen: Callable[[bool], None] | None = None,
        on_open_settings: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
    ) -> None:
        self._on_toggle_listen = on_toggle_listen
        self._on_open_settings = on_open_settings
        self._on_quit = on_quit
        self._listening = False
        self._drag_x = 0
        self._drag_y = 0
        self._logger = get_app_logger()

        self.root = tk.Tk()
        self.root.title("DeskPilot")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#1E293B")

        pill_w, pill_h = 248, 46
        sw = self.root.winfo_screenwidth()
        x = max(0, (sw - pill_w) // 2)
        self.root.geometry(f"{pill_w}x{pill_h}+{x}+14")

        frame = tk.Frame(self.root, bg="#1E293B", highlightbackground="#38BDF8", highlightthickness=1)
        frame.pack(fill="both", expand=True)

        self._dot = tk.Canvas(frame, width=14, height=14, bg="#1E293B", highlightthickness=0)
        self._dot_id = self._dot.create_oval(2, 2, 12, 12, fill="#64748B", outline="")
        self._dot.pack(side="left", padx=(10, 4))

        self._label = tk.Label(
            frame,
            text="DeskPilot",
            fg="#F8FAFC",
            bg="#1E293B",
            font=("Segoe UI", 10, "bold"),
            cursor="fleur",
        )
        self._label.pack(side="left", padx=(0, 6))

        self._toggle_btn = tk.Button(
            frame,
            text="Start",
            command=self._handle_toggle,
            bg="#0EA5E9",
            fg="#FFFFFF",
            activebackground="#0284C7",
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=8,
            pady=2,
            cursor="hand2",
        )
        self._toggle_btn.pack(side="left", padx=2)

        self._log_btn = tk.Button(
            frame,
            text="Log",
            command=self._open_logs,
            bg="#334155",
            fg="#E2E8F0",
            relief="flat",
            font=("Segoe UI", 8),
            padx=6,
            pady=2,
            cursor="hand2",
        )
        self._log_btn.pack(side="left", padx=2)

        self._settings_btn = tk.Button(
            frame,
            text="⚙",
            command=self._open_settings,
            bg="#334155",
            fg="#E2E8F0",
            relief="flat",
            font=("Segoe UI", 9),
            padx=5,
            pady=1,
            cursor="hand2",
        )
        self._settings_btn.pack(side="left", padx=1)

        self._quit_btn = tk.Button(
            frame,
            text="✕",
            command=self._handle_quit,
            bg="#334155",
            fg="#FCA5A5",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=6,
            pady=1,
            cursor="hand2",
        )
        self._quit_btn.pack(side="right", padx=(2, 6))

        for widget in (frame, self._label):
            widget.bind("<Button-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._do_drag)

    def _start_drag(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        self._drag_x = event.x
        self._drag_y = event.y

    def _do_drag(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        nx = self.root.winfo_x() + (event.x - self._drag_x)
        ny = self.root.winfo_y() + (event.y - self._drag_y)
        self.root.geometry(f"+{nx}+{ny}")

    def set_state(self, state: str) -> None:
        """Thread-safe pill state update: idle | listening | thinking | working | error."""
        styles = {
            "idle": ("DeskPilot", "#64748B", "Start", "#0EA5E9"),
            "listening": ("Listening", "#22C55E", "Stop", "#EF4444"),
            "thinking": ("Thinking…", "#F59E0B", "Stop", "#EF4444"),
            "working": ("Working…", "#38BDF8", "Stop", "#EF4444"),
            "error": ("Check Log", "#EF4444", "Start", "#0EA5E9"),
        }
        text, dot_color, btn_text, btn_bg = styles.get(state, styles["idle"])

        def _apply() -> None:
            self._label.config(text=text)
            self._dot.itemconfig(self._dot_id, fill=dot_color)
            self._toggle_btn.config(text=btn_text, bg=btn_bg)

        self.root.after(0, _apply)

    def _handle_toggle(self) -> None:
        self._listening = not self._listening
        self.set_state("listening" if self._listening else "idle")
        if self._on_toggle_listen is not None:
            threading.Thread(target=self._on_toggle_listen, args=(self._listening,), daemon=True).start()

    def _open_logs(self) -> None:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if not LOG_FILE.exists():
            LOG_FILE.write_text("DeskPilot log initialized.\n", encoding="utf-8")
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(LOG_FILE))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(LOG_FILE)])
        except Exception as exc:
            self._logger.warning("open_logs_failed=%s", exc)

    def _open_settings(self) -> None:
        if self._on_open_settings is not None:
            threading.Thread(target=self._on_open_settings, daemon=True).start()

    def _handle_quit(self) -> None:
        if self._on_quit is not None:
            self._on_quit()
        self.root.destroy()

    def run(self) -> int:
        self.root.mainloop()
        return 0


def launch_pill_app(
    start_fn: Callable[[], None],
    stop_fn: Callable[[], None],
    settings_fn: Callable[[], None] | None = None,
    *,
    auto_start: bool = False,
) -> int:
    """Run the DeskPilot floating pill connected to background engine/voice start & stop callbacks."""

    def _toggle(active: bool) -> None:
        if active:
            start_fn()
        else:
            stop_fn()

    pill = FloatingPillUI(on_toggle_listen=_toggle, on_open_settings=settings_fn, on_quit=stop_fn)
    if auto_start:
        pill.root.after(150, pill._handle_toggle)
    return pill.run()
