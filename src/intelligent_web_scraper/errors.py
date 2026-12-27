"""Shared error base: anything that is the user's to fix and has a readable message."""
from __future__ import annotations


class UserError(RuntimeError):
    """A problem described in plain words; shown as-is in the UI and CLI."""


class JobCancelled(UserError):
    """Raised when the user cancels a running scrape job."""
