"""Upload ingestion: validate, extract, chunk, index, and store (FR-05, threat model T8)."""

import hashlib
import logging
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.orm import Session

from app.auth.deps import Principal
from app.db.models import Upload, UploadChunk
from app.errors import AppError
from app.services.audit import audit
from app.storage import ObjectStore
from app.tools.chunking import split_passages
from app.tools.extract import ExtractedDocument, ExtractionError, extract_pdf, extract_plain

log = logging.getLogger("aos.uploads")

TEXT_SUFFIXES = (".txt", ".md", ".markdown")


class PayloadTooLarge(AppError):
    status_code = 413
    code = "payload_too_large"


class UnsupportedMediaType(AppError):
    status_code = 415
    code = "unsupported_media_type"


class UnreadableDocument(AppError):
    status_code = 422
    code = "unreadable_document"


def safe_filename(name: str | None) -> str:
    base = re.split(r"[\\/]", name or "upload")[-1]
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", base).strip(" .") or "upload"
    return cleaned[:255]


def sniff(data: bytes, filename: str) -> str:
    """Decide the type from content, not from the client's declared Content-Type."""
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    if filename.lower().endswith(TEXT_SUFFIXES) and b"\x00" not in data:
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            pass
        else:
            return "text/plain"
    raise UnsupportedMediaType("Only text-based PDF, .txt, and .md files are supported")


@dataclass(frozen=True)
class IngestResult:
    upload: Upload
    created: bool


def validate_upload(data: bytes, filename: str | None, max_bytes: int) -> tuple[str, str, str]:
    """Validate upload bytes in memory without holding a database connection."""
    if len(data) > max_bytes:
        raise PayloadTooLarge(f"Uploads are limited to {max_bytes // 1_000_000} MB")
    if not data:
        raise UnreadableDocument("The file is empty")
    name = safe_filename(filename)
    media_type = sniff(data, name)
    digest = hashlib.sha256(data).hexdigest()
    return name, media_type, digest


def extract_upload_document(data: bytes, media_type: str) -> ExtractedDocument:
    """CPU-bound document extraction, intended to run with no DB connection checked out."""
    return extract_pdf(data) if media_type == "application/pdf" else extract_plain(data.decode("utf-8"))


def record_rejected_upload(
    db: Session,
    principal: Principal,
    workspace_id: uuid.UUID,
    *,
    reason: str,
    digest: str,
) -> None:
    audit(
        db,
        "upload.rejected",
        actor_user_id=principal.user_id,
        workspace_id=workspace_id,
        details={"reason": reason, "sha256": digest},
    )
    db.commit()


def ingest_upload(
    db: Session,
    store: ObjectStore,
    principal: Principal,
    workspace_id: uuid.UUID,
    *,
    filename: str | None,
    data: bytes,
    max_bytes: int,
    extracted: ExtractedDocument | None = None,
) -> IngestResult:
    name, media_type, digest = validate_upload(data, filename, max_bytes)

    existing = db.scalar(select(Upload).where(Upload.workspace_id == workspace_id, Upload.sha256 == digest))
    if existing is not None:
        if store.keeps_files and not store.exists(existing.object_key):
            # The stored original was lost (an ephemeral disk) while the extracted text in
            # Postgres is intact. Uploading the same file again restores it.
            store.put(existing.object_key, data)
            log.warning("restored a missing stored original", extra={"upload_id": str(existing.id)})
        return IngestResult(existing, created=False)

    if extracted is None:
        try:
            document: ExtractedDocument = extract_upload_document(data, media_type)
        except ExtractionError as exc:
            record_rejected_upload(db, principal, workspace_id, reason=exc.reason, digest=digest)
            raise UnreadableDocument(f"Document rejected: {exc.reason.replace('_', ' ')}") from exc
    else:
        document = extracted

    upload = Upload(
        workspace_id=workspace_id,
        created_by=principal.user_id,
        filename=name,
        title=document.title,
        media_type=media_type,
        size_bytes=len(data),
        sha256=digest,
        object_key=f"uploads/{workspace_id}/{digest}",
        pages=document.pages,
        text_chars=len(document.text),
    )
    db.add(upload)
    db.flush()
    chunk_rows: list[dict[str, object]] = []
    for segment in document.segments:
        for number, passage in enumerate(split_passages(segment.text, limit=None), 1):
            locator = f"{segment.locator}, passage {number}" if segment.locator else f"passage {number}"
            chunk_rows.append(
                {
                    "upload_id": upload.id,
                    "chunk_index": len(chunk_rows),
                    "workspace_id": workspace_id,
                    "locator": locator,
                    "text": passage,
                }
            )
    if chunk_rows:
        db.execute(insert(UploadChunk), chunk_rows)
    store.put(upload.object_key, data)
    audit(
        db,
        "upload.create",
        actor_user_id=principal.user_id,
        workspace_id=workspace_id,
        target=str(upload.id),
        details={"bytes": len(data), "chunks": len(chunk_rows)},
    )
    db.commit()
    return IngestResult(upload, created=True)


@dataclass(frozen=True)
class ChunkHit:
    upload_id: uuid.UUID
    chunk_index: int
    filename: str
    title: str | None
    locator: str | None
    text: str
    rank: float


def search_chunks(
    db: Session, workspace_id: uuid.UUID, query: str, limit: int = 5, *, match_any: bool = False
) -> list[ChunkHit]:
    """Workspace-scoped full-text search. The workspace filter is applied in SQL before
    ranking, so other workspaces' documents are never candidates (FR-01).

    `match_any` ORs the query's words (for natural-language research questions, where
    requiring every word would miss relevant passages); ranking still favours passages that
    match more of them. User searches keep web-search semantics (all words)."""
    if match_any:
        words = re.findall(r"[A-Za-z0-9]+", query)[:32]
        if not words:
            return []
        query = " or ".join(words)
    tsquery = func.websearch_to_tsquery(text("'english'"), query)
    rank = func.ts_rank_cd(UploadChunk.tsv, tsquery)
    rows = db.execute(
        select(
            UploadChunk.upload_id,
            UploadChunk.chunk_index,
            Upload.filename,
            Upload.title,
            UploadChunk.locator,
            UploadChunk.text,
            rank.label("rank"),
        )
        .join(Upload, Upload.id == UploadChunk.upload_id)
        .where(UploadChunk.workspace_id == workspace_id, UploadChunk.tsv.op("@@")(tsquery))
        .order_by(rank.desc(), UploadChunk.upload_id, UploadChunk.chunk_index)
        .limit(limit)
    ).all()
    return [
        ChunkHit(upload_id, chunk_index, filename, title, locator, text_, float(r))
        for upload_id, chunk_index, filename, title, locator, text_, r in rows
    ]


WHOLE_DOCUMENT_PASSAGES = 25


def with_short_documents_whole(
    db: Session, workspace_id: uuid.UUID, hits: list[ChunkHit], max_passages: int = WHOLE_DOCUMENT_PASSAGES
) -> list[ChunkHit]:
    """For a matching document of at most `max_passages` passages (a resume, a project report),
    return all of its passages in order instead of only the matching ones, so nothing between
    two headings is missing (ADR 0031). Longer documents keep their best-ranked passages.
    Documents keep their rank order."""
    if not hits:
        return []
    ordered_ids: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    first_hit: dict[uuid.UUID, ChunkHit] = {}
    hits_by_id: dict[uuid.UUID, list[ChunkHit]] = {}
    for hit in hits:
        hits_by_id.setdefault(hit.upload_id, []).append(hit)
        if hit.upload_id not in seen:
            seen.add(hit.upload_id)
            ordered_ids.append(hit.upload_id)
            first_hit[hit.upload_id] = hit
    counts = dict(
        db.execute(
            select(UploadChunk.upload_id, func.count())
            .join(Upload, Upload.id == UploadChunk.upload_id)
            .where(Upload.workspace_id == workspace_id, UploadChunk.upload_id.in_(ordered_ids))
            .group_by(UploadChunk.upload_id)
        ).all()
    )
    short_ids = [uid for uid in ordered_ids if (cnt := counts.get(uid)) is not None and cnt <= max_passages]
    chunks_by_id: dict[uuid.UUID, list[tuple[uuid.UUID, int, str | None, str]]] = {}
    if short_ids:
        for upload_id, chunk_index, locator, text_ in db.execute(
            select(
                UploadChunk.upload_id,
                UploadChunk.chunk_index,
                UploadChunk.locator,
                UploadChunk.text,
            )
            .where(UploadChunk.upload_id.in_(short_ids))
            .order_by(UploadChunk.upload_id, UploadChunk.chunk_index)
        ).all():
            chunks_by_id.setdefault(upload_id, []).append((upload_id, chunk_index, locator, text_))
    out: list[ChunkHit] = []
    for uid in ordered_ids:
        if uid in chunks_by_id:
            hit = first_hit[uid]
            out += [
                ChunkHit(u_id, c_idx, hit.filename, hit.title, loc, txt, hit.rank)
                for u_id, c_idx, loc, txt in chunks_by_id[uid]
            ]
        else:
            out += hits_by_id[uid]
    return out


_SENTENCE_FINAL = re.compile(r"[.!?:;\"\u201d)\]]$")


def _page(locator: str | None) -> str | None:
    """'page 2, passage 3' -> 'page 2'; 'passage 3' -> None."""
    if not locator:
        return None
    head = locator.rsplit(", passage ", 1)[0]
    return None if head.startswith("passage ") else head


def rechunk_upload(db: Session, upload: Upload) -> tuple[int, int]:
    """Rebuild a document's passages with sentence-aware chunking from its stored passages
    (the original file is not needed, ADR 0031). Passages of one page are re-joined first:
    with a space where the old chunker had cut inside a sentence, with a line break where a
    passage had ended a sentence. Returns (passages before, passages after)."""
    old = db.execute(
        select(UploadChunk.locator, UploadChunk.text)
        .where(UploadChunk.upload_id == upload.id)
        .order_by(UploadChunk.chunk_index)
    ).all()
    pages: list[tuple[str | None, str]] = []
    for locator, text_ in old:
        page = _page(locator)
        if pages and pages[-1][0] == page:
            previous = pages[-1][1]
            joiner = "\n" if _SENTENCE_FINAL.search(previous.rstrip()) else " "
            pages[-1] = (page, previous + joiner + text_)
        else:
            pages.append((page, text_))
    new_rows: list[dict[str, object]] = []
    for page, text_ in pages:
        for number, passage in enumerate(split_passages(text_, limit=None), 1):
            new_rows.append(
                {
                    "upload_id": upload.id,
                    "chunk_index": len(new_rows),
                    "workspace_id": upload.workspace_id,
                    "locator": f"{page}, passage {number}" if page else f"passage {number}",
                    "text": passage,
                }
            )
    db.execute(delete(UploadChunk).where(UploadChunk.upload_id == upload.id))
    if new_rows:
        db.execute(insert(UploadChunk), new_rows)
    db.flush()
    return len(old), len(new_rows)


def rechunk_workspace(db: Session, workspace_id: uuid.UUID) -> tuple[int, int, int]:
    """Bulk re-chunk every upload in a workspace in 3 SQL round-trips (SELECT, DELETE, INSERT)
    instead of 3 round-trips per document."""
    upload_ids = db.scalars(select(Upload.id).where(Upload.workspace_id == workspace_id)).all()
    if not upload_ids:
        return 0, 0, 0
    old_chunks = db.execute(
        select(UploadChunk.upload_id, UploadChunk.locator, UploadChunk.text)
        .where(UploadChunk.workspace_id == workspace_id)
        .order_by(UploadChunk.upload_id, UploadChunk.chunk_index)
    ).all()
    by_upload: dict[uuid.UUID, list[tuple[str | None, str]]] = {}
    for upload_id, locator, text_ in old_chunks:
        by_upload.setdefault(upload_id, []).append((locator, text_))
    new_rows: list[dict[str, object]] = []
    for uid in upload_ids:
        pages: list[tuple[str | None, str]] = []
        for locator, text_ in by_upload.get(uid, ()):
            page = _page(locator)
            if pages and pages[-1][0] == page:
                previous = pages[-1][1]
                joiner = "\n" if _SENTENCE_FINAL.search(previous.rstrip()) else " "
                pages[-1] = (page, previous + joiner + text_)
            else:
                pages.append((page, text_))
        index = 0
        for page, text_ in pages:
            for number, passage in enumerate(split_passages(text_, limit=None), 1):
                new_rows.append(
                    {
                        "upload_id": uid,
                        "chunk_index": index,
                        "workspace_id": workspace_id,
                        "locator": f"{page}, passage {number}" if page else f"passage {number}",
                        "text": passage,
                    }
                )
                index += 1
    db.execute(delete(UploadChunk).where(UploadChunk.workspace_id == workspace_id))
    if new_rows:
        db.execute(insert(UploadChunk), new_rows)
    db.flush()
    return len(upload_ids), len(old_chunks), len(new_rows)


def short_documents(
    db: Session, workspace_id: uuid.UUID, max_passages: int = WHOLE_DOCUMENT_PASSAGES
) -> list[ChunkHit]:
    """All passages of the workspace's short documents (at most `max_passages` each, and at most
    `max_passages` in total), newest document first. Used when a brief allows uploaded documents
    but full-text search matched none of the question's words (ADR 0033)."""
    if max_passages <= 0:
        return []
    counts = (
        select(UploadChunk.upload_id, func.count().label("n"))
        .where(UploadChunk.workspace_id == workspace_id)
        .group_by(UploadChunk.upload_id)
        .subquery()
    )
    uploads = db.execute(
        select(Upload.id, Upload.filename, Upload.title, counts.c.n)
        .join(counts, counts.c.upload_id == Upload.id)
        .where(Upload.workspace_id == workspace_id, counts.c.n <= max_passages)
        .order_by(Upload.created_at.desc(), Upload.id.desc())
        .limit(max_passages)
    ).all()
    selected: list[tuple[uuid.UUID, str, str | None]] = []
    total = 0
    for upload_id, filename, title, count in uploads:
        n = int(count)
        if total + n > max_passages:
            break
        selected.append((upload_id, filename, title))
        total += n
    if not selected:
        return []
    selected_ids = [uid for uid, _, _ in selected]
    chunks_by_id: dict[uuid.UUID, list[tuple[int, str | None, str]]] = {}
    for upload_id, chunk_index, locator, text_ in db.execute(
        select(
            UploadChunk.upload_id,
            UploadChunk.chunk_index,
            UploadChunk.locator,
            UploadChunk.text,
        )
        .where(UploadChunk.upload_id.in_(selected_ids))
        .order_by(UploadChunk.upload_id, UploadChunk.chunk_index)
    ).all():
        chunks_by_id.setdefault(upload_id, []).append((chunk_index, locator, text_))
    out: list[ChunkHit] = []
    for upload_id, filename, title in selected:
        for chunk_index, locator, text_ in chunks_by_id.get(upload_id, ()):
            out.append(ChunkHit(upload_id, chunk_index, filename, title, locator, text_, 0.0))
    return out
