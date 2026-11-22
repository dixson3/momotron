"""Error types carrying a stable machine code."""

from typing import Any


class MomoError(Exception):
    """A user-facing failure with a stable ``code`` for JSON envelopes."""

    def __init__(self, code: str, message: str, **detail):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def to_json(self) -> dict:
        out: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.detail:
            out["detail"] = self.detail
        return out
