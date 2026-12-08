"""Compatibility re-exports for bubble-locating helpers moved to seamus.harness.health_judge."""

from seamus.harness.health_judge import (
    find_last_successful_bubble,
    find_last_successful_bubble_across_attempts,
)

__all__ = [
    "find_last_successful_bubble",
    "find_last_successful_bubble_across_attempts",
]
