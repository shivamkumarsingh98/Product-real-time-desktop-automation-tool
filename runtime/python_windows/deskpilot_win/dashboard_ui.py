"""Modern light two-pane desktop UI for PilotOS with rounded controls, icon launcher, and in-app Billing."""

from __future__ import annotations

import os
import subprocess
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk
from typing import Callable

from .app_logging import LOG_FILE
from .updater import CURRENT_VERSION
from .vault import load_config, retrieve_api_key, save_config, store_api_key

PROVIDER_OPTIONS: list[tuple[str, str, str, str]] = [
    ("Groq — GPT-OSS 120B (Recommended)", "openai-compatible:openai/gpt-oss-120b", "https://api.groq.com/openai/v1", "groq"),
    ("Groq — GPT-OSS 20B (Faster)", "openai-compatible:openai/gpt-oss-20b", "https://api.groq.com/openai/v1", "groq"),
    ("Gemini — 2.5 Flash", "gemini:gemini-2.5-flash", "", "gemini"),
    ("Offline Demo (No API Key)", "demo:scripted", "", ""),
]

BILLING_URLS: dict[str, str] = {
    "groq": "https://console.groq.com/settings/billing",
    "gemini": "https://aistudio.google.com/app/billing",
}

SIDEBAR_BG = "#F6F7F9"
SIDEBAR_ACTIVE = "#ECEEF2"
CANVAS_BG = "#FFFFFF"
CARD_BG = "#FAFAFB"
BORDER_SUBTLE = "#E5E7EB"
TEXT_PRIMARY = "#0F172A"
TEXT_SECONDARY = "#475569"
TEXT_MUTED = "#64748B"
ACCENT = "#4F46E5"
ACCENT_HOVER = "#4338CA"
STATUS_OK = "#10B981"
STATUS_OK_BG = "#ECFDF5"
STATUS_WARN = "#F59E0B"
DARK = "#0F172A"
DARK_HOVER = "#1E293B"


def mask_api_key(key: str) -> str:
    """Display a safely masked preview of an API key (never exposes the full secret)."""
    clean = key.strip()
    if not clean:
        return "Not configured"
    if len(clean) <= 10:
        return "••••••••"
    return f"{clean[:4]}••••••••{clean[-4:]}"


def _draw_round_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float, r: float, **kwargs: object) -> int:
    """Draw a smooth rounded rectangle polygon on a Tkinter Canvas."""
    points = [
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
    return canvas.create_polygon(points, smooth=True, **kwargs)  # type: ignore[arg-type]


class _PillButton(tk.Canvas):
    """Smooth rounded button widget with hover state (replaces blocky default tk.Button)."""

    def __init__(
        self,
        parent: tk.Widget,
        *,
        text: str,
        command: Callable[[], None],
        width: int = 136,
        height: int = 38,
        bg: str = ACCENT,
        hover_bg: str = ACCENT_HOVER,
        fg: str = "#FFFFFF",
        border: str = "",
        parent_bg: str = CANVAS_BG,
        radius: int = 12,
        font: tuple[str, int, str] = ("Segoe UI", 9, "bold"),
    ) -> None:
        super().__init__(parent, width=width, height=height, bg=parent_bg, highlightthickness=0, cursor="hand2")
        self._command = command
        self._bg = bg
        self._hover_bg = hover_bg
        self._rect = _draw_round_rect(
            self,
            1,
            1,
            width - 1,
            height - 1,
            radius,
            fill=bg,
            outline=border or bg,
            width=1,
        )
        self.create_text(width / 2, height / 2, text=text, fill=fg, font=font)
        self.bind("<Enter>", lambda _e: self.itemconfig(self._rect, fill=self._hover_bg))
        self.bind("<Leave>", lambda _e: self.itemconfig(self._rect, fill=self._bg))
        self.bind("<Button-1>", lambda _e: self._command())


class DashboardUI:
    """Minimal modern two-pane desktop window with Home, API & Models, and in-app Billing."""

    def __init__(self, *, on_start_voice: Callable[[], None] | None = None) -> None:
        self._on_start_voice = on_start_voice
        self._cfg = load_config()
        self._active_page = "home"

        self.root = tk.Tk()
        self.root.title("PilotOS")
        win_w, win_h = 900, 580
        self.root.geometry(f"{win_w}x{win_h}")
        self.root.minsize(780, 500)
        self.root.configure(bg=CANVAS_BG)

        self.root.update_idletasks()
        x = (self.root.winfo_screenwidth() - win_w) // 2
        y = (self.root.winfo_screenheight() - win_h) // 2
        self.root.geometry(f"{win_w}x{win_h}+{max(0, x)}+{max(0, y)}")

        # Clean flat white combobox styling (removes gray 3D look)
        style = ttk.Style(self.root)
        try:
            style.theme_use("default")
        except tk.TclError:
            pass
        style.configure(
            "Modern.TCombobox",
            fieldbackground="#FFFFFF",
            background="#FFFFFF",
            foreground=TEXT_PRIMARY,
            bordercolor=BORDER_SUBTLE,
            arrowcolor=TEXT_SECONDARY,
            lightcolor="#FFFFFF",
            darkcolor="#FFFFFF",
            padding=(10, 8),
        )
        style.map(
            "Modern.TCombobox",
            fieldbackground=[("readonly", "#FFFFFF"), ("active", "#FFFFFF")],
            selectbackground=[("readonly", "#FFFFFF")],
            selectforeground=[("readonly", TEXT_PRIMARY)],
            bordercolor=[("focus", ACCENT), ("active", "#CBD5E1")],
        )

        self._sidebar = tk.Frame(self.root, bg=SIDEBAR_BG, width=228)
        self._sidebar.pack(side="left", fill="y")
        self._sidebar.pack_propagate(False)

        tk.Frame(self.root, bg=BORDER_SUBTLE, width=1).pack(side="left", fill="y")

        self._main = tk.Frame(self.root, bg=CANVAS_BG)
        self._main.pack(side="left", fill="both", expand=True)

        self._provider_var = tk.StringVar()
        self._stt_var = tk.StringVar()
        self._key_entry: tk.Entry | None = None
        self._key_status_lbl: tk.Label | None = None
        self._log_text: tk.Text | None = None
        self._log_meta_lbl: tk.Label | None = None
        self._log_latest_only = tk.BooleanVar(value=True)
        self._log_after_id: str | None = None
        self._nav_buttons: dict[str, tk.Button] = {}

        self._init_vars()
        self._build_sidebar()
        self._show_page("home")

    def _init_vars(self) -> None:
        current_spec = str(self._cfg.get("provider") or PROVIDER_OPTIONS[0][1])
        labels = [p[0] for p in PROVIDER_OPTIONS]
        default_idx = next((i for i, p in enumerate(PROVIDER_OPTIONS) if p[1] == current_spec), 0)
        self._provider_var.set(labels[default_idx])

        stt_cur = str(self._cfg.get("stt_backend") or "groq-whisper")
        self._stt_var.set(
            "Offline Local Whisper (base/small)"
            if stt_cur == "faster-whisper"
            else "Groq Whisper Turbo (~0.3s, Hindi/English)"
        )

    def _build_sidebar(self) -> None:
        brand_row = tk.Frame(self._sidebar, bg=SIDEBAR_BG)
        brand_row.pack(fill="x", padx=20, pady=(22, 22))

        badge = tk.Canvas(brand_row, width=32, height=32, bg=SIDEBAR_BG, highlightthickness=0)
        _draw_round_rect(badge, 1, 1, 31, 31, 10, fill="#F94B25", outline="")
        badge.create_polygon(9, 9, 23, 14, 17, 17, 14, 24, fill="#FFFFFF", outline="#FFFFFF", width=1, joinstyle="round")
        badge.pack(side="left", padx=(0, 10))

        tk.Label(brand_row, text="PilotOS", bg=SIDEBAR_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 14, "bold")).pack(
            side="left"
        )

        # Primary nav
        for key, label in (
            ("home", "⌂   Home"),
            ("settings", "⚙   API & Models"),
            ("billing", "◈   Billing & Usage"),
        ):
            btn = tk.Button(
                self._sidebar,
                text=label,
                anchor="w",
                command=lambda k=key: self._show_page(k),
                bg=SIDEBAR_BG,
                fg=TEXT_PRIMARY,
                activebackground=SIDEBAR_ACTIVE,
                activeforeground=TEXT_PRIMARY,
                relief="flat",
                borderwidth=0,
                font=("Segoe UI", 10),
                padx=14,
                pady=9,
                cursor="hand2",
            )
            btn.pack(fill="x", padx=12, pady=2)
            self._nav_buttons[key] = btn

        tk.Frame(self._sidebar, bg=BORDER_SUBTLE, height=1).pack(fill="x", padx=18, pady=14)

        logs_btn = tk.Button(
            self._sidebar,
            text="☰   View Logs",
            anchor="w",
            command=lambda: self._show_page("logs"),
            bg=SIDEBAR_BG,
            fg=TEXT_MUTED,
            activebackground=SIDEBAR_ACTIVE,
            activeforeground=TEXT_PRIMARY,
            relief="flat",
            borderwidth=0,
            font=("Segoe UI", 9),
            padx=14,
            pady=7,
            cursor="hand2",
        )
        logs_btn.pack(fill="x", padx=12, pady=1)
        self._nav_buttons["logs"] = logs_btn

        # Bottom compact status + circular launcher icon (replaces boxy "Open Floating Pill" button)
        bottom = tk.Frame(self._sidebar, bg=SIDEBAR_BG)
        bottom.pack(side="bottom", fill="x", padx=18, pady=18)

        footer_row = tk.Frame(bottom, bg=SIDEBAR_BG)
        footer_row.pack(fill="x")

        status_col = tk.Frame(footer_row, bg=SIDEBAR_BG)
        status_col.pack(side="left", fill="y", pady=6)

        status_line = tk.Frame(status_col, bg=SIDEBAR_BG)
        status_line.pack(anchor="w")
        self._sidebar_dot = tk.Canvas(status_line, width=10, height=10, bg=SIDEBAR_BG, highlightthickness=0)
        self._sidebar_dot_id = self._sidebar_dot.create_oval(1, 1, 9, 9, fill=STATUS_WARN, outline="")
        self._sidebar_dot.pack(side="left", padx=(0, 6))
        self._sidebar_status_lbl = tk.Label(status_line, text="", bg=SIDEBAR_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold"))
        self._sidebar_status_lbl.pack(side="left")

        tk.Label(status_col, text="Test User · Unlimited", bg=SIDEBAR_BG, fg=TEXT_MUTED, font=("Segoe UI", 8)).pack(
            anchor="w", pady=(2, 0)
        )

        # Sleek circular floating-pill launch icon button
        icon_btn = tk.Canvas(footer_row, width=42, height=42, bg=SIDEBAR_BG, highlightthickness=0, cursor="hand2")
        circle = icon_btn.create_oval(2, 2, 40, 40, fill=DARK, outline="")
        icon_btn.create_polygon(16, 13, 16, 29, 29, 21, fill="#FFFFFF", outline="")
        icon_btn.bind("<Enter>", lambda _e: icon_btn.itemconfig(circle, fill=ACCENT))
        icon_btn.bind("<Leave>", lambda _e: icon_btn.itemconfig(circle, fill=DARK))
        icon_btn.bind("<Button-1>", lambda _e: self._start_and_hide())
        icon_btn.pack(side="right")

        self._refresh_sidebar_status()

    def _clear_main(self) -> None:
        if self._log_after_id is not None:
            try:
                self.root.after_cancel(self._log_after_id)
            except Exception:
                pass
            self._log_after_id = None
        for child in self._main.winfo_children():
            child.destroy()
        self._key_entry = None
        self._key_status_lbl = None
        self._log_text = None
        self._log_meta_lbl = None

    def _show_page(self, page: str) -> None:
        self._active_page = page
        for key, btn in self._nav_buttons.items():
            is_active = key == page
            btn.configure(
                bg=SIDEBAR_ACTIVE if is_active else SIDEBAR_BG,
                fg=TEXT_PRIMARY if is_active else (TEXT_MUTED if key == "logs" else TEXT_SECONDARY),
                font=("Segoe UI", 10 if key != "logs" else 9, "bold" if is_active else "normal"),
            )
        self._clear_main()
        if page == "settings":
            self._render_settings_page()
        elif page == "billing":
            self._render_billing_page()
        elif page == "logs":
            self._render_logs_page()
        else:
            self._render_home_page()

    def _render_home_page(self) -> None:
        top = tk.Frame(self._main, bg=CANVAS_BG)
        top.pack(fill="x", padx=32, pady=(20, 0))
        tk.Label(top, text="PilotOS Desktop · Windows", bg=CANVAS_BG, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(
            side="left"
        )

        center = tk.Frame(self._main, bg=CANVAS_BG)
        center.place(relx=0.5, rely=0.47, anchor="center")

        tk.Label(center, text="Ready when you are.", bg=CANVAS_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 28, "bold")).pack(
            pady=(0, 24)
        )

        # Rounded modern command bar
        bar_canvas = tk.Canvas(center, width=520, height=62, bg=CANVAS_BG, highlightthickness=0)
        _draw_round_rect(bar_canvas, 2, 2, 518, 60, 20, fill=CARD_BG, outline=BORDER_SUBTLE, width=1)
        bar_canvas.create_text(
            24,
            31,
            anchor="w",
            text="Speak a command — PilotOS runs quietly in the background",
            fill=TEXT_MUTED,
            font=("Segoe UI", 10),
        )
        bar_canvas.pack()

        start_btn = _PillButton(
            bar_canvas,
            text="▶  Start Voice",
            command=self._start_and_hide,
            width=128,
            height=40,
            bg=ACCENT,
            hover_bg=ACCENT_HOVER,
            parent_bg=CARD_BG,
            radius=14,
        )
        bar_canvas.create_window(444, 31, window=start_btn)

        # Rounded quick-hint chips
        chips = tk.Frame(center, bg=CANVAS_BG)
        chips.pack(pady=(20, 0))
        for hint in ('"Open Excel"', '"Play music on YouTube"', '"Take photo"'):
            c = tk.Canvas(chips, width=len(hint) * 7 + 26, height=30, bg=CANVAS_BG, highlightthickness=0)
            _draw_round_rect(c, 1, 1, len(hint) * 7 + 25, 29, 12, fill=SIDEBAR_BG, outline=BORDER_SUBTLE, width=1)
            c.create_text((len(hint) * 7 + 26) / 2, 15, text=hint, fill=TEXT_SECONDARY, font=("Segoe UI", 8))
            c.pack(side="left", padx=5)

    def _render_settings_page(self) -> None:
        wrap = tk.Frame(self._main, bg=CANVAS_BG)
        wrap.pack(fill="both", expand=True, padx=48, pady=36)

        tk.Label(wrap, text="API & Models", bg=CANVAS_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 22, "bold")).pack(
            anchor="w"
        )
        tk.Label(
            wrap,
            text="Choose your AI model, voice engine, and update your API key.",
            bg=CANVAS_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
        ).pack(anchor="w", pady=(2, 22))

        card = tk.Frame(
            wrap,
            bg=CARD_BG,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=24,
            pady=22,
        )
        card.pack(fill="x")

        labels = [p[0] for p in PROVIDER_OPTIONS]
        tk.Label(card, text="AI Model (LLM)", bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold")).pack(
            anchor="w"
        )
        p_box = ttk.Combobox(
            card, textvariable=self._provider_var, values=labels, state="readonly", style="Modern.TCombobox"
        )
        p_box.pack(fill="x", pady=(6, 16))
        p_box.bind("<<ComboboxSelected>>", lambda _e: self._refresh_key_label())

        stt_options = [
            "Groq Whisper Turbo (~0.3s, Hindi/English)",
            "Offline Local Whisper (base/small)",
        ]
        tk.Label(card, text="Voice Recognition (STT)", bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold")).pack(
            anchor="w"
        )
        ttk.Combobox(
            card, textvariable=self._stt_var, values=stt_options, state="readonly", style="Modern.TCombobox"
        ).pack(fill="x", pady=(6, 16))

        tk.Label(card, text="API Key", bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self._key_status_lbl = tk.Label(card, text="", bg=CARD_BG, fg=STATUS_OK, font=("Consolas", 9))
        self._key_status_lbl.pack(anchor="w", pady=(2, 6))

        key_row = tk.Frame(card, bg=CARD_BG)
        key_row.pack(fill="x")
        entry_wrap = tk.Frame(key_row, bg="#FFFFFF", highlightbackground=BORDER_SUBTLE, highlightthickness=1)
        entry_wrap.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self._key_entry = tk.Entry(
            entry_wrap,
            show="•",
            bg="#FFFFFF",
            fg=TEXT_PRIMARY,
            relief="flat",
            borderwidth=0,
            font=("Consolas", 10),
        )
        self._key_entry.pack(fill="x", padx=10, ipady=8)

        _PillButton(
            key_row,
            text="Save Key",
            command=self._save_key,
            width=104,
            height=38,
            bg=DARK,
            hover_bg=DARK_HOVER,
            parent_bg=CARD_BG,
            radius=10,
        ).pack(side="right")

        action_row = tk.Frame(wrap, bg=CANVAS_BG)
        action_row.pack(fill="x", pady=(20, 0))
        _PillButton(
            action_row,
            text="✓  Save Settings",
            command=self._save_settings,
            width=150,
            height=40,
            bg=ACCENT,
            hover_bg=ACCENT_HOVER,
            parent_bg=CANVAS_BG,
            radius=12,
        ).pack(side="left")

        _PillButton(
            action_row,
            text="View Billing",
            command=lambda: self._show_page("billing"),
            width=120,
            height=40,
            bg=SIDEBAR_BG,
            hover_bg=SIDEBAR_ACTIVE,
            fg=TEXT_PRIMARY,
            border=BORDER_SUBTLE,
            parent_bg=CANVAS_BG,
            radius=12,
        ).pack(side="left", padx=(10, 0))

        tk.Label(
            wrap,
            text="🔒 Stored securely in Windows Credential Manager — never saved in plain text.",
            bg=CANVAS_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(16, 0))

        self._refresh_key_label()

    def _render_billing_page(self) -> None:
        wrap = tk.Frame(self._main, bg=CANVAS_BG)
        wrap.pack(fill="both", expand=True, padx=48, pady=36)

        tk.Label(wrap, text="Billing & Usage", bg=CANVAS_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 22, "bold")).pack(
            anchor="w"
        )
        tk.Label(
            wrap,
            text="Your current PilotOS access plan.",
            bg=CANVAS_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
        ).pack(anchor="w", pady=(2, 22))

        # Modern Plan Card
        card = tk.Frame(
            wrap,
            bg=CARD_BG,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=26,
            pady=24,
        )
        card.pack(fill="x")

        top_row = tk.Frame(card, bg=CARD_BG)
        top_row.pack(fill="x")

        tk.Label(top_row, text="Test User", bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 18, "bold")).pack(
            side="left"
        )

        # Active green badge
        badge = tk.Canvas(top_row, width=78, height=26, bg=CARD_BG, highlightthickness=0)
        _draw_round_rect(badge, 1, 1, 77, 25, 11, fill=STATUS_OK_BG, outline="#A7F3D0", width=1)
        badge.create_text(39, 13, text="● Active", fill="#059669", font=("Segoe UI", 8, "bold"))
        badge.pack(side="right")

        tk.Label(
            card,
            text="Unlimited Access",
            bg=CARD_BG,
            fg=ACCENT,
            font=("Segoe UI", 24, "bold"),
        ).pack(anchor="w", pady=(10, 14))

        tk.Frame(card, bg=BORDER_SUBTLE, height=1).pack(fill="x", pady=(0, 14))

        for label, value in (
            ("Plan", "Test User (Unlimited Access)"),
            ("Voice & AI Limits", "Unlimited"),
            ("PilotOS Fee", "$0.00 / month"),
        ):
            row = tk.Frame(card, bg=CARD_BG)
            row.pack(fill="x", pady=4)
            tk.Label(row, text=label, bg=CARD_BG, fg=TEXT_MUTED, font=("Segoe UI", 9)).pack(side="left")
            tk.Label(row, text=value, bg=CARD_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 9, "bold")).pack(side="right")

        btn_row = tk.Frame(wrap, bg=CANVAS_BG)
        btn_row.pack(fill="x", pady=(20, 0))
        _PillButton(
            btn_row,
            text="↗  Open Provider Billing",
            command=self._open_billing,
            width=185,
            height=40,
            bg=SIDEBAR_BG,
            hover_bg=SIDEBAR_ACTIVE,
            fg=TEXT_PRIMARY,
            border=BORDER_SUBTLE,
            parent_bg=CANVAS_BG,
            radius=12,
        ).pack(side="left")

    def _selected_provider(self) -> tuple[str, str, str, str]:
        chosen = self._provider_var.get()
        return next((p for p in PROVIDER_OPTIONS if p[0] == chosen), PROVIDER_OPTIONS[0])

    def _refresh_sidebar_status(self) -> None:
        _label, _spec, _base, key_name = self._selected_provider()
        has_key = (not key_name) or bool(retrieve_api_key(key_name))
        self._sidebar_dot.itemconfig(self._sidebar_dot_id, fill=STATUS_OK if has_key else STATUS_WARN)
        self._sidebar_status_lbl.config(text="API Ready" if has_key else "Add API Key")

    def _refresh_key_label(self) -> None:
        self._refresh_sidebar_status()
        if self._key_status_lbl is None:
            return
        _label, _spec, _base, key_name = self._selected_provider()
        if not key_name:
            self._key_status_lbl.config(text="No API key required (offline demo)", fg=TEXT_MUTED)
            return
        cur_key = retrieve_api_key(key_name)
        masked = mask_api_key(cur_key)
        self._key_status_lbl.config(text=f"{key_name.upper()}: {masked}", fg=STATUS_OK if cur_key else STATUS_WARN)

    def _save_key(self) -> None:
        _label, _spec, _base, key_name = self._selected_provider()
        if not key_name or self._key_entry is None:
            return
        raw = self._key_entry.get().strip()
        if not raw:
            messagebox.showwarning("PilotOS", "Paste an API key first.")
            return
        ok, detail = store_api_key(key_name, raw)
        if ok:
            self._key_entry.delete(0, "end")
            self._refresh_key_label()
            messagebox.showinfo("PilotOS", f"{key_name.upper()} API key saved securely.")
        else:
            os.environ["DESKPILOT_API_KEY"] = raw
            messagebox.showwarning("PilotOS", f"Credential Manager unavailable ({detail}). Set for current session only.")

    def _save_settings(self) -> None:
        _label, spec, base_url, _key_name = self._selected_provider()
        cfg = load_config()
        cfg["provider"] = spec
        cfg["base_url"] = base_url
        cfg["stt_backend"] = "faster-whisper" if self._stt_var.get().startswith("Offline") else "groq-whisper"
        save_config(cfg)
        self._refresh_key_label()
        messagebox.showinfo("PilotOS", "Settings saved.")

    def _open_billing(self) -> None:
        _label, _spec, _base, key_name = self._selected_provider()
        webbrowser.open(BILLING_URLS.get(key_name, BILLING_URLS["groq"]))

    def _render_logs_page(self) -> None:
        wrap = tk.Frame(self._main, bg=CANVAS_BG)
        wrap.pack(fill="both", expand=True, padx=32, pady=24)

        header = tk.Frame(wrap, bg=CANVAS_BG)
        header.pack(fill="x")
        tk.Label(header, text="Activity Logs", bg=CANVAS_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 20, "bold")).pack(
            side="left"
        )
        tk.Label(
            header,
            text=f"v{CURRENT_VERSION}",
            bg=CANVAS_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=(10, 0), pady=(6, 0))

        self._log_meta_lbl = tk.Label(
            wrap,
            text="Live view of PilotOS voice, mic calibration, and error events.",
            bg=CANVAS_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        )
        self._log_meta_lbl.pack(anchor="w", pady=(2, 12))

        toolbar = tk.Frame(wrap, bg=CANVAS_BG)
        toolbar.pack(fill="x", pady=(0, 10))
        tk.Checkbutton(
            toolbar,
            text="Latest session only",
            variable=self._log_latest_only,
            command=self._refresh_logs_view,
            bg=CANVAS_BG,
            fg=TEXT_SECONDARY,
            activebackground=CANVAS_BG,
            selectcolor=CARD_BG,
            font=("Segoe UI", 9),
        ).pack(side="left")

        for txt, cmd, bg_c, hover_c, fg_c, border_c in (
            ("Open File", self._open_logs_external, SIDEBAR_BG, SIDEBAR_ACTIVE, TEXT_PRIMARY, BORDER_SUBTLE),
            ("Clear", self._clear_logs_file, SIDEBAR_BG, "#FEE2E2", "#B91C1C", BORDER_SUBTLE),
            ("Copy", self._copy_logs_view, SIDEBAR_BG, SIDEBAR_ACTIVE, TEXT_PRIMARY, BORDER_SUBTLE),
            ("↻ Refresh", self._refresh_logs_view, DARK, DARK_HOVER, "#FFFFFF", None),
        ):
            _PillButton(
                toolbar,
                text=txt,
                command=cmd,
                width=88,
                height=32,
                bg=bg_c,
                hover_bg=hover_c,
                fg=fg_c,
                border=border_c,
                parent_bg=CANVAS_BG,
                radius=9,
                font=("Segoe UI", 8, "bold"),
            ).pack(side="right", padx=(6, 0))

        viewer_wrap = tk.Frame(
            wrap,
            bg="#0F172A",
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
        )
        viewer_wrap.pack(fill="both", expand=True)

        scroll = tk.Scrollbar(viewer_wrap)
        scroll.pack(side="right", fill="y")

        txt_widget = tk.Text(
            viewer_wrap,
            bg="#0F172A",
            fg="#CBD5E1",
            insertbackground="#FFFFFF",
            font=("Consolas", 9),
            relief="flat",
            wrap="word",
            padx=12,
            pady=10,
            yscrollcommand=scroll.set,
            state="disabled",
        )
        txt_widget.pack(fill="both", expand=True)
        scroll.config(command=txt_widget.yview)

        txt_widget.tag_config("ok", foreground="#34D399")
        txt_widget.tag_config("warn", foreground="#FBBF24")
        txt_widget.tag_config("err", foreground="#F87171")
        txt_widget.tag_config("info", foreground="#94A3B8")
        txt_widget.tag_config("accent", foreground="#A78BFA")

        self._log_text = txt_widget
        self._refresh_logs_view()
        self._schedule_log_poll()

    def _schedule_log_poll(self) -> None:
        if self._active_page != "logs" or self._log_text is None:
            return
        self._log_after_id = self.root.after(2000, self._poll_logs)

    def _poll_logs(self) -> None:
        self._refresh_logs_view()
        self._schedule_log_poll()

    def _read_display_log_lines(self) -> list[str]:
        if not LOG_FILE.exists():
            return ["No logs yet. Click Start Voice to begin."]
        raw = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        if not raw:
            return ["Log file is empty."]
        if self._log_latest_only.get():
            start_idx = 0
            for i in range(len(raw) - 1, -1, -1):
                line = raw[i]
                if "INFO session_start " in line or "INFO cmd_run " in line:
                    start_idx = i
                    break
            return raw[start_idx:][-200:]
        return raw[-250:]

    def _refresh_logs_view(self) -> None:
        if self._log_text is None:
            return
        lines = self._read_display_log_lines()
        at_bottom = self._log_text.yview()[1] >= 0.98
        self._log_text.config(state="normal")
        self._log_text.delete("1.0", "end")
        for line in lines:
            low = line.lower()
            if any(k in low for k in ("error", "traceback", "winerror", "oserror", "exception", "crash")):
                tag = "err"
            elif any(k in low for k in ("warning", "vad_idle", "filtered", "port_reassigned", "already running", "blocked")):
                tag = "warn"
            elif any(k in low for k in ("session_start", "mic_calibrated", "listening on ws://")):
                tag = "accent"
            elif any(k in low for k in ("heard=", "status=ok", "direct_tool=", "action_exec=")):
                tag = "ok"
            else:
                tag = "info"
            self._log_text.insert("end", line + "\n", tag)
        self._log_text.config(state="disabled")
        if at_bottom:
            self._log_text.see("end")
        if self._log_meta_lbl is not None:
            scope = "latest session" if self._log_latest_only.get() else "recent history"
            self._log_meta_lbl.config(text=f"Showing {len(lines)} lines ({scope}) · {LOG_FILE}")

    def _copy_logs_view(self) -> None:
        lines = self._read_display_log_lines()
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(lines[-80:]))
            if self._log_meta_lbl is not None:
                self._log_meta_lbl.config(text="Copied latest logs to clipboard.")
        except Exception:
            pass

    def _clear_logs_file(self) -> None:
        try:
            LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
            LOG_FILE.write_text("", encoding="utf-8")
        except Exception:
            pass
        self._refresh_logs_view()

    def _open_logs_external(self) -> None:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if not LOG_FILE.exists():
            LOG_FILE.write_text("PilotOS log initialized.\n", encoding="utf-8")
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(LOG_FILE))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(LOG_FILE)])
        except Exception:
            pass

    def _open_logs(self) -> None:
        self._show_page("logs")

    def _start_and_hide(self) -> None:
        _label, spec, base_url, _key_name = self._selected_provider()
        cfg = load_config()
        cfg["provider"] = spec
        cfg["base_url"] = base_url
        cfg["stt_backend"] = "faster-whisper" if self._stt_var.get().startswith("Offline") else "groq-whisper"
        save_config(cfg)
        self.root.destroy()
        if self._on_start_voice is not None:
            self._on_start_voice()

    def run(self) -> int:
        self.root.mainloop()
        return 0
