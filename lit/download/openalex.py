"""Find open-access PDF locations and optionally fetch an OpenAlex-hosted copy."""
from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote, unquote

import requests

from lit.core.config import load as get_config
from lit.core.crossref import _strip_doi_prefix
from lit.download.open_access import OpenAccessResult, download_directory, download_pdf, web_url

logger = logging.getLogger(__name__)

_API_URL = "https://api.openalex.org/works"
_CONTENT_URL = re.compile(r"https://content\.openalex\.org/works/W\d+\.pdf")


def _lookup(doi: str, api_key: str) -> dict | None:
    url = f"{_API_URL}/doi:{quote(doi, safe='/')}"
    params = {"select": "doi,locations,best_oa_location,has_content,content_urls"}
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else None
    try:
        response = requests.get(url, params=params, headers=headers, timeout=(5, 15))
        if api_key and response.status_code in {401, 403}:
            response = requests.get(url, params=params, timeout=(5, 15))
        if response.status_code != 200:
            logger.debug("OpenAlex DOI lookup returned HTTP %s", response.status_code)
            return None
        work = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.debug("OpenAlex DOI lookup failed (%s)", type(exc).__name__)
        return None
    return work if isinstance(work, dict) else None


def _record_doi(value: object) -> str:
    return unquote(_strip_doi_prefix(value)).casefold() if isinstance(value, str) else ""


def try_openalex(doi: str, *, accept_pdf: Callable[[Path], bool] | None = None) -> OpenAccessResult:
    """Try origins marked OA, then the optional metered OpenAlex content endpoint."""
    config = get_config(optional=True)
    api_key = os.getenv("OPENALEX_API_KEY", "").strip()
    if not api_key:
        api_key = str((config.get("openalex") or {}).get("api_key") or "").strip()

    work = _lookup(doi, api_key)
    if work is None:
        return OpenAccessResult()

    locations = [location for location in work.get("locations") or [] if isinstance(location, dict)]
    work_dois = {_record_doi(location.get("doi")) for location in locations}
    work_dois.add(_record_doi(work.get("doi")))
    if _record_doi(doi) not in work_dois:
        logger.debug("OpenAlex response did not identify the requested DOI")
        return OpenAccessResult()

    best = work.get("best_oa_location")
    candidates = [best] if isinstance(best, dict) and best.get("is_oa") is not False else []
    candidates.extend(location for location in locations if location.get("is_oa") is True)
    landing_urls = tuple(dict.fromkeys(
        url for location in candidates if (url := web_url(location.get("landing_page_url")))
    ))
    out_dir = download_directory(config)
    attempted_urls = set()
    for location in candidates:
        url = web_url(location.get("pdf_url"))
        if not url or url in attempted_urls:
            continue
        attempted_urls.add(url)
        pdf_path = download_pdf(url, doi, out_dir, "openalex")
        if pdf_path and (not accept_pdf or accept_pdf(pdf_path)):
            return OpenAccessResult(pdf_path, "OpenAlex OA", location.get("version"), landing_urls, True)

    hosted_url = (work.get("content_urls") or {}).get("pdf")
    has_content = (work.get("has_content") or {}).get("pdf")
    if api_key and has_content and isinstance(hosted_url, str) and _CONTENT_URL.fullmatch(hosted_url):
        pdf_path = download_pdf(hosted_url, doi, out_dir, "openalex_hosted", api_key=api_key)
        if pdf_path and (not accept_pdf or accept_pdf(pdf_path)):
            return OpenAccessResult(pdf_path, "OpenAlex hosted PDF", landing_urls=landing_urls, lookup_succeeded=True)

    return OpenAccessResult(landing_urls=landing_urls, lookup_succeeded=True)
