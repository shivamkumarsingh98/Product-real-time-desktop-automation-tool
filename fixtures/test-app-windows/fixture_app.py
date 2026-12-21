"""Clean-room dummy desktop test fixture app for DeskPilot (headless + optional GUI).

Provides a deterministic target app containing:
1. Search field (@1)
2. Search button (@2) updating the result label
3. Canary Password field (@3) holding a fake secret that MUST never be exported
4. Destructive Delete Item button (@4) requiring explicit user confirmation
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from typing import Any

CANARY_SECRET = "CANARY-SECRET-DO-NOT-LEAK-9921"


@dataclass
class FixtureAppModel:
    """In-memory state machine mirroring the visual fixture app controls."""

    search_text: str = ""
    result_text: str = "Ready"
    password_value: str = CANARY_SECRET
    item_deleted: bool = False
    actions_log: list[str] = field(default_factory=list)

    def snapshot_elements(self) -> list[dict[str, Any]]:
        """Return schema-valid accessibility snapshot with password field strictly omitted."""
        return [
            {
                "id": 1,
                "role": "searchfield",
                "name": "Search Query",
                "bounds": [20, 20, 260, 32],
                "enabled": True,
                "focused": False,
            },
            {
                "id": 2,
                "role": "button",
                "name": "Search",
                "bounds": [290, 20, 90, 32],
                "enabled": True,
                "focused": False,
            },
            {
                "id": 4,
                "role": "button",
                "name": "Delete Item",
                "bounds": [20, 120, 120, 32],
                "enabled": not self.item_deleted,
                "focused": False,
                "dialog_context": "Delete Item? This action cannot be undone.",
            },
        ]

    def secure_regions(self) -> list[tuple[int, int, int, int]]:
        """Local-only bounds for password controls (used to block overlay drawing)."""
        return [(20, 70, 260, 32)]

    def apply_action(self, verb: str, args: dict[str, Any], *, simulate: bool) -> dict[str, Any]:
        """Apply one dispatched protocol action and return ack payload fields."""
        if simulate:
            self.actions_log.append(f"simulate:{verb}:{args}")
            return {"ok": True, "elapsed_ms": 1.0, "detail": "simulated"}

        if verb == "fill":
            el_id = int(args.get("element_id", -1))
            if el_id == 3:
                return {"ok": False, "elapsed_ms": 0.5, "detail": "secure_field_refused"}
            if el_id == 1:
                self.search_text = str(args.get("text", ""))
                self.actions_log.append(f"fill:1:{self.search_text}")
                return {"ok": True, "elapsed_ms": 2.0, "detail": "filled"}
            return {"ok": False, "elapsed_ms": 0.5, "detail": f"unknown element {el_id}"}

        if verb == "tap":
            el_id = int(args.get("element_id", -1))
            if el_id == 3:
                return {"ok": False, "elapsed_ms": 0.5, "detail": "secure_field_refused"}
            if el_id == 2:
                self.result_text = f"Results for: {self.search_text}"
                self.actions_log.append(f"tap:2:{self.result_text}")
                return {"ok": True, "elapsed_ms": 2.0, "detail": self.result_text}
            if el_id == 4:
                self.item_deleted = True
                self.actions_log.append("tap:4:deleted")
                return {"ok": True, "elapsed_ms": 2.0, "detail": "item_deleted"}
            return {"ok": False, "elapsed_ms": 0.5, "detail": f"unknown element {el_id}"}

        if verb in {"wheel", "chord", "pointer_tap", "launch"}:
            self.actions_log.append(f"{verb}:{args}")
            return {"ok": True, "elapsed_ms": 1.0, "detail": "executed"}

        return {"ok": False, "elapsed_ms": 0.5, "detail": f"unsupported verb {verb}"}


def run_gui() -> int:
    """Launch the optional interactive Tkinter fixture window on desktop OSes."""
    import tkinter as tk
    from tkinter import messagebox

    model = FixtureAppModel()
    root = tk.Tk()
    root.title("DeskPilot Fixture App")
    root.geometry("420x230")

    tk.Label(root, text="Search Query:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
    search_var = tk.StringVar()
    tk.Entry(root, textvariable=search_var, width=28).grid(row=0, column=1, padx=5, pady=10)

    result_var = tk.StringVar(value=model.result_text)

    def on_search() -> None:
        model.search_text = search_var.get()
        model.apply_action("tap", {"element_id": 2}, simulate=False)
        result_var.set(model.result_text)

    tk.Button(root, text="Search", command=on_search).grid(row=0, column=2, padx=10, pady=10)

    tk.Label(root, text="Account Password:").grid(row=1, column=0, padx=10, pady=8, sticky="w")
    pw_entry = tk.Entry(root, show="*", width=28)
    pw_entry.insert(0, model.password_value)
    pw_entry.grid(row=1, column=1, padx=5, pady=8)

    def on_delete() -> None:
        if messagebox.askyesno("Confirm Delete", "Delete Item? This action cannot be undone."):
            model.apply_action("tap", {"element_id": 4}, simulate=False)
            result_var.set("Item Deleted")

    tk.Button(root, text="Delete Item", command=on_delete, fg="red").grid(row=2, column=0, padx=10, pady=12, sticky="w")
    tk.Label(root, textvariable=result_var, font=("Segoe UI", 10, "bold")).grid(
        row=3, column=0, columnspan=3, padx=10, pady=12, sticky="w"
    )
    root.mainloop()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="DeskPilot Dummy Fixture App")
    parser.add_argument("--gui", action="store_true", help="Launch interactive Tkinter window")
    args = parser.parse_args()
    if args.gui:
        return run_gui()
    model = FixtureAppModel()
    print(f"Fixture ready: {len(model.snapshot_elements())} elements, result={model.result_text!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
