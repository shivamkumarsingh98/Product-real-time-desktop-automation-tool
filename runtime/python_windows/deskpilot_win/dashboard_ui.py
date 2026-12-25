"""Modern light two-pane desktop UI for PilotOS / DeskPilot (clean sidebar + spacious main canvas)."""

from __future__ import annotations

import os
import subprocess
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk
from typing import Callable

from .app_logging import LOG_FILE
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

# Clean airy light palette
SIDEBAR_BG = "#F3F4F6"
SIDEBAR_ACTIVE = "#E5E7EB"
CANVAS_BG = "#FFFFFF"
BORDER_SUBTLE = "#E5E7EB"
TEXT_PRIMARY = "#0F172A"
TEXT_MUTED = "#64748B"
ACCENT = "#4F46E5"
ACCENT_HOVER = "#4338CA"
STATUS_OK = "#10B981"
STATUS_WARN = "#F59E0B"


def mask_api_key(key: str) -> str:
    """Display a safely masked preview of an API key (never exposes the full secret)."""
    clean = key.strip()
    if not clean:
        return "Not configured"
    if len(clean) <= 10:
        return "••••••••"
    return f"{clean[:4]}••••••••{clean[-4:]}"


class DashboardUI:
    """Minimal two-pane desktop window with sidebar navigation and spacious voice home."""

    def __init__(self, *, on_start_voice: Callable[[], None] | None = None) -> None:
        self._on_start_voice = on_start_voice
        self._cfg = load_config()
        self._active_page = "home"

        self.root = tk.Tk()
        self.root.title("PilotOS")
        win_w, win_h = 880, 560
        self.root.geometry(f"{win_w}x{win_h}")
        self.root.minsize(760, 480)
        self.root.configure(bg=CANVAS_BG)

        # Center on screen
        self.root.update_idletasks()
        x = (self.root.winfo_screenwidth() - win_w) // 2
        y = (self.root.winfo_screenheight() - win_h) // 2
        self.root.geometry(f"{win_w}x{win_h}+{max(0, x)}+{max(0, y)}")

        # Subtle ttk combobox styling
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Clean.TCombobox",
            fieldbackground="#F9FAFB",
            background="#F9FAFB",
            bordercolor=BORDER_SUBTLE,
            lightcolor=BORDER_SUBTLE,
            darkcolor=BORDER_SUBTLE,
            padding=6,
        )

        # Layout: Left sidebar + 1px divider + Main canvas
        self._sidebar = tk.Frame(self.root, bg=SIDEBAR_BG, width=220)
        self._sidebar.pack(side="left", fill="y")
        self._sidebar.pack_propagate(False)

        tk.Frame(self.root, bg=BORDER_SUBTLE, width=1).pack(side="left", fill="y")

        self._main = tk.Frame(self.root, bg=CANVAS_BG)
        self._main.pack(side="left", fill="both", expand=True)

        self._provider_var = tk.StringVar()
        self._stt_var = tk.StringVar()
        self._key_entry: tk.Entry | None = None
        self._key_status_lbl: tk.Label | None = None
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
        # Brand header
        brand_row = tk.Frame(self._sidebar, bg=SIDEBAR_BG)
        brand_row.pack(fill="x", padx=18, pady=(20, 18))

        badge = tk.Canvas(brand_row, width=28, height=28, bg=SIDEBAR_BG, highlightthickness=0)
        badge.create_oval(2, 2, 26, 26, fill=ACCENT, outline="")
        badge.create_text(14, 14, text="P", fill="#FFFFFF", font=("Segoe UI", 12, "bold"))
        badge.pack(side="left", padx=(0, 8))

        tk.Label(
            brand_row,
            text="PilotOS",
            bg=SIDEBAR_BG,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 14, "bold"),
        ).pack(side="left")

        # Navigation items
        nav_items = [
            ("home", "Home"),
            ("settings", "API & Models"),
        ]
        for key, label in nav_items:
            btn = tk.Button(
                self._sidebar,
                text=f"  {label}",
                anchor="w",
                command=lambda k=key: self._show_page(k),
                bg=SIDEBAR_BG,
                fg=TEXT_PRIMARY,
                activebackground=SIDEBAR_ACTIVE,
                activeforeground=TEXT_PRIMARY,
                relief="flat",
                font=("Segoe UI", 10),
                padx=12,
                pady=8,
                cursor="hand2",
            )
            btn.pack(fill="x", padx=12, pady=2)
            self._nav_buttons[key] = btn

        # External quick actions
        tk.Frame(self._sidebar, bg=BORDER_SUBTLE, height=1).pack(fill="x", padx=16, pady=12)

        for label, cmd in (
            ("  Billing & Usage", self._open_billing),
            ("  View Logs", self._open_logs),
        ):
            tk.Button(
                self._sidebar,
                text=label,
                anchor="w",
                command=cmd,
                bg=SIDEBAR_BG,
                fg=TEXT_MUTED,
                activebackground=SIDEBAR_ACTIVE,
                activeforeground=TEXT_PRIMARY,
                relief="flat",
                font=("Segoe UI", 9),
                padx=12,
                pady=6,
                cursor="hand2",
            ).pack(fill="x", padx=12, pady=1)

        # Bottom status & launch pill button
        bottom = tk.Frame(self._sidebar, bg=SIDEBAR_BG)
        bottom.pack(side="bottom", fill="x", padx=14, pady=16)

        status_row = tk.Frame(bottom, bg=SIDEBAR_BG)
        status_row.pack(fill="x", pady=(0, 10))
        self._sidebar_dot = tk.Canvas(status_row, width=10, height=10, bg=SIDEBAR_BG, highlightthickness=0)
        self._sidebar_dot_id = self._sidebar_dot.create_oval(1, 1, 9, 9, fill=STATUS_WARN, outline="")
        self._sidebar_dot.pack(side="left", padx=(4, 6))
        self._sidebar_status_lbl = tk.Label(status_row, text="", bg=SIDEBAR_BG, fg=TEXT_MUTED, font=("Segoe UI", 8))
        self._sidebar_status_lbl.pack(side="left")

        tk.Button(
            bottom,
            text="Open Floating Pill",
            command=self._start_and_hide,
            bg="#0F172A",
            fg="#FFFFFF",
            activebackground="#1E293B",
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=12,
            pady=8,
            cursor="hand2",
        ).pack(fill="x")

        self._refresh_sidebar_status()

    def _clear_main(self) -> None:
        for child in self._main.winfo_children():
            child.destroy()
        self._key_entry = None
        self._key_status_lbl = None

    def _show_page(self, page: str) -> None:
        self._active_page = page
        for key, btn in self._nav_buttons.items():
            btn.configure(
                bg=SIDEBAR_ACTIVE if key == page else SIDEBAR_BG,
                font=("Segoe UI", 10, "bold" if key == page else "normal"),
            )
        self._clear_main()
        if page == "settings":
            self._render_settings_page()
        else:
            self._render_home_page()

    def _render_home_page(self) -> None:
        # Top subtle status row
        top = tk.Frame(self._main, bg=CANVAS_BG)
        top.pack(fill="x", padx=28, pady=(18, 0))
        tk.Label(
            top,
            text="Windows Desktop Voice Assistant",
            bg=CANVAS_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 9),
        ).pack(side="left")

        # Spacious centered hero ("Ready when you are.")
        center = tk.Frame(self._main, bg=CANVAS_BG)
        center.place(relx=0.5, rely=0.47, anchor="center")

        tk.Label(
            center,
            text="Ready when you are.",
            bg=CANVAS_BG,
            fg=TEXT_PRIMARY,
            font=("Segoe UI", 26, "bold"),
        ).pack(pady=(0, 22))

        # Sleek rounded-feel command bar container
        bar = tk.Frame(
            center,
            bg="#F9FAFB",
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            padx=18,
            pady=10,
        )
        bar.pack(ipadx=10)

        tk.Label(
            bar,
            text="Speak a command — PilotOS runs silently in the background",
            bg="#F9FAFB",
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
        ).pack(side="left", padx=(0, 28))

        tk.Button(
            bar,
            text="Start Voice",
            command=self._start_and_hide,
            bg=ACCENT,
            fg="#FFFFFF",
            activebackground=ACCENT_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 10, "bold"),
            padx=18,
            pady=7,
            cursor="hand2",
        ).pack(side="right")

        # Quick hint chips
        chips = tk.Frame(center, bg=CANVAS_BG)
        chips.pack(pady=(18, 0))
        for hint in ('"Open Excel"', '"Play music on YouTube"', '"Take photo"'):
            tk.Label(
                chips,
                text=hint,
                bg="#F3F4F6",
                fg=TEXT_MUTED,
                font=("Segoe UI", 9),
                padx=12,
                pady=5,
            ).pack(side="left", padx=5)

    def _render_settings_page(self) -> None:
        wrap = tk.Frame(self._main, bg=CANVAS_BG)
        wrap.pack(fill="both", expand=True, padx=44, pady=36)

        tk.Label(wrap, text="API & Models", bg=CANVAS_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 20, "bold")).pack(anchor="w")
        tk.Label(
            wrap,
            text="Manage your AI model, voice engine, and API key securely.",
            bg=CANVAS_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 10),
        ).pack(anchor="w", pady=(2, 22))

        labels = [p[0] for p in PROVIDER_OPTIONS]
        tk.Label(wrap, text="AI Model (LLM)", bg=CANVAS_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        p_box = ttk.Combobox(wrap, textvariable=self._provider_var, values=labels, state="readonly", style="Clean.TCombobox")
        p_box.pack(fill="x", pady=(6, 16))
        p_box.bind("<<ComboboxSelected>>", lambda _e: self._refresh_key_label())

        stt_options = [
            "Groq Whisper Turbo (~0.3s, Hindi/English)",
            "Offline Local Whisper (base/small)",
        ]
        tk.Label(wrap, text="Voice Recognition (STT)", bg=CANVAS_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Combobox(wrap, textvariable=self._stt_var, values=stt_options, state="readonly", style="Clean.TCombobox").pack(
            fill="x", pady=(6, 16)
        )

        tk.Label(wrap, text="API Key", bg=CANVAS_BG, fg=TEXT_PRIMARY, font=("Segoe UI", 10, "bold")).pack(anchor="w")
        self._key_status_lbl = tk.Label(wrap, text="", bg=CANVAS_BG, fg=STATUS_OK, font=("Consolas", 9))
        self._key_status_lbl.pack(anchor="w", pady=(2, 6))

        key_row = tk.Frame(wrap, bg=CANVAS_BG)
        key_row.pack(fill="x", pady=(0, 18))
        self._key_entry = tk.Entry(
            key_row,
            show="•",
            bg="#F9FAFB",
            fg=TEXT_PRIMARY,
            highlightbackground=BORDER_SUBTLE,
            highlightthickness=1,
            relief="flat",
            font=("Consolas", 10),
        )
        self._key_entry.pack(side="left", fill="x", expand=True, ipady=7, padx=(0, 10))
        tk.Button(
            key_row,
            text="Save Key",
            command=self._save_key,
            bg="#0F172A",
            fg="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=16,
            pady=7,
            cursor="hand2",
        ).pack(side="right")

        action_row = tk.Frame(wrap, bg=CANVAS_BG)
        action_row.pack(fill="x", pady=(6, 0))
        tk.Button(
            action_row,
            text="Save Settings",
            command=self._save_settings,
            bg=ACCENT,
            fg="#FFFFFF",
            activebackground=ACCENT_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 10, "bold"),
            padx=18,
            pady=8,
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            action_row,
            text="Open Billing / Usage",
            command=self._open_billing,
            bg="#F3F4F6",
            fg=TEXT_PRIMARY,
            relief="flat",
            font=("Segoe UI", 9),
            padx=14,
            pady=8,
            cursor="hand2",
        ).pack(side="left", padx=(10, 0))

        tk.Label(
            wrap,
            text="Stored safely in Windows Credential Manager. Never saved in plain text.",
            bg=CANVAS_BG,
            fg=TEXT_MUTED,
            font=("Segoe UI", 8),
        ).pack(anchor="w", pady=(18, 0))

        self._refresh_key_label()

    def _selected_provider(self) -> tuple[str, str, str, str]:
        chosen = self._provider_var.get()
        return next((p for p in PROVIDER_OPTIONS if p[0] == chosen), PROVIDER_OPTIONS[0])

    def _refresh_sidebar_status(self) -> None:
        _label, _spec, _base, key_name = self._selected_provider()
        has_key = (not key_name) or bool(retrieve_api_key(key_name))
        self._sidebar_dot.itemconfig(self._sidebar_dot_id, fill=STATUS_OK if has_key else STATUS_WARN)
        self._sidebar_status_lbl.config(text="API key ready" if has_key else "Setup API key")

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

    def _open_logs(self) -> None:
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
