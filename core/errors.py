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


class LLMFailure(AppError):
    code = "LLM_FAILURE"  # the run-level code in API.md


class LLMRefusal(LLMFailure):
    pass


class LLMTruncated(LLMFailure):
    pass


class SearchUnavailable(AppError):
    code = "SEARCH_UNAVAILABLE"


class InsufficientEvidence(AppError):
    code = "INSUFFICIENT_EVIDENCE"


class NoSourcesFound(AppError):
    code = "NO_SOURCES_FOUND"


class DuplicateDocument(AppError):
    code = "DUPLICATE_DOCUMENT"


class UnsupportedMedia(AppError):
    code = "UNSUPPORTED_MEDIA_TYPE"


class EmptyDocument(AppError):
    code = "VALIDATION_ERROR"


class DocumentNotFound(AppError):
    code = "NOT_FOUND"
