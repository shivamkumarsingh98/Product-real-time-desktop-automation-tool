"""Multi-provider failover wrapper (e.g., Groq -> Gemini -> OpenRouter) for 429/transient errors."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

from .contracts import ModelProvider, PlannerRequest, ProviderTiming, StreamChunk
from .http_adapters import ProviderCallError

FAILOVER_STATUSES = frozenset({401, 403, 429, 500, 502, 503, 504})


@dataclass
class FailoverProvider:
    """Tries providers in order; switches immediately on quota/transient errors before emitting chunks."""

    providers: Sequence[ModelProvider]
    active_provider: str = ""
    timing: ProviderTiming = field(default_factory=ProviderTiming)

    def __post_init__(self) -> None:
        if not self.providers:
            raise ValueError("FailoverProvider requires at least one provider")
        self.active_provider = self.providers[0].name

    @property
    def name(self) -> str:
        return f"failover({','.join(p.name for p in self.providers)})"

    async def stream_turn(self, request: PlannerRequest) -> AsyncIterator[StreamChunk]:
        last_err: Exception | None = None
        for idx, prov in enumerate(self.providers):
            emitted_any = False
            try:
                async for chunk in prov.stream_turn(request):
                    if not emitted_any:
                        emitted_any = True
                        self.active_provider = prov.name
                    self.timing = prov.timing
                    yield chunk
                return
            except ProviderCallError as exc:
                last_err = exc
                can_failover = (
                    not emitted_any
                    and idx + 1 < len(self.providers)
                    and (exc.status is None or exc.status in FAILOVER_STATUSES)
                )
                if not can_failover:
                    raise
        if last_err is not None:
            raise last_err
