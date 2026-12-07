"""Read the active Zotero library and attach verified PDFs through Zotero 10."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import file_digest, sha256
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit
from urllib.request import url2pathname

import requests

from lit.core import config
from lit.core.crossref import _strip_doi_prefix

_ORIGIN = "http://127.0.0.1:23119"
_WRITE_KEY_ENV = "LIT_ZOTERO_LOCAL_API_KEY"
_KEY_PATTERN = re.compile(r"[A-Z0-9]{8}")
_STAGED_KEY_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_NON_BIBLIOGRAPHIC_TYPES = {"annotation", "attachment", "note"}
_FILE_MODES = {"imported_file", "imported_url", "linked_file"}


class ZoteroLocalError(RuntimeError):
    """The local library could not be read or updated."""


class ZoteroLocalUnavailable(ZoteroLocalError):
    """The desktop API cannot be reached or local API access is disabled."""


@dataclass(frozen=True)
class LocalPDF:
    attachment_key: str
    path: Path | None


def is_pdf_file(path: Path) -> bool:
    """Check the physical file for a PDF header."""
    try:
        with Path(path).open("rb") as stream:
            return stream.read(5) == b"%PDF-"
    except OSError:
        return False


def _object_key(key: str) -> str:
    if not isinstance(key, str) or not _KEY_PATTERN.fullmatch(key):
        raise ZoteroLocalError("Expected an eight-character Zotero item or collection key.")
    return key


def _normalize_doi(doi: str) -> str:
    return _strip_doi_prefix(unquote(doi).lower()).strip()


def _item_doi(item_data: dict) -> str:
    doi = item_data.get("DOI", "")
    if not doi:
        match = re.search(r"^\s*doi:[ \t]*(\S+)", item_data.get("extra", ""), re.I | re.M)
        if match:
            doi = match.group(1)
    return _normalize_doi(doi)


def _is_parent(item_data: dict) -> bool:
    return bool(
        item_data.get("itemType")
        and item_data["itemType"] not in _NON_BIBLIOGRAPHIC_TYPES
        and not item_data.get("parentItem")
        and not item_data.get("deleted")
    )


def _staged_key(parent_key: str, md5: str) -> str:
    # Reuse the same attachment if the item was created but the upload was interrupted.
    digest = sha256(f"literature-skill/pdf/{parent_key}/{md5}".encode()).digest()
    return "".join(_STAGED_KEY_ALPHABET[byte & 31] for byte in digest[:8])


class LocalZotero:
    """Use the desktop API for one target library; never treat API errors as misses."""

    def __init__(
        self,
        library_id: str = "0",
        library_type: str = "user",
        write_key: str = "",
        session: requests.Session | None = None,
    ):
        if library_type not in {"user", "group"} or not re.fullmatch(r"[0-9]+", library_id):
            raise ZoteroLocalError("Configure a numeric Zotero library ID and type user or group.")
        self._library = f"/{library_type}s/{library_id}"
        self._write_key = write_key
        self._prompt_for_writes = False
        self._server_id: str | None = None
        self._session = session if session is not None else requests.Session()
        # Keep requests, including credentials and uploaded PDFs, on the local host.
        self._session.trust_env = False

    @classmethod
    def from_config(cls) -> LocalZotero:
        config_path = config.skill_base() / "config.yaml"
        settings = config.load().get("zotero", {}) if config_path.is_file() else {}
        library_id = str(settings.get("library_id") or "0")
        library_type = str(settings.get("library_type") or "user")
        if library_type == "user" and library_id == "YOUR_LIBRARY_ID":
            library_id = "0"
        return cls(library_id, library_type, os.getenv(_WRITE_KEY_ENV, "").strip())

    def allow_write_prompt(self) -> None:
        """Let an explicitly requested write ask Zotero to show its approval dialog."""
        self._prompt_for_writes = True

    def _request_write_key(self) -> str:
        response = self._request(
            "POST", "/local/authorize", json={"appName": "Literature Management"}, expected=(200, 403),
        )
        if response.status_code == 403:
            raise ZoteroLocalError("Zotero did not approve this write.")
        key = self._json(response, dict).get("key")
        if not isinstance(key, str) or not key:
            raise ZoteroLocalError("Zotero did not issue a write key.")
        return key

    def _request(
        self,
        method: str,
        route: str,
        *,
        expected: tuple[int, ...] = (200,),
        write: bool = False,
        headers: dict | None = None,
        **kwargs,
    ) -> requests.Response:
        request_headers = {"Zotero-API-Version": "3"} | (headers or {})
        if self._server_id:
            request_headers["Zotero-Server-ID"] = self._server_id
        if write:
            if not self._server_id:
                raise ZoteroLocalError("Writing through the desktop API requires Zotero 10 or later.")
            key = self._write_key or (self._request_write_key() if self._prompt_for_writes else None)
            if not key:
                raise ZoteroLocalError(
                    f"Use --authorize on a supported save command or set {_WRITE_KEY_ENV} "
                    "to an authorized Zotero desktop API key."
                )
            request_headers["Zotero-API-Key"] = key
        try:
            response = self._session.request(
                method, _ORIGIN + "/api" + route, timeout=(3, 60),
                headers=request_headers, allow_redirects=False, **kwargs,
            )
        except requests.RequestException as exc:
            raise ZoteroLocalUnavailable(
                "Cannot connect to the Zotero desktop API. Confirm Zotero is open and retry."
            ) from exc
        received_id = response.headers.get("Zotero-Server-ID")
        if self._server_id and received_id and received_id != self._server_id:
            raise ZoteroLocalError("The Zotero library changed. Start a new operation.")
        if received_id:
            self._server_id = received_id
        if response.status_code not in expected:
            if response.status_code == 403 and not write:
                raise ZoteroLocalUnavailable(
                    "Zotero desktop API access denied. In Settings → Advanced, enable "
                    "Allow other applications on this computer to communicate with Zotero."
                )
            if response.status_code == 401 and write:
                raise ZoteroLocalError("The Zotero desktop write key is invalid or expired.")
            if response.status_code == 412:
                raise ZoteroLocalError("Zotero changed during the operation. Recheck the item and retry.")
            raise ZoteroLocalError(f"Zotero desktop API returned HTTP {response.status_code}.")
        return response

    @staticmethod
    def _json(response: requests.Response, expected_type: type):
        try:
            data = response.json()
        except ValueError as exc:
            raise ZoteroLocalError("The Zotero desktop API did not return valid JSON.") from exc
        if not isinstance(data, expected_type):
            raise ZoteroLocalError("The Zotero desktop API returned an unexpected response.")
        return data

    def find_by_doi(self, doi: str) -> str | None:
        """Find an exact DOI in the target library, including unsynced Connector saves."""
        doi = _normalize_doi(doi)
        if not doi:
            return None
        # The desktop "fields" mode includes DOI and Extra but skips full-text matching.
        response = self._request(
            "GET", self._library + "/items/top", params={"q": doi, "qmode": "fields"},
        )
        matches = [
            _object_key(item["key"]) for item in self._json(response, list)
            if _is_parent(item["data"]) and _item_doi(item["data"]) == doi
        ]
        if len(matches) > 1:
            raise ZoteroLocalError(f"Multiple Zotero items match this DOI: {', '.join(matches)}.")
        return matches[0] if matches else None

    def check_item(self, item_key: str, doi: str) -> dict:
        """Check that the key selects a non-trashed parent with the expected DOI."""
        item = self._parent_item(item_key)
        if not _normalize_doi(doi) or _item_doi(item["data"]) != _normalize_doi(doi):
            raise ZoteroLocalError(f"Zotero item {item_key} does not match the requested DOI.")
        return item

    def _parent_item(self, item_key: str) -> dict:
        route = f"{self._library}/items/{_object_key(item_key)}"
        response = self._request("GET", route, expected=(200, 404))
        if response.status_code == 404:
            raise ZoteroLocalError(f"Zotero item {item_key} was not found in the target library.")
        item = self._json(response, dict)
        if item.get("key") != item_key or not _is_parent(item.get("data", {})):
            raise ZoteroLocalError(f"Zotero item {item_key} is not an active bibliographic item.")
        return item

    def find_collection(self, name: str, parent_name: str = "People") -> str | None:
        """Resolve a collection key or an exact name in the target library."""
        response = self._request("GET", self._library + "/collections")
        collections = self._json(response, list)
        if any(collection["key"] == name for collection in collections):
            return _object_key(name)
        parents = {
            collection["key"] for collection in collections
            if collection["data"]["name"] == parent_name
            and not collection["data"].get("parentCollection")
        }
        matches = [collection for collection in collections if collection["data"]["name"] == name]
        scoped = [
            collection for collection in matches
            if collection["data"].get("parentCollection") in parents
        ]
        matches = scoped or matches
        if len(matches) > 1:
            raise ZoteroLocalError("More than one Zotero collection has this name. Use its key.")
        return _object_key(matches[0]["key"]) if matches else None

    def collection_items(self, collection_key: str) -> list[dict]:
        route = f"{self._library}/collections/{_object_key(collection_key)}/items/top"
        response = self._request("GET", route)
        return [item for item in self._json(response, list) if _is_parent(item["data"])]

    def _pdf_children(self, item_key: str) -> tuple[list[dict], str | None]:
        route = f"{self._library}/items/{_object_key(item_key)}/children"
        response = self._request("GET", route)
        children = [
            child for child in self._json(response, list)
            if child["data"].get("parentItem") == item_key
            and child["data"].get("itemType") == "attachment"
            and child["data"].get("contentType") == "application/pdf"
            and child["data"].get("linkMode") in _FILE_MODES
            and not child["data"].get("deleted")
        ]
        return children, response.headers.get("Last-Modified-Version")

    def _pdf_path(self, attachment_key: str) -> Path | None:
        route = f"{self._library}/items/{_object_key(attachment_key)}/file/view/url"
        response = self._request("GET", route, expected=(200, 404))
        if response.status_code == 404:
            return None
        url = urlsplit(response.text.strip())
        if url.scheme != "file" or url.netloc not in {"", "localhost"} or not url.path:
            return None
        path = Path(url2pathname(url.path))
        return path if path.is_absolute() and is_pdf_file(path) else None

    def inspect_pdf(self, item_key: str) -> LocalPDF | None:
        """Prefer a usable PDF. Report a file attachment pending sync separately."""
        children, _ = self._pdf_children(item_key)
        for child in children:
            path = self._pdf_path(child["key"])
            if path is not None:
                return LocalPDF(child["key"], path)
        return LocalPDF(children[0]["key"], None) if children else None

    def resolve_local_pdf(self, item_key: str) -> Path | None:
        pdf = self.inspect_pdf(item_key)
        return pdf.path if pdf else None

    def attach_pdf(self, item_key: str, pdf_path: Path) -> str:
        """Attach a PDF to this parent using Zotero's local stored-file upload protocol."""
        pdf_path = Path(pdf_path)
        if not is_pdf_file(pdf_path):
            raise ZoteroLocalError("The selected file does not have a PDF header.")
        self._parent_item(item_key)
        children, library_version = self._pdf_children(item_key)
        for child in children:
            if self._pdf_path(child["key"]) is not None:
                return child["key"]

        with pdf_path.open("rb") as stream:
            file_stats = os.fstat(stream.fileno())
            md5 = file_digest(stream, "md5").hexdigest()
            stream.seek(0)
            attachment_key = _staged_key(item_key, md5)
            staged = next((child["data"] for child in children if child["key"] == attachment_key), None)
            if children and (
                not staged or staged["linkMode"] != "imported_file"
                or staged.get("filename") != pdf_path.name
            ):
                raise ZoteroLocalError(
                    "This item already has a PDF attachment whose file is unavailable. "
                    "Restore or sync it in Zotero before adding another."
                )
            if not staged:
                if not library_version:
                    raise ZoteroLocalError("Zotero did not supply a library version for the attachment.")
                self._create_pdf_attachment(item_key, attachment_key, pdf_path.name, library_version)
            try:
                self._upload_pdf(
                    attachment_key,
                    stream,
                    {
                        "filename": pdf_path.name,
                        "md5": md5,
                        "filesize": file_stats.st_size,
                        "mtime": file_stats.st_mtime_ns // 1_000_000,
                    },
                )
            except ZoteroLocalError:
                # A lost reply after registration does not mean the file was lost.
                if self._pdf_path(attachment_key) is not None:
                    return attachment_key
                raise
        if self._pdf_path(attachment_key) is None:
            raise ZoteroLocalError(
                f"Zotero attachment {attachment_key} exists, but its local PDF could not be verified."
            )
        return attachment_key

    def _create_pdf_attachment(
        self, item_key: str, attachment_key: str, filename: str, library_version: str,
    ) -> None:
        response = self._request(
            "POST",
            self._library + "/items",
            write=True,
            headers={"If-Unmodified-Since-Version": library_version},
            json=[{
                "key": attachment_key,
                "version": 0,
                "itemType": "attachment",
                "parentItem": item_key,
                "linkMode": "imported_file",
                "title": "PDF",
                "contentType": "application/pdf",
                "filename": filename,
            }],
        )
        data = self._json(response, dict)
        if data.get("successful", {}).get("0", {}).get("key") != attachment_key:
            raise ZoteroLocalError("Zotero did not create the PDF attachment. Recheck the item and retry.")

    def _upload_pdf(self, attachment_key: str, stream, file_info: dict) -> None:
        file_route = f"{self._library}/items/{attachment_key}/file"
        precondition = {"If-None-Match": "*"}
        response = self._request("POST", file_route, write=True, data=file_info, headers=precondition)
        data = self._json(response, dict)
        if data.get("exists") == 1:
            return
        token = data.get("uploadKey", "")
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9]+", token):
            raise ZoteroLocalError("Zotero did not supply a valid local upload key.")
        # Zotero supplies the path, but the file bytes always go to the same loopback origin.
        self._request(
            "POST", f"/local/uploads/{token}", expected=(201,), data=stream,
            headers={"Content-Type": "application/octet-stream"},
        )
        self._request(
            "POST", file_route, expected=(204,), write=True,
            data={"upload": token}, headers=precondition,
        )
