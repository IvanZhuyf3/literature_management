"""Hand off missing papers to a browser or attach an explicit local PDF."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from lit.core.pdf_identity import verify_pdf
from lit.core.zotero_local import LocalZotero, ZoteroLocalError, ZoteroLocalUnavailable, is_pdf_file


def browser_handoff(doi: str, item_key: str | None) -> dict:
    """Describe the next step for a known DOI and its Zotero item key."""
    doi = doi.strip()
    return {
        "doi": doi,
        "url": f"https://doi.org/{quote(doi, safe='/')}",
        "item_key": item_key,
        "att_key": None,
        "status": "needs_browser" if item_key else "not_in_zotero",
    }


def _check_attachment(
    local: LocalZotero,
    doi: str,
    item_key: str,
    pdf_path: str | Path | None = None,
    title: str = "",
) -> dict:
    result = browser_handoff(doi, item_key)
    try:
        existing = local.inspect_pdf(item_key)
        if existing is not None:
            result["att_key"] = existing.attachment_key
            if existing.path is not None:
                existing_error = verify_pdf(existing.path, doi, title)
                result.update(status="attachment_pending" if existing_error else "already_has",
                              pdf_path=str(existing.path))
                if existing_error:
                    result["error"] = existing_error
                return result
            if pdf_path is None:
                result["status"] = "attachment_pending"
                return result

        if pdf_path is not None:
            path = Path(pdf_path).expanduser().resolve()
            result["pdf_path"] = str(path)
            if not is_pdf_file(path):
                raise ZoteroLocalError(f"无法读取有效 PDF 文件：{path}")
            error = verify_pdf(path, doi, title)
            if error:
                raise ZoteroLocalError(error)
            att_key = local.attach_pdf(item_key, path)
            result.update(status="attached", att_key=att_key)
    except (OSError, ZoteroLocalError) as exc:
        result.update(status="failed", error=str(exc))
    return result


def run_single(
    doi: str,
    item_key: str | None = None,
    *,
    pdf_path: str | Path | None = None,
) -> dict:
    """Check the target in Zotero Desktop, then return or attach the PDF."""
    doi = doi.strip()
    title = ""
    try:
        local = LocalZotero.from_config()
        item_key = item_key or local.find_by_doi(doi)
        if item_key is not None:
            item = local.check_item(item_key, doi)
            title = item["data"].get("title") or ""
    except ZoteroLocalUnavailable as exc:
        return {**browser_handoff(doi, item_key), "status": "failed", "metadata_status": "unavailable", "error": str(exc)}
    except ZoteroLocalError as exc:
        return {**browser_handoff(doi, item_key), "status": "failed", "error": str(exc)}

    if item_key is None:
        return browser_handoff(doi, None)
    return _check_attachment(local, doi, item_key, pdf_path, title)


def run(collection: str, parent: str = "People", limit: int | None = None) -> dict:
    """List a collection's unresolved PDFs for browser handoff or Zotero sync."""
    result = {
        "status": "ok",
        "collection": collection,
        "collection_key": None,
        "results": [],
        "already_have": 0,
        "skipped_no_doi": 0,
        "total": 0,
    }
    try:
        local = LocalZotero.from_config()
        collection_key = local.find_collection(collection, parent)
        if collection_key is None:
            raise ZoteroLocalError(f"Zotero 资料库中找不到 collection：{collection}")
        result["collection_key"] = collection_key
        items = local.collection_items(collection_key)
    except ZoteroLocalError as exc:
        return {**result, "status": "failed", "error": str(exc)}

    for item in items:
        if limit is not None and len(result["results"]) >= limit:
            break
        data = item["data"]
        doi = (data.get("DOI") or "").strip()
        if not doi:
            result["skipped_no_doi"] += 1
            continue
        result["total"] += 1
        state = _check_attachment(local, doi, item["key"], title=data.get("title") or "")
        if state["status"] == "already_has":
            result["already_have"] += 1
        else:
            result["results"].append(state)
            if state["status"] == "failed":
                result["status"] = "failed"
    return result
