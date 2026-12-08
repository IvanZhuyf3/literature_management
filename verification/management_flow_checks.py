"""Exercise the author-to-Zotero workflow through the new CLI with an isolated library."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
from tempfile import mkdtemp
import unittest
from unittest.mock import Mock, patch

from lit import cli, watch
from lit.core.zotero_local import LocalZotero, ZoteroLocalError
from lit.fulltext import FullTextRequest, FullTextResult, acquire_full_text
from lit.library import Library, LibraryUnavailable


DOI = "10.5555/management-flow"
CANDIDATE = f"doi:{DOI}"
WATCH = "author:Fixture_Author"
PAPER = {"doi": DOI, "title": "Raman calibration for microscopy", "year": 2025, "source": "fixture"}


class TestGateway:
    def __init__(self):
        self.records = {}
        self.writes = 0
        self.available = True

    def collections(self):
        return [{"key": "TOPPP222", "data": {"name": "People", "parentCollection": False}},
                {"key": "TESTT222", "data": {"name": "Fixture Author", "parentCollection": "TOPPP222"}}]

    def items(self, collection_key=None):
        return [record for record in self.records.values()
                if not collection_key or collection_key in record["data"].get("collections", ())]

    def find_by_doi(self, doi):
        if not self.available:
            raise LibraryUnavailable("Fixture Zotero is unavailable")
        return next((record for record in self.records.values() if record["data"]["DOI"] == doi), None)

    def create_item(self, data):
        self.writes += 1
        item = {"key": "PAPER222", "data": {**data, "key": "PAPER222"}}
        self.records[item["key"]] = item
        return item


class ManagementFlowChecks(unittest.TestCase):
    def setUp(self):
        fixtures = Path(__file__).resolve().parent / "management-fixtures"
        fixtures.mkdir(exist_ok=True)
        self.root = Path(mkdtemp(prefix="run-", dir=fixtures))
        self.state = self.root / "state.sqlite3"
        self.gateway = TestGateway()
        library = Library(self.gateway, resolve_metadata=lambda doi: {
            **PAPER, "doi": doi, "type": "journal-article", "authors": ["Fixture Author"],
            "abstract": "Raman calibration used a reference spectrum for microscopy measurements.",
        })
        self.start_patch(patch.dict("os.environ", {"LIT_STATE_PATH": str(self.state)}))
        self.start_patch(patch("lit.library.Library", return_value=library))
        self.start_patch(patch.object(watch, "_load_profile", return_value={"name": "Fixture Author", "s2_ids": ["42", "43"]}))

    def start_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def call(self, *args):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(StringIO()):
            code = cli.main([*args, "--json"])
        return code, json.loads(output.getvalue())

    def discover(self):
        self.assertEqual(self.call("watch", "add", "author", "Fixture_Author")[0], 0)
        return self.call("watch", "run", WATCH)

    def test_inbox_save_uses_the_matched_authors_configured_collection(self):
        profile = {"name": "Fixture Author", "s2_ids": ["42"], "zotero_collection_path": "People/Fixture Author"}
        with (patch.object(watch, "_load_profile", return_value=profile),
              patch.object(watch, "_fetch_author", return_value=([PAPER], None))):
            self.assertEqual(self.discover()[0], 0)
            code, saved = self.call("inbox", "save", CANDIDATE)
        self.assertEqual(code, 0)
        self.assertEqual(saved["collection_paths"], ["People/Fixture Author"])
        self.assertEqual(self.gateway.records[saved["item_key"]]["data"]["collections"], ["TESTT222"])

    def test_author_inbox_library_and_brief(self):
        with patch.object(watch, "_fetch_author", return_value=([PAPER], None)):
            code, outcome = self.discover()
            self.assertEqual(code, 0)
            self.assertEqual([paper["id"] for paper in outcome["new_candidates"]], [CANDIDATE])
            self.assertEqual(outcome["new_candidates"][0]["watch_ids"], [WATCH])
            self.assertEqual(self.call("watch", "run", WATCH)[1]["new_candidates"], [])
        self.assertEqual(self.gateway.writes, 0)
        self.assertEqual(self.call("inbox", "list")[1]["candidates"][0]["status"], "pending")

        destination = ("inbox", "save", CANDIDATE, "--collection", "People/Fixture Author")
        code, saved = self.call(*destination)
        self.assertEqual((code, saved["status"], saved["candidate"]["status"]), (0, "saved", "saved"))
        self.assertEqual(self.call(*destination)[1]["library"]["status"], "existing")
        self.assertEqual(self.gateway.writes, 1)
        self.assertNotIn("tags", self.gateway.records[saved["item_key"]]["data"])
        self.assertEqual(self.call("inbox", "list")[1]["candidates"], [])

        result_path = self.root / "brief.md"
        brief_args = ("research", "brief", "Raman calibration", "--collection", "People/Fixture Author",
                      "--output", str(result_path))
        code, brief = self.call(*brief_args)
        self.assertEqual(code, 0)
        self.assertEqual(brief["candidates"][0]["doi"], DOI)
        self.assertEqual(brief["candidates"][0]["evidence_type"], "abstract")
        self.assertEqual(brief["provenance"]["source"], "Zotero")
        markdown = result_path.read_text(encoding="utf-8")
        self.assertIn(f"https://doi.org/{DOI}", markdown)
        self.assertEqual(self.call(*brief_args)[0], 1)
        self.assertEqual(result_path.read_text(encoding="utf-8"), markdown)

    def test_source_failure_and_unavailable_zotero_preserve_candidate(self):
        with patch.object(watch, "_fetch_author", return_value=([PAPER], None)):
            self.discover()
        with patch.object(watch, "_fetch_author", side_effect=RuntimeError("Fixture time-out")):
            code, outcome = self.call("watch", "run", WATCH)
        self.assertEqual((code, outcome["status"]), (1, "failed"))
        self.assertIn("Fixture time-out", outcome["runs"][0]["error"])

        self.gateway.available = False
        code, result = self.call("inbox", "save", CANDIDATE)
        self.assertEqual((code, result["status"]), (1, "unavailable"))
        self.assertEqual(self.gateway.writes, 0)
        self.assertEqual(self.call("inbox", "list")[1]["candidates"][0]["status"], "pending")

    def test_dismissed_candidate_is_not_surfaced_again(self):
        with patch.object(watch, "_fetch_author", return_value=([PAPER], None)):
            self.discover()
            self.assertEqual(self.call("inbox", "dismiss", CANDIDATE)[0], 0)
            self.assertEqual(self.call("watch", "run", WATCH)[1]["new_candidates"], [])
        self.assertEqual(self.call("inbox", "list", "--status", "dismissed")[1]["candidates"][0]["id"], CANDIDATE)
        self.assertEqual(self.gateway.writes, 0)

    def test_author_watch_keeps_one_profile_when_another_fails(self):
        def source(author_id, _headers, papers):
            if author_id == "42":
                papers.append(PAPER)
                return None
            raise RuntimeError("Fixture profile 43 was unavailable")

        with patch.object(watch, "_author_papers", side_effect=source):
            code, outcome = self.discover()
        self.assertEqual((code, outcome["status"]), (1, "partial"))
        self.assertIn("profile 43", outcome["runs"][0]["error"])
        self.assertEqual([paper["id"] for paper in outcome["new_candidates"]], [CANDIDATE])

    def test_qr_remains_available_and_download_is_unconfigured(self):
        code, result = self.call("library", "qr", DOI, "--output-dir", str(self.root))
        self.assertEqual(code, 0)
        self.assertTrue(Path(result["path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(acquire_full_text(FullTextRequest(doi=DOI)).status, "not_configured")
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as error:
            cli.main(["quick", DOI])
        self.assertEqual(error.exception.code, 2)

    def test_public_fetch_cli_accepts_arxiv_without_touching_zotero(self):
        reference = "1706.03762"
        result_path = self.root / "arxiv.pdf"
        provider = Mock()
        provider.acquire.return_value = FullTextResult("found", result_path, "arXiv")
        with (
            patch("lit.fulltext.OpenFullTextProvider", return_value=provider) as constructor,
            patch("lit.library.Library", side_effect=AssertionError("Bare arXiv ID required Zotero")),
        ):
            code, result = self.call("library", "fetch", reference, "--output-dir", str(self.root))
        self.assertEqual(code, 0)
        self.assertEqual(result["path"], str(result_path))
        self.assertEqual(result["source"], "arXiv")
        constructor.assert_called_once_with(self.root)
        provider.acquire.assert_called_once_with(FullTextRequest(url=reference))

    def test_public_fetch_cli_passes_zotero_identity_and_reports_missing_open_copy(self):
        provider = Mock()
        provider.acquire.return_value = FullTextResult("not_found")
        entry = {"doi": DOI, "title": PAPER["title"], "url": f"https://doi.org/{DOI}"}
        with (
            patch("lit.fulltext.OpenFullTextProvider", return_value=provider),
            patch("lit.library.Library") as library,
        ):
            library.return_value.show.return_value = entry
            code, result = self.call("library", "fetch", "PAPER222")
        self.assertEqual((code, result["status"], result["path"]), (1, "not_found", None))
        provider.acquire.assert_called_once_with(FullTextRequest(doi=DOI, title=entry["title"], url=entry["url"]))
        library.return_value.save.assert_not_called()

    def test_desktop_write_authorization_is_opt_in_and_never_reused(self):
        session = Mock()
        read = Mock(status_code=200, headers={"Zotero-Server-ID": "fixture"})
        allowed = Mock(status_code=200, headers={"Zotero-Server-ID": "fixture"})
        allowed.json.return_value = {"key": "fixture-one-time-key", "remember": False}
        denied = Mock(status_code=403, headers={"Zotero-Server-ID": "fixture"})
        session.request.side_effect = [read, allowed, read, denied]
        zotero = LocalZotero(session=session)
        zotero._request("GET", "/users/0/items/top")
        with self.assertRaises(ZoteroLocalError):
            zotero._request("POST", "/users/0/items", write=True, json=[])
        self.assertEqual(session.request.call_count, 1)
        zotero.allow_write_prompt()
        zotero._request("POST", "/users/0/items", write=True, json=[])
        self.assertIn("/api/local/authorize", session.request.call_args_list[1].args[1])
        self.assertEqual(session.request.call_args_list[2].kwargs["headers"]["Zotero-API-Key"], "fixture-one-time-key")
        with self.assertRaisesRegex(ZoteroLocalError, "did not approve"):
            zotero._request("POST", "/users/0/items", write=True, json=[])
        self.assertIn("/api/local/authorize", session.request.call_args_list[3].args[1])
        self.assertEqual(session.request.call_count, 4)


if __name__ == "__main__":
    unittest.main(verbosity=2)
