"""Modern floating top-center PilotOS companion pill with anti-aliased glossy icon and live bubble."""

from __future__ import annotations

import os
import subprocess
import threading
import tkinter as tk
from typing import Callable

from .app_logging import LOG_FILE, get_app_logger

TRANSPARENT_KEY = "#010203"
BUBBLE_BG = "#0F172A"
BUBBLE_TEXT = "#F8FAFC"
PILL_BG = "#FFFFFF"
PILL_BORDER = "#E2E8F0"

STATE_COLORS: dict[str, tuple[int, int, int]] = {
    "idle": (249, 75, 37),       # PilotOS coral-red
    "listening": (16, 185, 129), # Emerald
    "thinking": (99, 102, 241),  # Indigo
    "working": (79, 70, 229),    # Deep violet-indigo
    "error": (239, 68, 68),      # Red
}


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


def _render_glossy_icon(rgb: tuple[int, int, int], size: int = 56, *, halo: bool = False) -> object | None:
    """Render a smooth 4x-supersampled glossy rounded-squircle cursor icon using Pillow."""
    try:
        from PIL import Image, ImageDraw, ImageTk  # type: ignore[import-not-found]
    except ImportError:
        return None

    scale = 4
    s = size * scale
    pad = 10 * scale
    canvas = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    if halo:
        halo_pad = 3 * scale
        draw.rounded_rectangle(
            (halo_pad, halo_pad, s - halo_pad, s - halo_pad),
            radius=18 * scale,
            fill=(rgb[0], rgb[1], rgb[2], 78),
        )

    # Outer soft white rim + main squircle
    draw.rounded_rectangle(
        (pad - 2 * scale, pad - 2 * scale, s - pad + 2 * scale, s - pad + 2 * scale),
        radius=15 * scale,
        fill=(255, 255, 255, 235),
    )
    draw.rounded_rectangle(
        (pad, pad, s - pad, s - pad),
        radius=13 * scale,
        fill=(rgb[0], rgb[1], rgb[2], 255),
    )

    # Subtle real-alpha top glass highlight
    gloss = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    gd = ImageDraw.Draw(gloss)
    gd.ellipse(
        (pad + 3 * scale, pad + 1 * scale, s - pad - 3 * scale, pad + 17 * scale),
        fill=(255, 255, 255, 72),
    )
    # Clip gloss to the squircle bounds
    mask = Image.new("L", (s, s), 0)
    md = ImageDraw.Draw(mask)
    md.rounded_rectangle((pad, pad, s - pad, s - pad), radius=13 * scale, fill=255)
    canvas = Image.alpha_composite(canvas, Image.composite(gloss, Image.new("RGBA", (s, s), (0, 0, 0, 0)), mask))

    # Crisp centered white cursor arrow
    d2 = ImageDraw.Draw(canvas)
    inner = s - 2 * pad
    def _pt(fx: float, fy: float) -> tuple[float, float]:
        return (pad + fx * inner, pad + fy * inner)

    d2.polygon([_pt(0.24, 0.24), _pt(0.79, 0.43), _pt(0.55, 0.54), _pt(0.45, 0.80)], fill=(255, 255, 255, 255))

    final = canvas.resize((size, size), Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(final)


class FloatingPillUI:
    """Floating glossy PilotOS cursor badge + clean status capsule + live caption bubble."""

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

        w, h = 420, 158
        sw = self.root.winfo_screenwidth()
        x = max(0, (sw - w) // 2)
        self.root.geometry(f"{w}x{h}+{x}+12")

        self._canvas = tk.Canvas(self.root, width=w, height=h, bg=TRANSPARENT_KEY, highlightthickness=0)
        self._canvas.pack(fill="both", expand=True)

        # Pre-render anti-aliased icons (normal + pulsing halo)
        self._icon_imgs: dict[tuple[str, bool], object] = {}
        for st_name, rgb in STATE_COLORS.items():
            normal = _render_glossy_icon(rgb, size=62, halo=False)
            pulse = _render_glossy_icon(rgb, size=62, halo=True)
            if normal is not None:
                self._icon_imgs[(st_name, False)] = normal
            if pulse is not None:
                self._icon_imgs[(st_name, True)] = pulse

        cx = w // 2
        if ("idle", False) in self._icon_imgs:
            self._icon_item = self._canvas.create_image(cx, 35, image=self._icon_imgs[("idle", False)])  # type: ignore[arg-type]
            self._fallback_rect: int | None = None
        else:
            self._fallback_rect = _round_rect(self._canvas, cx - 22, 12, cx + 22, 56, 14, fill="#F94B25", outline="#FFFFFF", width=2)
            self._canvas.create_polygon(cx - 9, 23, cx + 10, 30, cx + 2, 34, cx - 1, 45, fill="#FFFFFF")
            self._icon_item = None

        # Compact clean white status capsule right below badge
        self._pill_rect = _round_rect(
            self._canvas, cx - 80, 68, cx + 80, 100, 16, fill=PILL_BG, outline=PILL_BORDER, width=1.5
        )
        self._state_text = self._canvas.create_text(
            cx - 22, 84, text="Idle", fill="#0F172A", font=("Segoe UI", 9, "bold")
        )
        self._toggle_circle = self._canvas.create_oval(cx + 22, 73, cx + 44, 95, fill="#0F172A", outline="")
        self._toggle_icon = self._canvas.create_polygon(cx + 30, 79, cx + 30, 89, cx + 39, 84, fill="#FFFFFF")
        self._canvas.create_text(cx + 56, 84, text="⚙", fill="#475569", font=("Segoe UI", 10))
        self._canvas.create_text(cx + 70, 84, text="✕", fill="#94A3B8", font=("Segoe UI", 8, "bold"))

        # Dark live response caption bubble
        self._bubble_rect = _round_rect(
            self._canvas, cx - 135, 112, cx + 135, 146, 17, fill=BUBBLE_BG, outline="", state="hidden"
        )
        self._bubble_text = self._canvas.create_text(
            cx, 129, text="", fill=BUBBLE_TEXT, font=("Segoe UI", 10), width=340, state="hidden"
        )

        self._canvas.bind("<Button-1>", self._on_click)
        self._canvas.bind("<B1-Motion>", self._do_drag)
        self._animate_pulse()

    def _on_click(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        self._drag_x = event.x
        self._drag_y = event.y
        cx = 210
        if (cx + 20) <= event.x <= (cx + 46) and 71 <= event.y <= 97:
            self._handle_toggle()
            return
        if (cx + 48) <= event.x <= (cx + 63) and 71 <= event.y <= 97:
            if self._on_open_settings is not None:
                threading.Thread(target=self._on_open_settings, daemon=True).start()
            return
        if (cx + 64) <= event.x <= (cx + 80) and 71 <= event.y <= 97:
            self._handle_quit()
            return

    def _do_drag(self, event: tk.Event) -> None:  # type: ignore[type-arg]
        nx = self.root.winfo_x() + (event.x - self._drag_x)
        ny = self.root.winfo_y() + (event.y - self._drag_y)
        self.root.geometry(f"+{nx}+{ny}")

    def _animate_pulse(self) -> None:
        self._pulse_phase = (self._pulse_phase + 1) % 10
        if self._icon_item is not None:
            show_halo = self._state in {"listening", "thinking", "working"} and self._pulse_phase < 5
            key = (self._state, show_halo)
            img = self._icon_imgs.get(key) or self._icon_imgs.get(("idle", False))
            if img is not None:
                self._canvas.itemconfig(self._icon_item, image=img)  # type: ignore[arg-type]
        self.root.after(260, self._animate_pulse)

    def set_state(self, state: str) -> None:
        """Thread-safe pill state update: idle | listening | thinking | working | error."""
        self._state = state if state in STATE_COLORS else "idle"
        labels = {
            "idle": ("Idle", False),
            "listening": ("Listening", True),
            "thinking": ("Thinking", True),
            "working": ("Working", True),
            "error": ("Error", False),
        }
        label, is_active = labels[self._state]

        def _apply() -> None:
            self._canvas.itemconfig(self._state_text, text=label)
            if self._icon_item is not None:
                img = self._icon_imgs.get((self._state, is_active))
                if img is not None:
                    self._canvas.itemconfig(self._icon_item, image=img)  # type: ignore[arg-type]
            elif self._fallback_rect is not None:
                rgb = STATE_COLORS[self._state]
                self._canvas.itemconfig(self._fallback_rect, fill=f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}")
            cx = 210
            if is_active:
                self._canvas.coords(self._toggle_icon, cx + 29, 80, cx + 37, 80, cx + 37, 88, cx + 29, 88)
            else:
                self._canvas.coords(self._toggle_icon, cx + 30, 79, cx + 30, 89, cx + 39, 84)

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
            self._canvas.delete(self._bubble_rect)
            self._bubble_rect = _round_rect(
                self._canvas, cx - half_w, 112, cx + half_w, 146, 17, fill=BUBBLE_BG, outline=""
            )
            self._canvas.tag_lower(self._bubble_rect, self._bubble_text)
            self._canvas.itemconfig(self._bubble_text, text=clean, state="normal")

        self.root.after(0, _apply)

    def _handle_toggle(self) -> None:
        self._listening = not self._listening
        self.set_state("listening" if self._listening else "idle")
        self.show_message("Listening — speak now" if self._listening else "")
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
