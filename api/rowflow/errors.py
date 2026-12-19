"""Structured API errors. Never leak tracebacks or raw cell contents."""

from typing import Any


class RowFlowError(Exception):
    status_code = 500
    code = "internal"

    def __init__(self, message: str, **context: Any) -> None:
        super().__init__(message)
        self.message = message
        self.context = context

    def detail(self) -> dict[str, Any]:
        body: dict[str, Any] = {"error": self.code, "message": self.message}
        body.update({k: v for k, v in self.context.items() if v is not None})
        return body


class InvalidInput(RowFlowError):
    """Rejected before any analysis: 422 with safe row/column hints."""

    status_code = 422
    code = "invalid_input"


class TooLarge(RowFlowError):
    """Exceeds a documented size bound: 413."""

    status_code = 413
    code = "too_large"


class RunNotFound(RowFlowError):
    status_code = 404
    code = "run_not_found"


class RunExpired(RowFlowError):
    status_code = 410
    code = "run_expired"


class RunBlocked(RowFlowError):
    """Verification or export refused for this run's data: 409."""

    status_code = 409
    code = "run_blocked"


class RateLimited(RowFlowError):
    """Per-IP limit in public-demo mode: 429."""

    status_code = 429
    code = "rate_limited"
