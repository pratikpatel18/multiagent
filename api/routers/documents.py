"""Knowledge-base endpoints: upload, list, get, delete, reindex."""
import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile

from api.deps import Principal, authenticate, rate_limited
from api.errors import ApiError
from core.errors import AppError
from services.document_service import DocumentService

router = APIRouter(prefix="/documents", tags=["documents"])
_STATUS = {"DUPLICATE_DOCUMENT": 409, "UNSUPPORTED_MEDIA_TYPE": 415, "VALIDATION_ERROR": 422, "NOT_FOUND": 404}


def _service(request: Request) -> DocumentService:
    st = request.app.state
    return DocumentService(st.engine, st.faiss, st.settings, st.kb_lock)


def _fail(e: AppError) -> ApiError:
    return ApiError(_STATUS.get(e.code, 500), e.code, e.message)


@router.post("", status_code=201)
def upload(request: Request, principal: Principal = Depends(authenticate), file: UploadFile = File(...),
           title: str | None = Form(None, max_length=300),
           doc_type: Literal["competitor_brief", "policy", "report", "other"] = Form("other"),
           source_uri: str | None = Form(None, max_length=1000), metadata: str = Form("{}")) -> dict[str, Any]:
    rate_limited(request, principal=principal)
    limit = request.app.state.settings.max_upload_mb * 1024 * 1024
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise ApiError(413, "PAYLOAD_TOO_LARGE", f"File is larger than {request.app.state.settings.max_upload_mb} MB")
    try:
        meta = json.loads(metadata)
        if not isinstance(meta, dict):
            raise TypeError
    except (ValueError, TypeError):
        raise ApiError(422, "VALIDATION_ERROR", "metadata must be a JSON object") from None
    try:
        return _service(request).ingest(file.filename or "upload", data, title, doc_type, source_uri, meta)
    except AppError as e:
        raise _fail(e) from None


@router.get("")
def list_documents(request: Request, _: Principal = Depends(authenticate),
                   doc_type: Literal["competitor_brief", "policy", "report", "other"] | None = None,
                   q: str | None = Query(None, max_length=200), limit: int = Query(20, ge=1, le=100),
                   offset: int = Query(0, ge=0)) -> dict[str, Any]:
    total, items = _service(request).list(doc_type, q, limit, offset)
    return {"total": total, "limit": limit, "offset": offset, "items": items}


@router.post("/reindex")
def reindex(request: Request, principal: Principal = Depends(authenticate)) -> dict[str, Any]:
    rate_limited(request, principal=principal)
    return {"status": "reindexed", "vectors": _service(request).reindex()}


@router.get("/{document_id}")
def get_document(document_id: str, request: Request, _: Principal = Depends(authenticate)) -> dict[str, Any]:
    try:
        return _service(request).get(_uuid(document_id))
    except AppError as e:
        raise _fail(e) from None


@router.delete("/{document_id}")
def delete_document(document_id: str, request: Request, _: Principal = Depends(authenticate)) -> dict[str, Any]:
    try:
        return {"status": "deleted", "vectors": _service(request).delete(_uuid(document_id))}
    except AppError as e:
        raise _fail(e) from None


def _uuid(value: str) -> str:
    import uuid
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise ApiError(404, "NOT_FOUND", "document not found") from None
