#!/usr/bin/env python3
"""
progress_state.py

Progress tracking for long-running coverage computation operations.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ProgressState:
    """
    Encapsulates progress tracking state for coverage computation.

    Attributes:
        messages: List of progress messages
        complete: Whether the operation is complete
        error: Error message if operation failed
        prepared_payload: Cached payload data for coverage display
        prepared_boundary: Cached boundary data for coverage display
    """

    messages: list[str] = field(default_factory=list)
    complete: bool = False
    error: str | None = None
    prepared_payload: dict | None = None
    prepared_boundary: dict | None = None

    def add_message(self, msg: str) -> None:
        """Add a progress message and print to console."""
        self.messages.append(msg)
        print(msg)

    def reset(self) -> None:
        """Reset all progress state for a new operation."""
        self.messages.clear()
        self.complete = False
        self.error = None
        self.prepared_payload = None
        self.prepared_boundary = None

    def to_dict(self, retry_status: dict | None = None) -> dict:
        """Convert to dictionary for JSON response."""
        d: dict = {
            "messages": self.messages.copy(),
            "complete": self.complete,
            "error": self.error,
            "retry": retry_status or {"active": False},
        }
        return d


def create_progress_state() -> ProgressState:
    """Factory function to create a new ProgressState instance."""
    return ProgressState()
