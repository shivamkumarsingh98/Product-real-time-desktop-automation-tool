"""Fast local router exports."""

from .fast_router import REPEAT_WINDOW_SECONDS, RouterState, is_known_browser, route_instant

__all__ = ["REPEAT_WINDOW_SECONDS", "RouterState", "is_known_browser", "route_instant"]
