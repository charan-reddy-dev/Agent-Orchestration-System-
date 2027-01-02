"""Uploads API: ingest permitted documents into a workspace and search them (FR-05)."""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import func, select

from app.api.style import OriginalityOut, _named_references, _originality_out
from app.auth.deps import AppSettings, DbSession, WorkspaceAccess, workspace_access
from app.db.models import Upload, UploadChunk, User
from app.errors import Forbidden, NotFound, Unprocessable
from app.policy.permissions import Action, is_allowed
from app.services import originality, style
from app.services.audit import audit
from app.services.ratelimit import user_limit
from app.services.retention import delete_upload as remove_upload
from app.services.uploads import (
    UnreadableDocument,
    extract_upload_document,
    ingest_upload,
    rechunk_workspace,
    record_rejected_upload,
    search_chunks,
    validate_upload,
)
from app.storage import get_object_store
from app.tools.extract import ExtractionError

router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}/uploads", tags=["uploads"])


class UploadOut(BaseModel):
    id: uuid.UUID
    filename: str
    title: str | None
    media_type: str
    size_bytes: int
    sha256: str
    pages: int | None
    text_chars: int
    chunks: int
    uploaded_by: str
    uploaded_by_id: uuid.UUID
    created_at: datetime


class ChunkHitOut(BaseModel):
    upload_id: uuid.UUID
    filename: str
    locator: str | None
    text: str
    rank: float


def _out(db: DbSession, upload: Upload) -> UploadOut:
    chunks = db.scalar(
        select(func.count()).select_from(UploadChunk).where(UploadChunk.upload_id == upload.id)
    )
    creator = db.get(User, upload.created_by)
    return UploadOut(
        id=upload.id,
        filename=upload.filename,
        title=upload.title,
        media_type=upload.media_type,
        size_bytes=upload.size_bytes,
        sha256=upload.sha256,
        pages=upload.pages,
        text_chars=upload.text_chars,
        chunks=chunks or 0,
        uploaded_by=creator.display_name if creator else "unknown",
        uploaded_by_id=upload.created_by,
        created_at=upload.created_at,
    )


@router.post("", response_model=UploadOut, status_code=201, dependencies=[Depends(user_limit("upload"))])
async def create_upload(
    access: Annotated[WorkspaceAccess, Depends(workspace_access(Action.UPLOAD_CREATE))],
    db: DbSession,
    settings: AppSettings,
    response: Response,
    file: Annotated[UploadFile, File(description="Text-based PDF, .txt, or .md")],
) -> UploadOut:
    # Release the auth/rate-limit connection before reading the upload body so slow clients never
    # pin a pooled DB connection.
    db.close()
    data = await file.read(settings.upload_max_bytes + 1)
    _, media_type, digest = validate_upload(data, file.filename, settings.upload_max_bytes)
    store = get_object_store()

    existing = db.scalar(
        select(Upload).where(Upload.workspace_id == access.workspace_id, Upload.sha256 == digest)
    )
    if existing is not None:
        result = ingest_upload(
            db,
            store,
            access.principal,
            access.workspace_id,
            filename=file.filename,
            data=data,
            max_bytes=settings.upload_max_bytes,
        )
        response.status_code = 200
        return _out(db, result.upload)

    # Release the connection again before CPU-bound PDF/text extraction.
    db.close()
    try:
        document = await asyncio.to_thread(extract_upload_document, data, media_type)
    except ExtractionError as exc:
        record_rejected_upload(db, access.principal, access.workspace_id, reason=exc.reason, digest=digest)
        raise UnreadableDocument(f"Document rejected: {exc.reason.replace('_', ' ')}") from exc

    result = ingest_upload(
        db,
        store,
        access.principal,
        access.workspace_id,
        filename=file.filename,
        data=data,
        max_bytes=settings.upload_max_bytes,
        extracted=document,
    )
    if not result.created:
        response.status_code = 200
    return _out(db, result.upload)


@router.get("", response_model=list[UploadOut])
def list_uploads(
    access: Annotated[WorkspaceAccess, Depends(workspace_access(Action.WORKSPACE_READ))],
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[UploadOut]:
    page = (
        select(Upload.id)
        .where(Upload.workspace_id == access.workspace_id)
        .order_by(Upload.created_at.desc(), Upload.id.desc())
        .offset(offset)
        .limit(limit)
        .cte("upload_page")
    )
    chunk_counts = (
        select(UploadChunk.upload_id, func.count().label("n"))
        .join(page, page.c.id == UploadChunk.upload_id)
        .group_by(UploadChunk.upload_id)
        .subquery()
    )
    rows = db.execute(
        select(Upload, func.coalesce(chunk_counts.c.n, 0), User.display_name)
        .join(page, page.c.id == Upload.id)
        .outerjoin(chunk_counts, chunk_counts.c.upload_id == Upload.id)
        .outerjoin(User, User.id == Upload.created_by)
        .order_by(Upload.created_at.desc(), Upload.id.desc())
    ).all()
    return [
        UploadOut(
            id=u.id,
            filename=u.filename,
            title=u.title,
            media_type=u.media_type,
            size_bytes=u.size_bytes,
            sha256=u.sha256,
            pages=u.pages,
            text_chars=u.text_chars,
            chunks=int(chunks or 0),
            uploaded_by=display_name or "unknown",
            uploaded_by_id=u.created_by,
            created_at=u.created_at,
        )
        for u, chunks, display_name in rows
    ]


@router.get("/search", response_model=list[ChunkHitOut])
def search_uploads(
    access: Annotated[WorkspaceAccess, Depends(workspace_access(Action.WORKSPACE_READ))],
    db: DbSession,
    q: Annotated[str, Query(min_length=2, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
) -> list[ChunkHitOut]:
    return [
        ChunkHitOut(upload_id=h.upload_id, filename=h.filename, locator=h.locator, text=h.text, rank=h.rank)
        for h in search_chunks(db, access.workspace_id, q, limit)
    ]


class ReindexOut(BaseModel):
    documents: int
    passages_before: int
    passages_after: int


@router.post("/reindex", response_model=ReindexOut, dependencies=[Depends(user_limit("upload"))])
def reindex_uploads(
    access: Annotated[WorkspaceAccess, Depends(workspace_access(Action.UPLOAD_CREATE))],
    db: DbSession,
) -> ReindexOut:
    """Re-chunk this workspace's documents with sentence-aware chunking (ADR 0031). Evidence
    already cited by runs keeps its own copy and is not changed."""
    docs, before, after = rechunk_workspace(db, access.workspace_id)
    audit(
        db,
        "upload.reindex",
        actor_user_id=access.principal.user_id,
        workspace_id=access.workspace_id,
        details={"documents": docs, "passages_before": before, "passages_after": after},
    )
    db.commit()
    return ReindexOut(documents=docs, passages_before=before, passages_after=after)


def _get(db: DbSession, workspace_id: uuid.UUID, upload_id: uuid.UUID) -> Upload:
    upload = db.get(Upload, upload_id)
    if upload is None or upload.workspace_id != workspace_id:
        raise NotFound("Upload not found")
    return upload


class DocumentAnalysisOut(BaseModel):
    upload_id: uuid.UUID
    filename: str
    title: str | None
    pages: int | None
    text_chars: int
    words_analyzed: int
    prose_sentences: int
    non_prose_lines_skipped: int
    originality: OriginalityOut
    analyzed_at: datetime
    disclaimer: str


@router.get("/{upload_id}/analysis", response_model=DocumentAnalysisOut)
def analyze_upload(
    upload_id: uuid.UUID,
    access: Annotated[WorkspaceAccess, Depends(workspace_access(Action.WORKSPACE_READ))],
    db: DbSession,
    run_id: uuid.UUID | None = None,
) -> DocumentAnalysisOut:
    """Automatic ML AI-signal and multi-layer plagiarism analysis for an uploaded document."""
    upload = _get(db, access.workspace_id, upload_id)
    parts: list[str] = []
    total_chars = 0
    for passage in db.scalars(
        select(UploadChunk.text)
        .where(UploadChunk.upload_id == upload.id)
        .order_by(UploadChunk.chunk_index)
        .limit(80)
    ):
        parts.append(passage)
        total_chars += len(passage) + 2
        if total_chars >= style.MAX_CHARS:
            break
    text = "\n\n".join(parts)[: style.MAX_CHARS]
    if not text.strip():
        raise Unprocessable("This document has no extracted text")
    upload_meta = (upload.id, upload.filename, upload.title, upload.pages, upload.text_chars)
    named_refs = _named_references(
        db,
        access.workspace_id,
        run_id=run_id,
        exclude_upload_id=upload.id,
    )
    # Release the pooled DB connection before CPU-bound ML & plagiarism scoring.
    db.close()
    assessment = originality.analyze_document(text, named_refs)
    return DocumentAnalysisOut(
        upload_id=upload_meta[0],
        filename=upload_meta[1],
        title=upload_meta[2],
        pages=upload_meta[3],
        text_chars=upload_meta[4],
        words_analyzed=assessment.stylometry.word_count,
        prose_sentences=assessment.stylometry.prose_sentences,
        non_prose_lines_skipped=assessment.stylometry.non_prose_lines_skipped,
        originality=_originality_out(assessment),
        analyzed_at=datetime.now(UTC),
        disclaimer=(
            "Stylometric ML outputs estimate statistical similarity to AI-drafted templates and "
            "external text overlap; they are auditable decision-support signals, not proof of authorship."
        ),
    )


@router.get("/{upload_id}", response_model=UploadOut)
def get_upload(
    upload_id: uuid.UUID,
    access: Annotated[WorkspaceAccess, Depends(workspace_access(Action.WORKSPACE_READ))],
    db: DbSession,
) -> UploadOut:
    return _out(db, _get(db, access.workspace_id, upload_id))


@router.delete("/{upload_id}", status_code=204)
def delete_upload(
    upload_id: uuid.UUID,
    access: Annotated[WorkspaceAccess, Depends(workspace_access(Action.WORKSPACE_READ))],
    db: DbSession,
) -> Response:
    """Removes the stored file and its searchable chunks. Passages already copied into run
    evidence stay with those runs as an immutable record (see the retention policy)."""
    upload = _get(db, access.workspace_id, upload_id)
    if upload.created_by != access.principal.user_id and not is_allowed(access.role, Action.DATA_DELETE):
        raise Forbidden("Only the uploader or an admin can delete this upload")
    remove_upload(db, get_object_store(), upload, actor_user_id=access.principal.user_id)
    return Response(status_code=204)
