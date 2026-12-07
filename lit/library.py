"""Manage papers in one configured Zotero library."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
import re
from urllib.parse import quote, urlsplit

import requests

from lit.core import config
from lit.core.crossref import fetch_metadata
from lit.core.zotero_local import (
    LocalZotero,
    ZoteroLocalError,
    ZoteroLocalUnavailable,
    _is_parent,
    _item_doi,
    _normalize_doi,
    _object_key,
)

_DOI = re.compile(r"10\.\d{4,9}/\S+", re.I)
_ITEM_KEY = re.compile(r"[A-Z0-9]{8}")
_ITEM_TYPES = {
    "journal-article": "journalArticle",
    "proceedings-article": "conferencePaper",
    "book": "book",
    "edited-book": "book",
    "monograph": "book",
    "reference-book": "book",
    "book-chapter": "bookSection",
    "book-section": "bookSection",
    "book-part": "bookSection",
    "dissertation": "thesis",
    "report": "report",
    "dataset": "dataset",
    "preprint": "preprint",
}
_CONTAINER_FIELDS = {
    "journalArticle": "publicationTitle",
    "bookSection": "bookTitle",
    "conferencePaper": "proceedingsTitle",
    "dataset": "repository",
    "preprint": "repository",
}
_TYPE_FIELDS = {
    "journalArticle": ("volume", "issue", "pages", "ISSN"),
    "conferencePaper": ("pages", "ISBN", "publisher"),
    "book": ("volume", "ISBN", "publisher"),
    "bookSection": ("volume", "pages", "ISBN", "publisher"),
    "preprint": ("archiveID",),
    "report": ("institution", "reportNumber"),
    "thesis": ("university", "thesisType"),
}


class LibraryError(RuntimeError):
    """A library operation could not be completed."""


class LibraryNotFound(LibraryError):
    """The selected paper or collection does not exist."""


class LibraryUnavailable(LibraryError):
    """The configured Zotero library was inaccessible."""


def _paper(item: dict) -> dict:
    data = item["data"]
    date = data.get("date") or ""
    year = re.search(r"\b\d{4}\b", date)
    creators = data.get("creators", [])
    authors = [creator for creator in creators if creator.get("creatorType") == "author"]
    authors = authors or creators
    return {
        "item_key": item["key"],
        "item_type": data["itemType"],
        "doi": _item_doi(data),
        "title": data.get("title", ""),
        "authors": [
            creator.get("name") or " ".join(filter(None, (creator.get("firstName"), creator.get("lastName"))))
            for creator in authors
        ],
        "date": date,
        "year": year.group() if year else "",
        "url": data.get("url", ""),
        "abstract": data.get("abstractNote", ""),
        "collections": list(data.get("collections", [])),
    }


def _doi_from_reference(reference: str) -> str:
    try:
        parsed = urlsplit(reference.strip())
    except ValueError as exc:
        raise LibraryError("Invalid paper reference URL.") from exc
    if parsed.scheme in {"http", "https"} and parsed.hostname in {"doi.org", "dx.doi.org"}:
        reference = parsed.path.lstrip("/")
    doi = _normalize_doi(reference)
    return doi if _DOI.fullmatch(doi) else ""


def _exact_match(items: list[dict], doi: str) -> dict | None:
    matches = [
        item for item in items
        if _is_parent(item["data"]) and _item_doi(item["data"]) == doi
    ]
    if len(matches) > 1:
        keys = ", ".join(item["key"] for item in matches)
        raise LibraryError(f"More than one Zotero item matches {doi}: {keys}. Select an item key.")
    return matches[0] if matches else None


def _created(result: dict) -> dict:
    item = result.get("successful", {}).get("0", {})
    if item.get("key") and isinstance(item.get("data"), dict):
        return item
    failure = result.get("failed", {}).get("0", {}).get("message")
    raise LibraryError(f"Zotero could not create the item: {failure or 'unexpected response'}")


def _add_collection(item: dict, collection_key: str) -> list[str]:
    return list(dict.fromkeys([*item["data"].get("collections", []), collection_key]))


def _scope_allows_write(permissions: object) -> bool:
    return isinstance(permissions, dict) and permissions.get("library") is True and permissions.get("write") is True


class DesktopGateway:
    """Use Zotero Desktop's local API, including changes pending sync."""

    def __init__(self, local: LocalZotero | None = None):
        self.local = local if local is not None else LocalZotero.from_config()

    def _request(self, method: str, path: str, **kwargs):
        try:
            return self.local._request(method, self.local._library + path, **kwargs)
        except ZoteroLocalUnavailable as exc:
            raise LibraryUnavailable(str(exc)) from exc
        except ZoteroLocalError as exc:
            raise LibraryError(str(exc)) from exc

    def _json(self, response, kind: type):
        try:
            return self.local._json(response, kind)
        except ZoteroLocalError as exc:
            raise LibraryError(str(exc)) from exc

    def collections(self) -> list[dict]:
        return self._json(self._request("GET", "/collections"), list)

    def items(self, collection_key: str | None = None) -> list[dict]:
        scope = f"/collections/{_object_key(collection_key)}" if collection_key else ""
        return self._json(self._request("GET", scope + "/items/top"), list)

    def get_item(self, item_key: str) -> dict | None:
        response = self._request("GET", f"/items/{_object_key(item_key)}", expected=(200, 404))
        return None if response.status_code == 404 else self._json(response, dict)

    def find_by_doi(self, doi: str) -> dict | None:
        return _exact_match(self.items(), doi)

    def children(self, item_key: str) -> list[dict]:
        return self._json(self._request("GET", f"/items/{_object_key(item_key)}/children"), list)

    def inspect_pdf(self, item_key: str):
        try:
            return self.local.inspect_pdf(item_key)
        except ZoteroLocalUnavailable as exc:
            raise LibraryUnavailable(str(exc)) from exc
        except ZoteroLocalError as exc:
            raise LibraryError(str(exc)) from exc

    def attach_pdf(self, item_key: str, path: Path) -> str:
        try:
            return self.local.attach_pdf(item_key, path)
        except ZoteroLocalUnavailable as exc:
            raise LibraryUnavailable(str(exc)) from exc
        except (ZoteroLocalError, OSError) as exc:
            raise LibraryError(str(exc)) from exc


class WebGateway:
    """Check, save, and confirm bibliographic writes on Zotero.org."""

    def __init__(self):
        from lit.core.zotero import _client
        from pyzotero import zotero_errors

        if not config.has_web_credentials():
            raise LibraryUnavailable("Configure the Zotero library ID and API key for the web backend.")
        self._settings = config.zotero()
        if self._settings.get("library_type", "user") not in {"user", "group"}:
            raise LibraryUnavailable("Set zotero.library_type to user or group.")
        self._client = _client()
        self._errors = zotero_errors
        self._unique_check_version: int | None = None

    def _call(self, method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except self._errors.ResourceNotFoundError as exc:
            raise LibraryNotFound("The Zotero Web API did not find the requested resource.") from exc
        except (self._errors.ConflictError, self._errors.PreConditionFailedError) as exc:
            raise LibraryError("The Zotero library changed. Recheck the item and retry.") from exc
        except self._errors.UserNotAuthorisedError:
            raise LibraryUnavailable("Check the Zotero Web API key and its library permissions.") from None
        except Exception as exc:
            raise LibraryUnavailable("Unable to complete the request to the Zotero Web API.") from exc

    def check_write_access(self) -> dict:
        """Check the configured key's target-library scope without making a write."""
        settings = self._settings
        library_type = settings.get("library_type", "user")
        library_id = int(settings["library_id"])
        info = self._preflight_object("/keys/current", settings["api_key"])
        access = info.get("access")
        if not isinstance(access, dict):
            raise LibraryUnavailable("Zotero did not return Web API key permissions.")

        user_id = info.get("userID")
        if type(user_id) is not int or user_id < 1:
            raise LibraryUnavailable("Zotero did not identify the Web API key owner.")
        if library_type == "user":
            if user_id != library_id:
                raise LibraryUnavailable("The Web API key belongs to a different Zotero user.")
            can_write = _scope_allows_write(access.get("user"))
        else:
            can_write = self._can_write_group(library_id, user_id, access.get("groups"), settings["api_key"])
        if not can_write:
            raise LibraryUnavailable("The Zotero Web API key needs read and write access to the configured library.")
        return {"status": "ok", "library_type": library_type, "write_access": True}

    def _can_write_group(self, group_id: int, user_id: int, groups: object, api_key: str) -> bool:
        if not isinstance(groups, dict):
            return False
        if _scope_allows_write(groups.get(str(group_id))):
            return True
        if not _scope_allows_write(groups.get("all")):
            return False

        # An all-groups grant follows the user's role in the selected group.
        group = self._preflight_object(f"/groups/{group_id}", api_key).get("data")
        if not isinstance(group, dict) or group.get("id") != group_id:
            return False
        return (
            group.get("owner") == user_id
            or user_id in (group.get("admins") or [])
            or (group.get("libraryEditing") == "members" and user_id in (group.get("members") or []))
        )

    @staticmethod
    def _preflight_object(path: str, api_key: str) -> dict:
        try:
            response = requests.get(
                f"https://api.zotero.org{path}",
                headers={"Zotero-API-Version": "3", "Zotero-API-Key": api_key},
                timeout=(3, 10),
                allow_redirects=False,
            )
        except requests.RequestException:
            raise LibraryUnavailable("Could not reach Zotero to verify the Web API key.") from None
        if response.status_code in {401, 403, 404}:
            raise LibraryUnavailable("Zotero did not accept the configured Web API key or grant access to the library.")
        if response.status_code != 200:
            raise LibraryUnavailable(f"Zotero Web API key check returned HTTP {response.status_code}.")
        try:
            info = response.json()
        except ValueError:
            raise LibraryUnavailable("Zotero did not return Web API key permissions.") from None
        if not isinstance(info, dict):
            raise LibraryUnavailable("Zotero did not return Web API key permissions.")
        return info

    def collections(self) -> list[dict]:
        return self._call(self._client.everything, self._call(self._client.collections))

    def items(self, collection_key: str | None = None) -> list[dict]:
        if collection_key:
            first_page = self._call(self._client.collection_items_top, collection_key)
        else:
            first_page = self._call(self._client.top)
        return self._call(self._client.everything, first_page)

    def get_item(self, item_key: str) -> dict | None:
        try:
            return self._call(self._client.item, item_key)
        except LibraryNotFound:
            return None

    def find_by_doi(self, doi: str) -> dict | None:
        # Zotero.org quick search doesn't guarantee results from the dedicated DOI field.
        self._unique_check_version = None
        first_page = self._call(self._client.top)
        version = self._client.request.headers.get("Last-Modified-Version")
        if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,20}", version):
            raise LibraryError("Zotero did not provide a valid library version for the DOI check. Retry before saving.")
        match = _exact_match(self._call(self._client.everything, first_page), doi)
        self._unique_check_version = int(version)
        return match

    def children(self, item_key: str) -> list[dict]:
        return self._call(self._client.everything, self._call(self._client.children, item_key))

    def create_item(self, data: dict) -> dict:
        if self._unique_check_version is None:
            raise LibraryError("Zotero did not provide a library version for the DOI check. Retry before saving.")
        created = _created(self._call(
            self._client.create_items, [data], last_modified=self._unique_check_version,
        ))
        return self._confirmed_item(created["key"], _item_doi(data), data.get("collections", []))

    def add_to_collection(self, item: dict, collection_key: str) -> dict:
        data = dict(item["data"], collections=_add_collection(item, collection_key))
        self._call(self._client.update_item, dict(item, data=data))
        return self._confirmed_item(item["key"], _item_doi(item["data"]), [collection_key])

    def _confirmed_item(self, item_key: str, doi: str, collections: list[str]) -> dict:
        if not isinstance(item_key, str) or not _ITEM_KEY.fullmatch(item_key):
            raise LibraryError("Zotero did not return a valid saved item key.")
        item = self.get_item(item_key)
        data = item.get("data") if isinstance(item, dict) else None
        if not isinstance(data, dict) or item.get("key") != item_key or not _is_parent(data) or _item_doi(data) != doi:
            raise LibraryError("Zotero did not confirm the saved item and DOI. Recheck before retrying.")
        if any(collection not in data.get("collections", []) for collection in collections):
            raise LibraryError("Zotero did not confirm the saved item in the selected collection. Recheck before retrying.")
        return item


def _new_item(meta: dict, doi: str, collection_key: str | None) -> dict:
    kind = meta.get("type", "")
    if kind == "posted-content":
        kind = meta.get("subtype", "")
    item_type = meta.get("itemType") or meta.get("item_type") or _ITEM_TYPES.get(kind)
    if not item_type or not re.fullmatch(r"[a-zA-Z]+", item_type) or item_type in {
        "attachment", "note", "annotation",
    }:
        raise LibraryError("Zotero item type could not be confirmed. Supply a typed paper candidate.")

    title = str(meta.get("title") or "").strip()
    if not title:
        raise LibraryError("Paper title could not be confirmed.")
    data = {
        "itemType": item_type,
        "DOI": doi,
        "title": title,
        "url": meta.get("url") or f"https://doi.org/{quote(doi, safe='/')}",
    }
    creators = meta.get("creators")
    if not creators and meta.get("authors"):
        authors = meta["authors"] if isinstance(meta["authors"], list) else [meta["authors"]]
        creators = [{"creatorType": "author", "name": author} for author in authors if author]
    if creators:
        data["creators"] = creators
    if collection_key:
        data["collections"] = [collection_key]
    fields = {
        "date": meta.get("date") or meta.get("year"),
        "abstractNote": meta.get("abstractNote") or meta.get("abstract"),
    }
    if container := _CONTAINER_FIELDS.get(item_type):
        fields[container] = meta.get(container) or meta.get("journal")
    fields.update({field: meta.get(field) for field in _TYPE_FIELDS.get(item_type, ())})
    data.update({field: str(value) for field, value in fields.items() if value})
    return data


class Library:
    """List, inspect, and explicitly save papers without initiating PDF acquisition."""

    def __init__(self, gateway=None, resolve_metadata=None, *, writer=None):
        self._gateway = gateway
        self._writer = writer if writer is not None else gateway
        self._resolve_metadata = resolve_metadata if resolve_metadata is not None else fetch_metadata

    @property
    def gateway(self):
        if self._gateway is None:
            try:
                self._gateway = DesktopGateway()
            except ZoteroLocalError as exc:
                raise LibraryUnavailable(str(exc)) from exc
        return self._gateway

    def _write_gateway(self):
        if self._writer is None:
            self._writer = WebGateway()
        return self._writer

    def check_write_access(self) -> dict:
        return self._write_gateway().check_write_access()

    @staticmethod
    def _collection_key(target: str | None, gateway) -> str | None:
        if target is None:
            return None
        target = target.strip()
        collections = {item["key"]: item["data"] for item in gateway.collections()}
        if target in collections:
            return target
        if "/" in target:
            matches = {None}
            for part in target.split("/"):
                matches = {
                    key for key, data in collections.items()
                    if data["name"] == part.strip() and (data.get("parentCollection") or None) in matches
                }
        else:
            matches = {key for key, data in collections.items() if data["name"] == target}
        if len(matches) > 1:
            raise LibraryError(f"More than one collection matches {target}. Use a collection key or full path.")
        if not matches:
            raise LibraryNotFound(f"Zotero collection not found: {target}.")
        return matches.pop()

    def _find_item(self, target: str) -> dict:
        if doi := _doi_from_reference(target):
            item = self.gateway.find_by_doi(doi)
        elif _ITEM_KEY.fullmatch(target.strip().upper()):
            item = self.gateway.get_item(target.strip().upper())
        else:
            raise LibraryError("Provide a DOI or an eight-character Zotero item key.")
        if item is None or not _is_parent(item.get("data", {})):
            raise LibraryNotFound(f"Zotero paper not found: {target}.")
        return item

    def list_papers(
        self, collection: str | None = None, query: str | None = None, limit: int | None = None,
    ) -> list[dict]:
        if limit is not None and limit < 1:
            raise LibraryError("Use a positive paper limit.")
        collection_key = self._collection_key(collection, self.gateway)
        if query and (doi := _doi_from_reference(query)):
            item = self.gateway.find_by_doi(doi)
            if item is None or (collection_key and collection_key not in item["data"].get("collections", [])):
                return []
            return [_paper(item)]
        # Use the same title/author/DOI matching rules with either backend.
        papers = [
            _paper(item) for item in self.gateway.items(collection_key=collection_key)
            if _is_parent(item["data"])
        ]
        if query:
            words = query.casefold().split()
            papers = [
                paper for paper in papers
                if all(word in " ".join([paper["title"], paper["doi"], *paper["authors"]]).casefold()
                       for word in words)
            ]
        return papers[:limit]

    def show(self, target: str) -> dict:
        paper = _paper(self._find_item(target))
        paper["attachments"] = [
            {
                "item_key": child["key"],
                "title": child["data"].get("title", ""),
                "content_type": child["data"].get("contentType", ""),
                "filename": child["data"].get("filename", ""),
                "link_mode": child["data"].get("linkMode", ""),
            }
            for child in self.gateway.children(paper["item_key"])
            if child["data"].get("itemType") == "attachment" and not child["data"].get("deleted")
        ]
        return paper

    def save(
        self, source: str | dict, collection: str | None = None, *, before_create: Callable[[], None] | None = None,
    ) -> dict:
        candidate = source if isinstance(source, dict) else {}
        if isinstance(source, dict):
            doi = _doi_from_reference(candidate.get("doi") or candidate.get("DOI") or "")
        else:
            doi = _doi_from_reference(source)
            if not doi:
                url = urlsplit(source.strip())
                if url.scheme not in {"http", "https"} or not url.hostname:
                    raise LibraryError("Provide a DOI, publication URL, or confirmed paper candidate.")
                from lit.discover.import_ref import _extract_metadata_from_html

                page = _extract_metadata_from_html(source.strip(), enrich=False)
                doi = _doi_from_reference(page.get("DOI", ""))
        if not doi:
            raise LibraryError("Could not confirm a paper DOI. Provide the DOI or a confirmed candidate.")

        writer = self._write_gateway()
        collection_key = self._collection_key(collection, writer)
        item = writer.find_by_doi(doi)
        if item is not None:
            added = bool(collection_key and collection_key not in item["data"].get("collections", []))
            if added:
                item = writer.add_to_collection(item, collection_key)
            return dict(_paper(item), status="existing", collection_key=collection_key, collection_added=added)

        meta = candidate if candidate.get("itemType") or candidate.get("item_type") else self._resolve_metadata(doi)
        if not meta or _doi_from_reference(meta.get("doi") or meta.get("DOI") or "") != doi:
            raise LibraryError(f"Could not confirm bibliographic metadata for {doi}.")
        data = _new_item(meta, doi, collection_key)
        if before_create is not None:
            before_create()
        item = writer.create_item(data)
        return dict(_paper(item), status="created", collection_key=collection_key, collection_added=bool(collection_key))

    def attach_pdf(self, target: str, path: str | Path) -> dict:
        from lit.core.pdf_identity import verify_pdf

        paper = _paper(self._find_item(target))
        path = Path(path).expanduser().resolve()
        error = verify_pdf(path, paper["doi"], paper["title"], require_title=not paper["doi"])
        if error:
            raise LibraryError(error)
        existing = self.gateway.inspect_pdf(paper["item_key"])
        if existing and existing.path:
            problem = verify_pdf(existing.path, paper["doi"], paper["title"], require_title=not paper["doi"])
            if problem:
                raise LibraryError(f"Check the existing Zotero attachment before adding a PDF. {problem}")
            return dict(paper, status="already_has", att_key=existing.attachment_key, pdf_path=str(existing.path))
        att_key = self.gateway.attach_pdf(paper["item_key"], path)
        return dict(paper, status="attached", att_key=att_key, pdf_path=str(path))

    def audit(self, collection: str | None = None) -> dict:
        papers = self.list_papers(collection=collection)
        keyed: dict[str, list[str]] = defaultdict(list)
        for paper in papers:
            keyed[paper["doi"]].append(paper["item_key"])
        return {
            "collection": collection,
            "paper_count": len(papers),
            "missing_doi": keyed.pop("", []),
            "duplicate_dois": {doi: keys for doi, keys in keyed.items() if len(keys) > 1},
        }
