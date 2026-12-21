"""Persistent user egress consent ledger blocking frames until every hosted vendor is accepted."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ConsentLedger:
    """Tracks explicitly accepted hosted cloud services across sessions."""

    accepted_services: set[str] = field(default_factory=set)

    def missing_approvals(self, required_services: list[str] | tuple[str, ...]) -> list[str]:
        return sorted({svc.strip() for svc in required_services if svc.strip() and svc.strip() not in self.accepted_services})

    def is_cleared(self, required_services: list[str] | tuple[str, ...]) -> bool:
        return not self.missing_approvals(required_services)

    def accept(self, services: list[str] | tuple[str, ...]) -> None:
        for svc in services:
            clean = svc.strip()
            if clean:
                self.accepted_services.add(clean)

    def revoke_all(self) -> None:
        self.accepted_services.clear()

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"accepted": sorted(self.accepted_services)}, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> ConsentLedger:
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(accepted_services=set(data.get("accepted", [])))
