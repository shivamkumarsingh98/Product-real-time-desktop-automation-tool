"""Enterprise organization policy enforcement (read-only floor users cannot relax)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ..config import ExecutionMode
from .egress import enforce_egress_policy


@dataclass(frozen=True)
class OrgPolicy:
    """IT-managed policy floor layered above per-user preferences."""

    allowed_providers: tuple[str, ...] = field(default_factory=tuple)
    force_local_only: bool = False
    allow_control_mode: bool = True
    force_confirmations: bool = True
    blocked_apps: frozenset[str] = field(default_factory=frozenset)
    require_audit_log: bool = False

    def validate_session(
        self,
        *,
        mode: ExecutionMode,
        planner_spec: str,
        target_app: str | None = None,
        user_confirmations_requested: bool = True,
    ) -> bool:
        """Validate session parameters and return effective confirmations flag."""
        if mode == ExecutionMode.CONTROL and not self.allow_control_mode:
            raise PermissionError("organization policy disables foreground control mode")
        if target_app:
            norm = target_app.strip().lower().removesuffix(".exe").removesuffix(".app")
            if norm in self.blocked_apps:
                raise PermissionError(f"organization policy blocks automation inside '{target_app}'")
        enforce_egress_policy(
            planner_spec=planner_spec,
            allowed_vendors_or_specs=self.allowed_providers,
            local_only=self.force_local_only,
        )
        return True if self.force_confirmations else user_confirmations_requested

    @classmethod
    def load_json(cls, path: Path) -> OrgPolicy:
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            allowed_providers=tuple(data.get("allowed_providers", ())),
            force_local_only=bool(data.get("force_local_only", False)),
            allow_control_mode=bool(data.get("allow_control_mode", True)),
            force_confirmations=bool(data.get("force_confirmations", True)),
            blocked_apps=frozenset(
                str(a).strip().lower().removesuffix(".exe").removesuffix(".app") for a in data.get("blocked_apps", ())
            ),
            require_audit_log=bool(data.get("require_audit_log", False)),
        )
