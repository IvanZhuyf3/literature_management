"""Exercise the acquisition handoff without touching the browser or Zotero library.

Run from the repository root with ``python -m verification.acquisition_handoff_checks``.
"""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import Mock, patch

from lit import cli
from lit.batch import attach, common, quick
from lit.core.pdf_identity import verify_pdf
from lit.core.zotero_local import LocalPDF, LocalZotero, ZoteroLocalError, ZoteroLocalUnavailable
from lit.discover import import_ref, tracker
from lit.download import crossref_tdm, quick_download
from lit.download.quick_download import QuickDownloadResult


DOI = "10.5555/handoff-example"
ITEM_KEY = "ABCD2345"
ATTACHMENT_KEY = "QRST5678"
OA_URL = "https://repository.example.org/article/123"
REPO = Path(__file__).resolve().parent.parent


def write_pdf_fixture(path: Path, doi: str, *, title: str = "", metadata_title: str = "") -> None:
    """Write a small, structurally valid one-page PDF."""
    pdf = bytearray(b"%PDF-1.4\n")
    text_lines = title.splitlines()
    if doi:
        text_lines.append(f"DOI: {doi}")
    text_commands = " T* ".join(f"({line}) Tj" for line in text_lines)
    content = f"BT /F1 9 Tf 12 90 Td 12 TL {text_commands} ET\n".encode()
    objects = [
        b"<</Type /Catalog /Pages 2 0 R>>",
        b"<</Type /Pages /Count 1 /Kids [3 0 R]>>",
        b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 260 110] /Contents 4 0 R "
        b"/Resources <</Font <</F1 5 0 R>>>>>>",
        f"<</Length {len(content)}>>\nstream\n".encode() + content + b"endstream",
        b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>",
    ]
    info = ""
    if metadata_title:
        objects.append(f"<</Title ({metadata_title})>>".encode())
        info = f" /Info {len(objects)} 0 R"
    offsets = []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = len(pdf)
    size = len(objects) + 1
    pdf.extend(f"xref\n0 {size}\n0000000000 65535 f \n".encode())
    for offset in offsets:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(f"trailer\n<</Size {size} /Root 1 0 R{info}>>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(pdf)


class AcquisitionHandoffChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures = REPO / "verification" / "acquisition_handoff_fixtures"
        fixtures.mkdir(exist_ok=True)
        cls.valid_pdf = fixtures / "one-page.pdf"
        cls.mismatched_pdf = fixtures / "different-paper.pdf"
        cls.invalid_pdf = fixtures / "html-response.pdf"
        write_pdf_fixture(cls.valid_pdf, DOI)
        write_pdf_fixture(cls.mismatched_pdf, DOI + "-another-paper")
        cls.invalid_pdf.write_text("<html>Login required</html>\n", encoding="utf-8")

    def setUp(self):
        self.local = Mock(spec=LocalZotero)
        self.local.find_by_doi.return_value = ITEM_KEY
        self.local.check_item.return_value = {"data": {"DOI": DOI, "title": "Acquisition handoff example"}}
        self.local.inspect_pdf.return_value = None
        self.local.attach_pdf.return_value = ATTACHMENT_KEY
        zotero = patch.object(LocalZotero, "from_config", return_value=self.local)
        zotero.start()
        self.addCleanup(zotero.stop)

    def test_browser_handoff_has_doi_url_and_no_library_write(self):
        state = attach.run_single(DOI)
        self.assertEqual(state["status"], "needs_browser")
        self.assertEqual(state["url"], f"https://doi.org/{DOI}")
        self.assertEqual(state["item_key"], ITEM_KEY)
        self.local.attach_pdf.assert_not_called()

    def test_unknown_and_mismatched_parents_do_not_attach(self):
        self.local.find_by_doi.return_value = None
        self.assertEqual(attach.run_single(DOI)["status"], "not_in_zotero")
        self.local.check_item.side_effect = ZoteroLocalError("DOI mismatch")
        state = attach.run_single(DOI, ITEM_KEY, pdf_path=self.valid_pdf)
        self.assertEqual(state["status"], "failed")
        self.assertIn("DOI mismatch", state["error"])
        self.local.attach_pdf.assert_not_called()

    def test_attach_reports_unavailable_lookup_without_claiming_the_item_is_missing(self):
        self.local.find_by_doi.side_effect = ZoteroLocalUnavailable("Desktop API disabled")
        state = attach.run_single(DOI)
        self.assertEqual(state["status"], "failed")
        self.assertEqual(state["metadata_status"], "unavailable")
        self.local.attach_pdf.assert_not_called()

    def test_html_is_rejected_and_valid_pdf_is_forwarded(self):
        state = attach.run_single(DOI, ITEM_KEY, pdf_path=self.invalid_pdf)
        self.assertEqual(state["status"], "failed")
        self.local.attach_pdf.assert_not_called()
        state = attach.run_single(DOI, ITEM_KEY, pdf_path=self.valid_pdf)
        self.assertEqual(state["status"], "attached")
        self.assertEqual(state["att_key"], ATTACHMENT_KEY)
        self.local.attach_pdf.assert_called_once_with(ITEM_KEY, self.valid_pdf)

    def test_real_pdf_for_a_different_doi_is_rejected(self):
        state = attach.run_single(DOI, ITEM_KEY, pdf_path=self.mismatched_pdf)
        self.assertEqual(state["status"], "failed")
        self.local.attach_pdf.assert_not_called()

    def test_pdf_title_with_a_wrapped_hyphenated_word_matches(self):
        path = self.valid_pdf.with_name("wrapped-title.pdf")
        title = "A Four-Dimensional Design Framework"
        write_pdf_fixture(path, "", title="A Four-\nDimensional Design Framework")
        self.assertIsNone(verify_pdf(path, DOI, title))
        self.assertIsNone(verify_pdf(path, DOI, title, require_title=True))

    def test_required_title_rejects_doi_only_and_title_substrings(self):
        title = "Modeling Optical Coherence"
        self.assertIsNone(verify_pdf(self.valid_pdf, DOI, title))
        self.assertIsNotNone(verify_pdf(self.valid_pdf, DOI, title, require_title=True))
        path = self.valid_pdf.with_name("longer-title.pdf")
        write_pdf_fixture(path, DOI, title=f"{title} in dynamic media")
        self.assertIsNotNone(verify_pdf(path, DOI, title, require_title=True))

    def test_required_title_accepts_short_exact_matches(self):
        path = self.valid_pdf.with_name("short-printed-title.pdf")
        write_pdf_fixture(path, "", title="Tides")
        self.assertIsNone(verify_pdf(path, DOI, "Tides", require_title=True))
        path = self.valid_pdf.with_name("short-metadata-title.pdf")
        write_pdf_fixture(path, "", metadata_title="Tides")
        self.assertIsNone(verify_pdf(path, DOI, "Tides", require_title=True))

    def test_required_title_rejects_an_explicit_doi_conflict(self):
        path = self.valid_pdf.with_name("matching-title-conflicting-doi.pdf")
        write_pdf_fixture(path, DOI + "-another-paper", title="Modeling Optical Coherence")
        error = verify_pdf(path, DOI, "Modeling Optical Coherence", require_title=True)
        self.assertIn("different DOI", error)

    @unittest.skip("Historical top-level verify-pdf command retired by the management CLI")
    def test_verify_pdf_cli_reports_title_verification_without_zotero(self):
        title = "Read-only PDF Verification"
        path = self.valid_pdf.with_name("read-only-title.pdf")
        write_pdf_fixture(path, "", title=title)
        cases = ((path, title, "verified"), (self.valid_pdf, title, "failed"), (path, "! ?", "failed"))
        for candidate, expected_title, status in cases:
            with self.subTest(status=status, title=expected_title):
                argv = ["lit", "verify-pdf", DOI, "--pdf", str(candidate), "--title", expected_title, "--json"]
                stdout = StringIO()
                with (
                    patch.object(sys, "argv", argv),
                    patch.object(LocalZotero, "from_config", side_effect=AssertionError("Unexpected Zotero access")),
                    redirect_stdout(stdout),
                ):
                    if status == "verified":
                        cli.main()
                    else:
                        with self.assertRaises(SystemExit) as exit:
                            cli.main()
                        self.assertEqual(exit.exception.code, 1)
                result = json.loads(stdout.getvalue())
                self.assertEqual(result["status"], status)
                self.assertEqual(result["pdf_path"], str(candidate))
                self.assertEqual(result["title"], expected_title)
                if status == "failed":
                    self.assertTrue(result["error"])

    def test_quick_reuses_crossref_title_for_an_oa_pdf_without_a_doi(self):
        self.local.find_by_doi.return_value = None
        title = "An Open Access Acquisition Example"
        path = self.valid_pdf.with_name("title-only-oa.pdf")
        write_pdf_fixture(path, "", title=title)
        response = Mock()
        response.json.return_value = {"message": {
            "DOI": DOI, "title": [title], "published-online": {"date-parts": [[2020, 6]]},
        }}

        def openalex(_doi, *, accept_pdf):
            self.assertTrue(accept_pdf(path))
            return quick_download.OpenAccessResult(path, "OpenAlex OA", lookup_succeeded=True)

        with (
            patch.object(crossref_tdm.requests, "get", return_value=response) as query,
            patch.object(quick_download, "_METHODS", (("Crossref TDM", crossref_tdm.try_crossref_tdm),)),
            patch.object(quick_download, "try_openalex", side_effect=openalex),
        ):
            result = quick.run_single(DOI)
        self.assertEqual(result["status"], "attachment_pending")
        self.assertEqual(result["title"], title)
        self.assertEqual(result["publication_year"], 2020)
        self.assertEqual(result["pending_sources"], ("Zotero Connector",))
        query.assert_called_once()

    def test_existing_pdf_and_missing_file_have_distinct_states(self):
        self.local.inspect_pdf.return_value = LocalPDF(ATTACHMENT_KEY, self.valid_pdf)
        state = attach.run_single(DOI, pdf_path=self.valid_pdf)
        self.assertEqual(state["status"], "already_has")
        self.assertEqual(state["pdf_path"], str(self.valid_pdf))
        self.local.inspect_pdf.return_value = LocalPDF(ATTACHMENT_KEY, None)
        state = attach.run_single(DOI)
        self.assertEqual(state["status"], "attachment_pending")
        self.assertEqual(state["att_key"], ATTACHMENT_KEY)
        self.local.attach_pdf.assert_not_called()

    def test_collection_reports_pending_and_continues_past_existing_pdf(self):
        self.local.find_collection.return_value = "EFGH3456"
        self.local.collection_items.return_value = [
            {"key": "ZZZZ2345", "data": {}},
            {"key": ITEM_KEY, "data": {"DOI": DOI}},
            {"key": "BBBB2345", "data": {"DOI": DOI + "-2"}},
            {"key": "CCCC2345", "data": {"DOI": DOI + "-3"}},
        ]
        self.local.inspect_pdf.side_effect = [LocalPDF(ATTACHMENT_KEY, self.valid_pdf), None]
        result = attach.run("Reading list", limit=1)
        self.assertEqual(result["already_have"], 1)
        self.assertEqual(result["skipped_no_doi"], 1)
        self.assertEqual(result["total"], 2)
        self.assertEqual([item["doi"] for item in result["results"]], [DOI + "-2"])
        self.local.attach_pdf.assert_not_called()

    @unittest.skip("Historical top-level attach handoff retired by the management CLI")
    def test_cli_json_keeps_diagnostics_on_stderr(self):
        def check(_item_key):
            print("sample diagnostic")

        self.local.inspect_pdf.side_effect = check
        argv = ["lit", "attach", DOI, "--json"]
        stdout, stderr = StringIO(), StringIO()
        with patch.object(sys, "argv", argv), redirect_stdout(stdout), redirect_stderr(stderr):
            cli.main()
        self.assertEqual(json.loads(stdout.getvalue())["status"], "needs_browser")
        self.assertIn("sample diagnostic", stderr.getvalue())

    @unittest.skip("Historical track --download route retired by the management CLI")
    def test_track_reports_browser_followup_with_oa_landing_url(self):
        author = "Example_Researcher"
        paper = {"doi": DOI, "source": "test"}
        outcome = {
            **attach.browser_handoff(DOI, ITEM_KEY),
            "landing_urls": [OA_URL],
            "pending_sources": ["Second source", "Computer Use"],
        }
        stdout = StringIO()
        with (
            patch.object(sys, "argv", ["lit", "track", author, "--download"]),
            patch.object(tracker, "find_new_papers", return_value=[paper]),
            patch.object(import_ref, "run", return_value={"doi": DOI, "item_key": ITEM_KEY}),
            patch.object(quick, "run_single", return_value=outcome) as download,
            redirect_stdout(stdout),
        ):
            cli.main()
        self.assertIn(OA_URL, stdout.getvalue())
        self.assertIn("Second source → Computer Use", stdout.getvalue())
        download.assert_called_once_with(DOI, item_key=ITEM_KEY)

    @unittest.skip("Historical quick command retired by the management CLI")
    def test_quick_shows_retained_pdf_and_attachment_error(self):
        outcome = {
            **attach.browser_handoff(DOI, ITEM_KEY),
            "status": "attachment_pending",
            "pdf_path": "retained.pdf",
            "pending_sources": ["Zotero Connector"],
            "error": "Zotero still needs authorization.",
        }
        stdout = StringIO()
        with (
            patch.object(sys, "argv", ["lit", "quick", DOI]),
            patch.object(quick, "run_single", return_value=outcome),
            redirect_stdout(stdout),
        ):
            cli.main()
        self.assertIn("retained.pdf", stdout.getvalue())
        self.assertIn("Zotero still needs authorization.", stdout.getvalue())
        self.assertIn("Zotero Connector", stdout.getvalue())

    @unittest.skip("Historical scheduled download wrapper replaced by author watches")
    def test_tracker_script_emits_pending_work_without_a_browser(self):
        outcome = {**attach.browser_handoff(DOI, ITEM_KEY), "landing_urls": [OA_URL]}
        paper = {"doi": DOI, "source": "test", "confidence": "high"}
        profile_dir = next(path for path in (REPO / "people").iterdir() if (path / "profile.json").is_file())
        def papers_for_author(author):
            return [paper] if author == profile_dir.name else []

        stdout = StringIO()
        with (
            patch.object(tracker, "find_new_papers", side_effect=papers_for_author),
            patch.object(tracker.console, "_file", tracker.console._file),
            patch.object(import_ref, "run", return_value={"doi": DOI, "item_key": ITEM_KEY}),
            patch.object(quick, "run_single", return_value=outcome) as download,
            redirect_stdout(stdout),
        ):
            runpy.run_path(str(REPO / "scripts" / "track_all.py"))
        self.assertIn(OA_URL, stdout.getvalue())
        download.assert_called_once_with(DOI, item_key=ITEM_KEY)

    def test_existing_child_without_local_file_is_not_counted_as_a_pdf(self):
        items = [
            {"key": ITEM_KEY, "data": {"itemType": "journalArticle", "DOI": DOI}},
            {"key": ATTACHMENT_KEY, "data": {
                "itemType": "attachment", "contentType": "application/pdf", "parentItem": ITEM_KEY,
            }},
        ]
        self.local.find_collection.return_value = "EFGH3456"
        self.local.collection_items.return_value = items
        self.local.resolve_local_pdf.return_value = None
        with redirect_stderr(StringIO()):
            papers, stats = common.collect_missing("Reading list")
        self.assertEqual([item["key"] for item in papers], [ITEM_KEY])
        self.assertEqual(stats["already_have"], 0)

    def test_quick_rejects_wrong_pdf_and_tries_the_next_source(self):
        methods = (
            ("wrong", Mock(return_value=self.mismatched_pdf)),
            ("matching", Mock(return_value=self.valid_pdf)),
        )
        with patch.object(quick_download, "_METHODS", methods):
            result = quick.run_single(DOI)
        self.assertEqual(result["status"], "attached")
        self.assertEqual(result["source"], "matching")
        self.assertEqual(result["rejected_pdfs"][0]["pdf_path"], str(self.mismatched_pdf))
        self.local.attach_pdf.assert_called_once_with(ITEM_KEY, self.valid_pdf)

    def test_quick_keeps_local_pdf_when_zotero_api_is_disabled(self):
        self.local.find_by_doi.side_effect = ZoteroLocalUnavailable("Desktop API is disabled")
        found = QuickDownloadResult(self.valid_pdf, "OpenAlex OA")
        with (patch.object(quick.config, "has_web_credentials", return_value=False),
              patch.object(quick, "run_with_details", return_value=found)):
            result = quick.run_single(DOI)
        self.assertEqual(result["status"], "attachment_pending")
        self.assertEqual(result["pdf_path"], str(self.valid_pdf))
        self.assertEqual(result["metadata_status"], "unavailable")
        self.assertEqual(result["pending_sources"], ("Zotero Connector",))
        self.assertIn("Desktop API", result["error"])
        self.local.attach_pdf.assert_not_called()

    def test_quick_downloads_before_registration_and_keeps_validated_pdf(self):
        self.local.find_by_doi.return_value = None
        retrieve = Mock(return_value=self.valid_pdf)
        with patch.object(quick_download, "_METHODS", (("direct", retrieve),)):
            result = quick.run_single(DOI)
        retrieve.assert_called_once_with(DOI, year=None)
        self.assertEqual(result["status"], "attachment_pending")
        self.assertEqual(result["metadata_status"], "missing")
        self.assertIsNone(result["item_key"])
        self.assertEqual(result["pdf_path"], str(self.valid_pdf))
        self.assertEqual(result["pending_sources"], ("Zotero Connector",))
        self.local.inspect_pdf.assert_not_called()
        self.local.attach_pdf.assert_not_called()

    def test_quick_miss_with_unknown_year_omits_year_limited_stage(self):
        self.local.find_by_doi.return_value = None
        oa_result = quick_download.OpenAccessResult(landing_urls=(OA_URL,), lookup_succeeded=True)
        with (
            patch.object(quick_download, "_METHODS", ()),
            patch.object(quick_download, "_retrieve_oa", return_value=oa_result) as retrieve,
        ):
            result = quick.run_single(DOI)
        retrieve.assert_called_once()
        self.assertEqual(result["status"], "needs_browser")
        self.assertEqual(result["metadata_status"], "missing")
        self.assertIsNone(result["publication_year"])
        self.assertEqual(result["publication_year_status"], "unknown")
        self.assertEqual(result["pending_sources"], ("Zotero Connector", "Computer Use"))
        self.assertEqual(result["landing_urls"], (OA_URL,))
        self.local.attach_pdf.assert_not_called()

    def test_quick_uses_exact_crossref_doi_and_strict_publication_cutoff(self):
        self.local.find_by_doi.return_value = None
        cases = (
            (DOI, {"published-print": 2020, "published-online": 2019}, 2020, "known", True),
            (DOI, {"published-print": 2021}, 2021, "known", False),
            (DOI, {"issued": 2022}, 2022, "known", False),
            (DOI, {"published-print": 2021, "published-online": 2020}, None, "conflicting", False),
            (DOI + "-other", {"published-print": 2020}, None, "unknown", False),
            (DOI, {"issued": "unknown"}, None, "unknown", False),
        )
        oa_miss = quick_download.OpenAccessResult(lookup_succeeded=True)
        for metadata_doi, dates, year, status, eligible in cases:
            with self.subTest(metadata_doi=metadata_doi, publication_dates=dates):
                message = {"DOI": metadata_doi}
                for field, value in dates.items():
                    message[field] = {"date-parts": [[value]]}
                response = Mock()
                response.json.return_value = {"message": message}
                with (
                    patch.object(crossref_tdm.requests, "get", return_value=response) as query,
                    patch.object(quick_download, "_METHODS", (("Crossref TDM", crossref_tdm.try_crossref_tdm),)),
                    patch.object(quick_download, "_retrieve_oa", return_value=oa_miss),
                ):
                    result = quick.run_single(DOI)
                query.assert_called_once()
                self.assertEqual(result["publication_year"], year)
                self.assertEqual(result["publication_year_status"], status)
                stages = ("Sci-Hub", "Zotero Connector", "Computer Use") if eligible else (
                    "Zotero Connector", "Computer Use",
                )
                self.assertEqual(result["pending_sources"], stages)

    def test_quick_omits_stage_when_zotero_and_crossref_disagree_across_cutoff(self):
        self.local.check_item.return_value = {"data": {"DOI": DOI, "date": "December 2020"}}
        response = Mock()
        response.json.return_value = {"message": {"DOI": DOI, "issued": {"date-parts": [[2021]]}}}
        oa_miss = quick_download.OpenAccessResult(lookup_succeeded=True)
        with (
            patch.object(crossref_tdm.requests, "get", return_value=response) as query,
            patch.object(quick_download, "_METHODS", (("Crossref TDM", crossref_tdm.try_crossref_tdm),)),
            patch.object(quick_download, "_retrieve_oa", return_value=oa_miss),
        ):
            result = quick.run_single(DOI)
        query.assert_called_once()
        self.assertIsNone(result["publication_year"])
        self.assertEqual(result["publication_year_status"], "conflicting")
        self.assertEqual(result["pending_sources"], ("Computer Use",))

    def test_quick_reuses_verified_existing_pdf_without_downloading(self):
        self.local.inspect_pdf.return_value = LocalPDF(ATTACHMENT_KEY, self.valid_pdf)
        with patch.object(quick, "run_with_details") as retrieve:
            result = quick.run_single(DOI)
        self.assertEqual(result["status"], "already_has")
        self.assertEqual(result["metadata_status"], "present")
        self.assertEqual(result["att_key"], ATTACHMENT_KEY)
        self.assertEqual(result["pdf_path"], str(self.valid_pdf))
        retrieve.assert_not_called()
        self.local.attach_pdf.assert_not_called()

    def test_quick_does_not_fall_back_to_web_on_doi_conflict(self):
        self.local.check_item.side_effect = ZoteroLocalError("DOI mismatch")
        with patch.object(quick.zot, "fetch_item") as cloud_lookup:
            result = quick.run_single(DOI, ITEM_KEY)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error"], "DOI mismatch")
        cloud_lookup.assert_not_called()

    def test_quick_collection_preserves_ordered_handoff(self):
        self.local.find_collection.return_value = "EFGH3456"
        self.local.collection_items.return_value = [
            {"key": ITEM_KEY, "data": {"itemType": "journalArticle", "DOI": DOI}},
        ]
        self.local.check_item.return_value = {"data": {"DOI": DOI, "date": "2020-07-15"}}
        self.local.resolve_local_pdf.return_value = None
        oa_miss = quick_download.OpenAccessResult(landing_urls=(OA_URL,), lookup_succeeded=True)
        with (patch.object(quick_download, "_METHODS", ()),
              patch.object(quick_download, "_retrieve_oa", return_value=oa_miss),
              patch.object(common, "_write_pid"), patch.object(common, "_clear_pid"),
              patch.object(common, "_clear_stop_file"), patch.object(common, "_check_stop_file", return_value=False)):
            result = quick.run("Reading list")
        self.assertEqual(result["pending"], 1)
        self.assertEqual(result["results"][0]["pending_sources"], ("Sci-Hub", "Computer Use"))
        self.assertEqual(result["results"][0]["publication_year"], 2020)
        self.assertEqual(result["results"][0]["landing_urls"], (OA_URL,))


if __name__ == "__main__":
    unittest.main(verbosity=2)
