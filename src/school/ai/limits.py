from __future__ import annotations

from dataclasses import dataclass


class InputTooLargeError(Exception):
    """permanent: вход нужно уменьшить"""


@dataclass(frozen=True, slots=True)
class InputLimits:
    max_chars: int = 20_000
    max_lines: int = 2_000

    def violation(self, text: str) -> str | None:
        if len(text) > self.max_chars:
            return f"input too large: {len(text)} chars > limit {self.max_chars}"
        lines = text.count("\n") + 1
        if lines > self.max_lines:
            return f"input too large: {lines} lines > limit {self.max_lines}"
        return None