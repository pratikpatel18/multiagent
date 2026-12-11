"""Typed errors shared across layers."""


class AppError(Exception):
    code = "INTERNAL_ERROR"

    def __init__(self, message: str = ""):
        super().__init__(message or self.code)
        self.message = message or self.code


class StopRun(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class SchemaValidationFailed(AppError):
    code = "SCHEMA_VALIDATION_FAILED"


class LLMRefusal(AppError):
    code = "LLM_REFUSAL"


class LLMTruncated(AppError):
    code = "LLM_TRUNCATED"


class SearchUnavailable(AppError):
    code = "SEARCH_UNAVAILABLE"


class NoSourcesFound(AppError):
    code = "NO_SOURCES_FOUND"
