"""Find and download public PDF copies listed by OpenAlex."""
from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, unquote

import requests

from lit.core.config import load as get_config
from lit.core.crossref import _strip_doi_prefix
from lit.download.open_access import OpenAccessResult, download_directory, download_pdf, web_url

logger = logging.getLogger(__name__)

_API_URL = "https://api.openalex.org/works"


def _lookup(doi: str, api_key: str) -> tuple[dict | None, str | None]:
    url = f"{_API_URL}/doi:{quote(doi, safe='/')}"
    params = {"select": "doi,locations,best_oa_location"}
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
    try:
        response = requests.get(url, params=params, headers=headers, timeout=(5, 15))
        if api_key and response.status_code in {401, 403}:
            response = requests.get(url, params=params, timeout=(5, 15))
        if response.status_code == 404:
            return None, None
        if response.status_code != 200:
            logger.debug("OpenAlex DOI lookup returned HTTP %s", response.status_code)
            return None, f"OpenAlex lookup returned HTTP {response.status_code}."
        work = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.debug("OpenAlex DOI lookup failed (%s)", type(exc).__name__)
        return None, "OpenAlex lookup could not be completed."
    if not isinstance(work, dict):
        return None, "OpenAlex returned an invalid work record."
    return work, None


def _record_doi(value: object) -> str:
    return unquote(_strip_doi_prefix(value)).casefold() if isinstance(value, str) else ""


def try_openalex(
    doi: str, *, accept_pdf: Callable[[Path], bool] | None = None, output_dir: Path | None = None,
) -> OpenAccessResult:
    """Try only the locations that OpenAlex explicitly marks as OA."""
    config = get_config(optional=True)
    api_key = os.getenv("OPENALEX_API_KEY", "").strip()
    if not api_key:
        api_key = str((config.get("openalex") or {}).get("api_key") or "").strip()

    work, error = _lookup(doi, api_key)
    if work is None:
        return OpenAccessResult(lookup_error=error)

    raw_locations = work.get("locations")
    if not isinstance(raw_locations, list):
        raw_locations = []
    locations = [location for location in raw_locations if isinstance(location, dict)]
    work_dois = {_record_doi(location.get("doi")) for location in locations}
    work_dois.add(_record_doi(work.get("doi")))
    if _record_doi(doi) not in work_dois:
        logger.debug("OpenAlex response did not identify the requested DOI")
        return OpenAccessResult(lookup_error="OpenAlex returned a work with a different DOI.")

    best = work.get("best_oa_location")
    candidates = [best] if isinstance(best, dict) and best.get("is_oa") is True else []
    candidates.extend(location for location in locations if location.get("is_oa") is True)
    landing_urls = tuple(dict.fromkeys(
        url for location in candidates if (url := web_url(location.get("landing_page_url")))
    ))
    out_dir = output_dir if output_dir is not None else download_directory(config)
    attempted_urls = set()
    for location in candidates:
        url = web_url(location.get("pdf_url"))
        if not url or url in attempted_urls:
            continue
        attempted_urls.add(url)
        pdf_path = download_pdf(url, doi, out_dir, "openalex", accept_pdf=accept_pdf)
        if pdf_path:
            return OpenAccessResult(pdf_path, "OpenAlex OA", location.get("version"), landing_urls, True)

    return OpenAccessResult(landing_urls=landing_urls, lookup_succeeded=True)
