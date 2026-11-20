"""Fetch directly available PDFs and return unresolved papers to the agent."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote, unquote

from lit.batch.common import batch_download, collect_missing
from lit.core import config
from lit.core import zotero as zot
from lit.core.crossref import _strip_doi_prefix
from lit.core.pdf_identity import verify_pdf
from lit.core.zotero_local import LocalZotero, ZoteroLocalError, ZoteroLocalUnavailable
from lit.download.quick_download import CONNECTOR_STAGE, run_with_details


def _web_pdf_path(item_key: str) -> tuple[str | None, Path | None]:
    storage_path = config.storage_path()
    pending_key = None
    for child in zot.get_children(item_key, strict=True):
        data = child.get("data", {})
        child_key = child.get("key")
        if not child_key or data.get("contentType") != "application/pdf" or data.get("deleted"):
            continue
        pending_key = pending_key or child_key
        filename = data.get("filename")
        if storage_path and filename and Path(filename).name == filename:
            path = Path(storage_path) / child_key / filename
            if path.is_file():
                return child_key, path
    return pending_key, None


def run_single(doi: str, item_key: str | None = None) -> dict:
    """Return a verified attachment, a local file awaiting attachment, or a handoff."""
    doi = _strip_doi_prefix(unquote(doi)).strip().casefold()
    result = {"doi": doi, "item_key": None, "att_key": None,
              "url": f"https://doi.org/{quote(doi, safe='/')}"}
    requested_item_key = item_key
    verified_item_key = None
    metadata_status = "unavailable"
    library = None
    use_web = False
    lookup_error = None
    existing_key = existing_path = None
    title = ""
    publication_date = None

    try:
        local = LocalZotero.from_config()
        item_key = requested_item_key or local.find_by_doi(doi)
        if item_key:
            item = local.check_item(item_key, doi)
            verified_item_key = item_key
            metadata_status = "present"
            data = item.get("data", item)
            title = data.get("title") or ""
            publication_date = data.get("date")
            existing = local.inspect_pdf(item_key)
            if existing:
                existing_key, existing_path = existing.attachment_key, existing.path
            library = local
        else:
            metadata_status = "missing"
    except ZoteroLocalUnavailable as exc:
        lookup_error = str(exc)
        if config.has_web_credentials():
            try:
                item_key = requested_item_key or zot.find_by_doi(doi)
                item = zot.fetch_item(item_key) if item_key else None
                data = (item or {}).get("data", {})
                web_doi = _strip_doi_prefix(unquote(data.get("DOI") or "")).strip().casefold()
                if item and not data.get("deleted") and web_doi == doi:
                    verified_item_key = item_key
                    metadata_status = "present"
                    title = data.get("title") or ""
                    publication_date = data.get("date")
                    existing_key, existing_path = _web_pdf_path(item_key)
                    use_web = True
                    lookup_error = None
                elif item and requested_item_key:
                    return {**result, "status": "failed", "metadata_status": "unavailable",
                            "error": "The requested Zotero item does not match the DOI in the target library."}
            except Exception as exc:
                lookup_error = f"Zotero Web API lookup failed ({type(exc).__name__})."
    except ZoteroLocalError as exc:
        return {**result, "status": "failed", "metadata_status": metadata_status, "error": str(exc)}

    result.update(item_key=verified_item_key, att_key=existing_key, metadata_status=metadata_status)
    if title:
        result["title"] = title
    if existing_path:
        error = verify_pdf(existing_path, doi, title)
        if error:
            return {**result, "status": "attachment_pending", "pdf_path": str(existing_path), "error": error}
        return {**result, "status": "already_has", "pdf_path": str(existing_path)}

    checked_paths = {}

    def accept_pdf(path: Path) -> bool:
        checked_paths[path] = verify_pdf(path, doi, title)
        return checked_paths[path] is None

    def use_crossref_title(value: str) -> None:
        nonlocal title
        title = value
        result["title"] = title

    found = run_with_details(
        doi, year=publication_date, accept_pdf=accept_pdf,
        report_title=use_crossref_title if not title else None,
    )
    pending_sources = found.pending_sources
    if verified_item_key:
        pending_sources = tuple(source for source in pending_sources if source != CONNECTOR_STAGE)
    result.update(source=found.source, version=found.version, landing_urls=found.landing_urls,
                  pending_sources=pending_sources, publication_year=found.publication_year,
                  publication_year_status=found.publication_year_status)
    rejected = [{"pdf_path": str(path), "error": reason} for path, reason in checked_paths.items() if reason]
    if rejected:
        result["rejected_pdfs"] = rejected
    if not found.pdf_path:
        result["status"] = "attachment_pending" if existing_key else "needs_browser"
        if lookup_error:
            result["error"] = lookup_error
        return result

    result["pdf_path"] = str(found.pdf_path)
    error = checked_paths[found.pdf_path] if found.pdf_path in checked_paths else verify_pdf(found.pdf_path, doi, title)
    if error:
        return {**result, "status": "failed", "error": error}
    if not verified_item_key:
        result.update(status="attachment_pending", pending_sources=(CONNECTOR_STAGE,))
        if lookup_error:
            result["error"] = lookup_error
        return result

    try:
        if library:
            attachment_key = library.attach_pdf(verified_item_key, found.pdf_path)
            return {**result, "status": "attached", "att_key": attachment_key}
        if use_web:
            attachment_key = zot.attach_pdf(verified_item_key, found.pdf_path, strict=True)
            resolved_key, resolved_path = _web_pdf_path(verified_item_key)
            if attachment_key == resolved_key and resolved_path and not verify_pdf(resolved_path, doi, title):
                return {**result, "status": "attached", "att_key": attachment_key}
            result["att_key"] = attachment_key or existing_key
    except ZoteroLocalError as exc:
        lookup_error = str(exc)
    except Exception as exc:
        lookup_error = f"Zotero upload failed ({type(exc).__name__})."
    return {**result, "status": "attachment_pending",
            "error": lookup_error or "The PDF is ready. Verify the attachment in Zotero after syncing."}


def run(
    collection: str,
    parent: str = "People",
    limit: int | None = None,
) -> dict:
    """批量快速下载。"""
    papers, stats = collect_missing(collection, parent)
    if not papers:
        return stats
    return batch_download(papers, stats, run_single, limit)
