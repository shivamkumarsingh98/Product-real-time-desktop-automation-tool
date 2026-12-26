"""Modern floating top-center PilotOS companion pill with animated badge and live response bubble."""

from __future__ import annotations

import os
import subprocess
import threading
import tkinter as tk
from typing import Callable

from .app_logging import LOG_FILE, get_app_logger

# Transparent chroma-key color supported natively on Windows Tkinter windows
TRANSPARENT_KEY = "#010203"
ACCENT_MAIN = "#F94B25"
ACCENT_RING = "#FDBA74"
ACCENT_GLOSS = "#FF7A59"
ACCENT_LISTEN = "#10B981"
ACCENT_WORK = "#6366F1"
ACCENT_ERR = "#EF4444"
PILL_BG = "#FFFFFF"
PILL_BORDER = "#E2E8F0"
BUBBLE_BG = "#0F172A"
BUBBLE_TEXT = "#F8FAFC"


def _round_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, r: float, **kwargs: object) -> int:
    pts = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(pts, smooth=True, **kwargs)  # type: ignore[arg-type]


class FloatingPillUI:
    """Floating PilotOS orb + rounded status capsule + live dark response caption bubble."""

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
        self._state = "idle"
        self._pulse_phase = 0
        self._drag_x = 0
        self._drag_y = 0
        self._logger = get_app_logger()

        self.root = tk.Tk()
        self.root.title("PilotOS")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=TRANSPARENT_KEY)
        try:
            self.root.wm_attributes("-transparentcolor", TRANSPARENT_KEY)
        except tk.TclError:
            pass

        w, h = 420, 152
        sw = self.root.winfo_screenwidth()
        x = max(0, (sw - w) // 2)
        self.root.geometry(f"{w}x{h}+{x}+12")

        self._canvas = tk.Canvas(self.root, width=w, height=h, bg=TRANSPARENT_KEY, highlightthickness=0)
        self._canvas.pack(fill="both", expand=True)

        cx = w // 2
        # 1. Modern glossy PilotOS rounded-squircle badge with tilted white cursor arrow
        self._halo_id = _round_rect(
            self._canvas, cx - 29, 5, cx + 29, 63, 18, fill=ACCENT_RING, outline="", state="hidden"
        )
        self._orb_id = _round_rect(
            self._canvas, cx - 23, 11, cx + 23, 57, 15, fill=ACCENT_MAIN, outline="#FFFFFF", width=2
        )
        # Subtle top glass sheen highlight
        self._gloss_id = self._canvas.create_oval(
            cx - 16, 15, cx + 12, 28, fill=ACCENT_GLOSS, outline="", stipple="gray50"
        )
        # Crisp white cursor/pointer arrow (matches user's symbol)
        self._orb_glyph = self._canvas.create_polygon(
            cx - 10, 23,
            cx + 11, 30,
            cx + 2, 34,
            cx - 1, 45,
            fill="#FFFFFF",
            outline="#FFFFFF",
            width=1,
            joinstyle="round",
        )

        # 2. Compact frosted-light status capsule right under orb
        self._pill_rect = _round_rect(
            self._canvas, cx - 78, 60, cx + 78, 92, 16, fill=PILL_BG, outline=PILL_BORDER, width=1.5
        )
        self._state_text = self._canvas.create_text(
            cx - 22, 76, text="Idle", fill="#0F172A", font=("Segoe UI", 9, "bold")
        )
        # Circular Stop/Start toggle button inside capsule
        self._toggle_circle = self._canvas.create_oval(cx + 22, 65, cx + 44, 87, fill="#0F172A", outline="")
        self._toggle_icon = self._canvas.create_polygon(cx + 30, 71, cx + 30, 81, cx + 39, 76, fill="#FFFFFF")

        # Small settings & close dots right beside capsule
        self._gear_btn = self._canvas.create_text(
            cx + 56, 76, text="⚙", fill="#475569", font=("Segoe UI", 10), tags="gear"
        )
        self._close_btn = self._canvas.create_text(
            cx + 70, 76, text="✕", fill="#94A3B8", font=("Segoe UI", 8, "bold"), tags="close"
        )

        # 3. Live response caption bubble (hidden until message arrives)
        self._bubble_rect = _round_rect(
            self._canvas, cx - 140, 106, cx + 140, 140, 17, fill=BUBBLE_BG, outline="", state="hidden"
        )
        self._bubble_text = self._canvas.create_text(
            cx, 123, text="", fill=BUBBLE_TEXT, font=("Segoe UI", 10), width=340, state="hidden"
        )

        # Interactions
        self._canvas.bind("<Button-1>", self._on_click)
        self._canvas.bind("<B1-Motion>", self._do_drag)
        self._animate_pulse()

    def _on_click(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        self._drag_x = event.x
        self._drag_y = event.y
        cx = 210
        # Toggle Start/Stop circle
        if (cx + 20) <= event.x <= (cx + 46) and 63 <= event.y <= 89:
            self._handle_toggle()
            return
        # Settings gear
        if (cx + 48) <= event.x <= (cx + 63) and 63 <= event.y <= 89:
            if self._on_open_settings is not None:
                threading.Thread(target=self._on_open_settings, daemon=True).start()
            return
        # Close button
        if (cx + 64) <= event.x <= (cx + 80) and 63 <= event.y <= 89:
            self._handle_quit()
            return

    def _do_drag(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        nx = self.root.winfo_x() + (event.x - self._drag_x)
        ny = self.root.winfo_y() + (event.y - self._drag_y)
        self.root.geometry(f"+{nx}+{ny}")

    def _animate_pulse(self) -> None:
        self._pulse_phase = (self._pulse_phase + 1) % 20
        cx = 210
        if self._state in {"listening", "thinking", "working"}:
            pad = 27 + (4 if self._pulse_phase < 10 else 0)
            self._canvas.delete(self._halo_id)
            halo_col = ACCENT_LISTEN if self._state == "listening" else (ACCENT_WORK if self._state == "working" else ACCENT_RING)
            self._halo_id = _round_rect(
                self._canvas, cx - pad, 34 - pad, cx + pad, 34 + pad, 19, fill=halo_col, outline=""
            )
            self._canvas.tag_lower(self._halo_id, self._orb_id)
        else:
            self._canvas.itemconfig(self._halo_id, state="hidden")
        self.root.after(180, self._animate_pulse)

    def set_state(self, state: str) -> None:
        """Thread-safe pill state update: idle | listening | thinking | working | error."""
        self._state = state
        styles = {
            "idle": ("Idle", ACCENT_MAIN, False),
            "listening": ("Listening", ACCENT_LISTEN, True),
            "thinking": ("Thinking", ACCENT_WORK, True),
            "working": ("Working", ACCENT_WORK, True),
            "error": ("Error", ACCENT_ERR, False),
        }
        label, orb_color, is_active = styles.get(state, styles["idle"])

        def _apply() -> None:
            self._canvas.itemconfig(self._state_text, text=label)
            self._canvas.itemconfig(self._orb_id, fill=orb_color)
            cx = 210
            if is_active:
                self._canvas.coords(self._toggle_icon, cx + 29, 72, cx + 37, 72, cx + 37, 80, cx + 29, 80)
            else:
                self._canvas.coords(self._toggle_icon, cx + 30, 71, cx + 30, 81, cx + 39, 76)

        self.root.after(0, _apply)

    def show_message(self, text: str) -> None:
        """Thread-safe dark response caption bubble directly under the pill."""
        clean = text.strip().replace("\n", " ")[:64]

        def _apply() -> None:
            if not clean:
                self._canvas.itemconfig(self._bubble_rect, state="hidden")
                self._canvas.itemconfig(self._bubble_text, state="hidden")
                return
            cx = 210
            half_w = max(72, min(195, int(len(clean) * 3.9) + 28))
            self._canvas.coords(
                self._bubble_rect,
                cx - half_w,
                106,
                cx + half_w,
                140,
            )
            # Re-draw rounded polygon cleanly for the new width
            self._canvas.delete(self._bubble_rect)
            self._bubble_rect = _round_rect(
                self._canvas, cx - half_w, 106, cx + half_w, 140, 17, fill=BUBBLE_BG, outline=""
            )
            self._canvas.tag_lower(self._bubble_rect, self._bubble_text)
            self._canvas.itemconfig(self._bubble_text, text=clean, state="normal")

        self.root.after(0, _apply)

    def _handle_toggle(self) -> None:
        self._listening = not self._listening
        self.set_state("listening" if self._listening else "idle")
        if self._listening:
            self.show_message("Yes, I can hear you")
        else:
            self.show_message("")
        if self._on_toggle_listen is not None:
            threading.Thread(target=self._on_toggle_listen, args=(self._listening,), daemon=True).start()

    def _open_logs(self) -> None:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if not LOG_FILE.exists():
            LOG_FILE.write_text("PilotOS log initialized.\n", encoding="utf-8")
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(LOG_FILE))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(LOG_FILE)])
        except Exception as exc:
            self._logger.warning("open_logs_failed=%s", exc)

    def _handle_quit(self) -> None:
        if self._on_quit is not None:
            self._on_quit()
        self.root.destroy()

    def run(self) -> int:
        self.root.mainloop()
        return 0


def launch_pill_app(
    start_fn: Callable[[Callable[[str], None], Callable[[str], None]], None] | Callable[[], None],
    stop_fn: Callable[[], None],
    settings_fn: Callable[[], None] | None = None,
    *,
    auto_start: bool = False,
) -> int:
    """Run the modern PilotOS floating pill wired to live state & response callbacks."""
    pill_ref: list[FloatingPillUI] = []

    def _on_state(st: str) -> None:
        if pill_ref:
            pill_ref[0].set_state(st)

    def _on_msg(msg: str) -> None:
        if pill_ref:
            pill_ref[0].show_message(msg)

    def _toggle(active: bool) -> None:
        if active:
            try:
                start_fn(_on_state, _on_msg)  # type: ignore[call-arg]
            except TypeError:
                start_fn()  # type: ignore[call-arg]
        else:
            stop_fn()

    pill = FloatingPillUI(on_toggle_listen=_toggle, on_open_settings=settings_fn, on_quit=stop_fn)
    pill_ref.append(pill)
    if auto_start:
        pill.root.after(150, pill._handle_toggle)
    return pill.run()
