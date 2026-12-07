"""Seamus: A deep agent harness that I fully own and can customize."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

__version__ = "0.1.0"

__all__ = ["__version__", "create_app"]

if TYPE_CHECKING:
    from seamus.server.app import create_app as create_app
else:
    try:
        from seamus.server.app import create_app
    except ImportError:  # pragma: no cover - standard-library-only operator tooling
        # `seamus.ops` (state dump/restore) must be importable by a bare interpreter that has
        # none of the application dependencies installed. Import order for the normal case is
        # unchanged because the import above still runs eagerly.
        def create_app(*args: Any, **kwargs: Any) -> Any:
            """Fail loudly, and only when the application factory is actually used."""
            raise ImportError(
                "create_app requires the application dependencies; install the project "
                "environment first (see README.md)"
            )
