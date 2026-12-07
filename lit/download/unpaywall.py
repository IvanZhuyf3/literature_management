"""Find and download public PDF copies listed by Unpaywall."""
from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import requests

from lit.core.config import load as get_config
from lit.download.open_access import OpenAccessResult, download_directory, download_pdf, web_url

logger = logging.getLogger(__name__)

_UNPAYWALL_API = "https://api.unpaywall.org/v2"


def try_unpaywall_with_details(
    doi: str, *, accept_pdf: Callable[[Path], bool] | None = None, output_dir: Path | None = None,
) -> OpenAccessResult:
    doi = doi.strip()
    if not doi:
        return OpenAccessResult()

    config = get_config(optional=True)
    email = os.getenv("UNPAYWALL_EMAIL", "").strip()
    if not email:
        email = str((config.get("unpaywall") or {}).get("email") or "").strip()
    if not email:
        logger.debug("Unpaywall lookup skipped because no contact email is configured")
        return OpenAccessResult()

    try:
        response = requests.get(
            f"{_UNPAYWALL_API}/{quote(doi, safe='/')}",
            params={"email": email},
            timeout=(5, 15),
        )
        if response.status_code == 404:
            return OpenAccessResult()
        if response.status_code != 200:
            logger.debug("Unpaywall DOI lookup returned HTTP %s", response.status_code)
            return OpenAccessResult(lookup_error=f"Unpaywall lookup returned HTTP {response.status_code}.")
        data = response.json()
    except (requests.RequestException, ValueError) as exc:
        logger.debug("Unpaywall DOI lookup failed (%s)", type(exc).__name__)
        return OpenAccessResult(lookup_error="Unpaywall lookup could not be completed.")

    if not isinstance(data, dict) or str(data.get("doi", "")).casefold() != doi.casefold():
        logger.debug("Unpaywall response did not identify the requested DOI")
        return OpenAccessResult(lookup_error="Unpaywall returned a work with a different DOI.")

    if data.get("is_oa") is False:
        return OpenAccessResult(lookup_succeeded=True)

    locations = data.get("oa_locations")
    candidates = [data.get("best_oa_location"), *(locations if isinstance(locations, list) else [])]
    candidates = [location for location in candidates if isinstance(location, dict)]
    landing_urls = tuple(dict.fromkeys(
        url for location in candidates if (url := web_url(location.get("url_for_landing_page")))
    ))
    out_dir = output_dir if output_dir is not None else download_directory(config)
    attempted_urls = set()
    for location in candidates:
        url = web_url(location.get("url_for_pdf"))
        if not url or url in attempted_urls:
            continue
        attempted_urls.add(url)
        pdf_path = download_pdf(url, doi, out_dir, "unpaywall", accept_pdf=accept_pdf)
        if pdf_path:
            return OpenAccessResult(pdf_path, "Unpaywall", location.get("version"), landing_urls, True)

    return OpenAccessResult(landing_urls=landing_urls, lookup_succeeded=True)
