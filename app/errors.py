from __future__ import annotations


class AppError(Exception):
    code = "APP_ERROR"
    status_code = 500

    def __init__(self, message: str, *, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.retry_after = retry_after


class InvalidUrlError(AppError):
    code = "INVALID_URL"
    status_code = 422


class UnsupportedMarketplaceError(AppError):
    code = "UNSUPPORTED_MARKETPLACE"
    status_code = 422


class ProductNotFoundError(AppError):
    code = "PRODUCT_NOT_FOUND"
    status_code = 404


class ParseError(AppError):
    code = "PARSE_ERROR"
    status_code = 502


class UpstreamError(AppError):
    code = "UPSTREAM_ERROR"
    status_code = 502


class UpstreamTimeoutError(AppError):
    code = "UPSTREAM_TIMEOUT"
    status_code = 504


class BlockedError(AppError):
    code = "BLOCKED"
    status_code = 503

    def __init__(self, message: str, *, reason: str = "blocked", retry_after: int | None = None) -> None:
        super().__init__(message, retry_after=retry_after)
        self.reason = reason


class AllEgressesBlockedError(AppError):
    code = "ALL_EGRESSES_BLOCKED"
    status_code = 503


class EgressBudgetExceededError(AppError):
    code = "EGRESS_BUDGET_EXCEEDED"
    status_code = 503


class NotImplementedFeatureError(AppError):
    code = "NOT_IMPLEMENTED"
    status_code = 501


class ConfigValidationError(AppError):
    code = "CONFIG_VALIDATION_ERROR"
    status_code = 422


class ConfigConflictError(AppError):
    code = "CONFIG_CONFLICT"
    status_code = 409


class ConfigNotFoundError(AppError):
    code = "CONFIG_NOT_FOUND"
    status_code = 404
