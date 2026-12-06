"""Receipt attachments stored privately on local disk (never under a public URL).
Files are served only through an authenticated, household-checked endpoint."""

from __future__ import annotations

import hashlib
import logging
import uuid
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import NotFound, ValidationFailed
from app.core.storage import ObjectNotFound, storage
from app.core.timeutils import utcnow
from app.models import Receipt
from app.services import abac_service, audit_service, expense_service
from app.services.rbac_service import AuthContext

log = logging.getLogger("app.receipts")

ALLOWED = {"image/jpeg": ".jpg", "image/png": ".png", "application/pdf": ".pdf"}
EXTENSIONS = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".pdf": "application/pdf"}


def sniff(data: bytes) -> str | None:
    """Detect the real file type from magic bytes (never trust the client's content type)."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def _safe_name(name: str) -> str:
    name = Path(name or "receipt").name
    keep = "".join(c for c in name if c.isalnum() or c in "._- ")[:120].strip()
    return keep or "receipt"


def _key(household_id: int, stored: str) -> str:
    return f"receipts/household_{household_id}/{stored[:2]}/{stored}"


async def upload(db: AsyncSession, ctx: AuthContext, expense_id: int, filename: str, data: bytes, ip: str = "") -> Receipt:
    e = await expense_service.get(db, ctx, expense_id, "view")
    abac_service.authorize(ctx, abac_service.Resource(type="receipt", household_id=e.household_id,
                                                      owner_id=e.created_by_id), "upload")
    max_bytes = get_settings().max_receipt_mb * 1024 * 1024
    if not data:
        raise ValidationFailed("The file is empty.")
    if len(data) > max_bytes:
        raise ValidationFailed(f"The file is too large (maximum {get_settings().max_receipt_mb} MB).")
    ext = Path(filename or "").suffix.lower()
    if ext not in EXTENSIONS:
        raise ValidationFailed("Only JPG, JPEG, PNG and PDF files are allowed.")
    real = sniff(data)
    if real is None or real != EXTENSIONS[ext]:
        log.warning("Rejected receipt upload with mismatched content (%s) by user %s", filename, ctx.user.user_id)
        raise ValidationFailed("The file content does not match its type. Only JPG, PNG and PDF are allowed.")
    stored = f"{uuid.uuid4().hex}{ALLOWED[real]}"
    await storage().put(_key(e.household_id, stored), data, real)
    r = Receipt(expense_id=e.id, household_id=e.household_id, original_filename=_safe_name(filename),
                stored_filename=stored, content_type=real, size_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(), uploaded_by_id=ctx.user.id, uploaded_at=utcnow())
    db.add(r)
    await db.flush()
    audit_service.log(db, "receipt.upload", actor=ctx.user, entity_type="receipt", entity_id=r.id, ip=ip,
                      details={"expense_id": e.id, "size": len(data)})
    await db.commit()
    return r


async def get_for_download(db: AsyncSession, ctx: AuthContext, receipt_id: int) -> tuple[Receipt, bytes]:
    r = await db.get(Receipt, receipt_id)
    if r is None or r.deleted_at is not None:
        raise NotFound("Receipt not found.")
    abac_service.authorize(ctx, abac_service.Resource(type="receipt", household_id=r.household_id), "view", hide=True)
    try:
        data = await storage().get(_key(r.household_id, r.stored_filename))
    except ObjectNotFound:
        log.error("Receipt object missing in storage: receipt %s", r.id)
        raise NotFound("Receipt file is missing.")
    return r, data


async def delete(db: AsyncSession, ctx: AuthContext, receipt_id: int, ip: str = "") -> None:
    r = await db.get(Receipt, receipt_id)
    if r is None or r.deleted_at is not None:
        raise NotFound("Receipt not found.")
    e = await expense_service.get(db, ctx, r.expense_id, "view")
    abac_service.authorize(ctx, abac_service.Resource(type="receipt", household_id=e.household_id,
                                                      owner_id=e.created_by_id), "delete", hide=True)
    r.deleted_at = utcnow()  # object kept in storage (backups/audit); hidden from the app
    audit_service.log(db, "receipt.delete", actor=ctx.user, entity_type="receipt", entity_id=r.id, ip=ip)
    await db.commit()
