"""Clean native Settings / Launcher Dashboard GUI (shown on first launch, reopened via pill ⚙ button)."""

from __future__ import annotations

import os
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk
from typing import Callable

from .vault import load_config, retrieve_api_key, save_config, store_api_key

PROVIDER_OPTIONS: list[tuple[str, str, str, str]] = [
    # (display_label, provider_spec, base_url, key_name)
    ("Groq — GPT-OSS 120B (Recommended)", "openai-compatible:openai/gpt-oss-120b", "https://api.groq.com/openai/v1", "groq"),
    ("Groq — GPT-OSS 20B (Faster)", "openai-compatible:openai/gpt-oss-20b", "https://api.groq.com/openai/v1", "groq"),
    ("Gemini — 2.5 Flash", "gemini:gemini-2.5-flash", "", "gemini"),
    ("Offline Demo (No API Key)", "demo:scripted", "", ""),
]

BILLING_URLS: dict[str, str] = {
    "groq": "https://console.groq.com/settings/billing",
    "gemini": "https://aistudio.google.com/app/billing",
}


def mask_api_key(key: str) -> str:
    """Display a safely masked preview of an API key (never exposes the full secret)."""
    clean = key.strip()
    if not clean:
        return "Not configured"
    if len(clean) <= 10:
        return "••••••••"
    return f"{clean[:4]}••••••••{clean[-4:]}"


class DashboardUI:
    """Modern dark-navy/violet Settings & Launch window with zero terminal required."""

    def __init__(self, *, on_start_voice: Callable[[], None] | None = None) -> None:
        self._on_start_voice = on_start_voice
        self._cfg = load_config()

        self.root = tk.Tk()
        self.root.title("DeskPilot — Settings & Launch")
        self.root.geometry("460x470")
        self.root.resizable(False, False)
        self.root.configure(bg="#0F172A")

        # Center on screen
        self.root.update_idletasks()
        x = (self.root.winfo_screenwidth() - 460) // 2
        y = (self.root.winfo_screenheight() - 470) // 2
        self.root.geometry(f"460x470+{max(0, x)}+{max(0, y)}")

        # Header
        tk.Label(
            self.root,
            text="DeskPilot",
            fg="#F8FAFC",
            bg="#0F172A",
            font=("Segoe UI", 20, "bold"),
        ).pack(pady=(22, 2))
        tk.Label(
            self.root,
            text="Your Computer. Your Voice. Your Pilot.",
            fg="#A78BFA",
            bg="#0F172A",
            font=("Segoe UI", 9),
        ).pack(pady=(0, 16))

        card = tk.Frame(self.root, bg="#1E293B", highlightbackground="#334155", highlightthickness=1, padx=18, pady=16)
        card.pack(fill="x", padx=24)

        # LLM Provider selector
        tk.Label(card, text="AI Model (LLM)", fg="#CBD5E1", bg="#1E293B", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        current_spec = str(self._cfg.get("provider") or PROVIDER_OPTIONS[0][1])
        labels = [p[0] for p in PROVIDER_OPTIONS]
        default_idx = next((i for i, p in enumerate(PROVIDER_OPTIONS) if p[1] == current_spec), 0)
        self._provider_var = tk.StringVar(value=labels[default_idx])
        self._provider_box = ttk.Combobox(card, textvariable=self._provider_var, values=labels, state="readonly")
        self._provider_box.pack(fill="x", pady=(4, 10))
        self._provider_box.bind("<<ComboboxSelected>>", lambda _e: self._refresh_key_label())

        # Voice STT selector
        tk.Label(card, text="Voice Recognition (STT)", fg="#CBD5E1", bg="#1E293B", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        stt_cur = str(self._cfg.get("stt_backend") or "groq-whisper")
        stt_options = [
            "Groq Whisper Turbo (~0.3s, Hindi/English)",
            "Offline Local Whisper (base/small)",
        ]
        self._stt_var = tk.StringVar(value=stt_options[1] if stt_cur == "faster-whisper" else stt_options[0])
        self._stt_box = ttk.Combobox(card, textvariable=self._stt_var, values=stt_options, state="readonly")
        self._stt_box.pack(fill="x", pady=(4, 10))

        # Saved API Key status + update field
        tk.Label(card, text="Saved API Key", fg="#CBD5E1", bg="#1E293B", font=("Segoe UI", 9, "bold")).pack(anchor="w")
        self._key_status = tk.Label(card, text="", fg="#34D399", bg="#1E293B", font=("Consolas", 9))
        self._key_status.pack(anchor="w", pady=(2, 4))

        key_row = tk.Frame(card, bg="#1E293B")
        key_row.pack(fill="x", pady=(0, 12))
        self._key_entry = tk.Entry(
            key_row,
            show="•",
            bg="#0F172A",
            fg="#F8FAFC",
            insertbackground="#F8FAFC",
            relief="flat",
            font=("Consolas", 9),
        )
        self._key_entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 8))
        tk.Button(
            key_row,
            text="Save Key",
            command=self._save_key,
            bg="#334155",
            fg="#F8FAFC",
            relief="flat",
            font=("Segoe UI", 8, "bold"),
            padx=10,
            pady=4,
            cursor="hand2",
        ).pack(side="right")

        # Billing & usage row
        util_row = tk.Frame(card, bg="#1E293B")
        util_row.pack(fill="x")
        tk.Button(
            util_row,
            text="Open Billing / Usage",
            command=self._open_billing,
            bg="#0F172A",
            fg="#A78BFA",
            relief="flat",
            font=("Segoe UI", 8),
            padx=10,
            pady=5,
            cursor="hand2",
        ).pack(side="left")
        tk.Button(
            util_row,
            text="Save Settings",
            command=self._save_settings,
            bg="#334155",
            fg="#E2E8F0",
            relief="flat",
            font=("Segoe UI", 8),
            padx=10,
            pady=5,
            cursor="hand2",
        ).pack(side="right")

        self._refresh_key_label()

        # Primary Start Voice Control button (hides dashboard & shows floating pill)
        tk.Button(
            self.root,
            text="Start Voice Control",
            command=self._start_and_hide,
            bg="#7C3AED",
            fg="#FFFFFF",
            activebackground="#6D28D9",
            activeforeground="#FFFFFF",
            relief="flat",
            font=("Segoe UI", 11, "bold"),
            padx=20,
            pady=10,
            cursor="hand2",
        ).pack(fill="x", padx=24, pady=(18, 8))

        tk.Label(
            self.root,
            text="Keys are stored securely in Windows Credential Manager.",
            fg="#64748B",
            bg="#0F172A",
            font=("Segoe UI", 8),
        ).pack()

    def _selected_provider(self) -> tuple[str, str, str, str]:
        chosen = self._provider_var.get()
        return next((p for p in PROVIDER_OPTIONS if p[0] == chosen), PROVIDER_OPTIONS[0])

    def _refresh_key_label(self) -> None:
        _label, _spec, _base, key_name = self._selected_provider()
        if not key_name:
            self._key_status.config(text="No API key required (offline demo)", fg="#94A3B8")
            return
        cur_key = retrieve_api_key(key_name)
        masked = mask_api_key(cur_key)
        self._key_status.config(text=f"{key_name.upper()}: {masked}", fg="#34D399" if cur_key else "#F59E0B")

    def _save_key(self) -> None:
        _label, _spec, _base, key_name = self._selected_provider()
        if not key_name:
            return
        raw = self._key_entry.get().strip()
        if not raw:
            messagebox.showwarning("DeskPilot", "Paste an API key first.")
            return
        ok, detail = store_api_key(key_name, raw)
        if ok:
            self._key_entry.delete(0, "end")
            self._refresh_key_label()
            messagebox.showinfo("DeskPilot", f"{key_name.upper()} API key saved securely.")
        else:
            os.environ["DESKPILOT_API_KEY"] = raw
            messagebox.showwarning("DeskPilot", f"Credential Manager unavailable ({detail}). Set for current session only.")

    def _save_settings(self) -> None:
        _label, spec, base_url, _key_name = self._selected_provider()
        cfg = load_config()
        cfg["provider"] = spec
        cfg["base_url"] = base_url
        cfg["stt_backend"] = "faster-whisper" if self._stt_var.get().startswith("Offline") else "groq-whisper"
        save_config(cfg)
        self._refresh_key_label()

    def _open_billing(self) -> None:
        _label, _spec, _base, key_name = self._selected_provider()
        url = BILLING_URLS.get(key_name, BILLING_URLS["groq"])
        webbrowser.open(url)

    def _start_and_hide(self) -> None:
        self._save_settings()
        self.root.destroy()
        if self._on_start_voice is not None:
            self._on_start_voice()

    def run(self) -> int:
        self.root.mainloop()
        return 0
