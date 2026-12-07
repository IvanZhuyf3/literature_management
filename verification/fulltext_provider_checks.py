"""Verify the explicit full-text provider offline with real small PDF fixtures."""

from io import BytesIO
import os
from pathlib import Path
from tempfile import mkdtemp
import unittest
from unittest.mock import patch

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
import requests

from lit.download import openalex, unpaywall
from lit import fulltext
from lit.fulltext import FullTextRequest, OpenFullTextProvider, acquire_full_text


DOI = "10.5555/oa-example"
TITLE = "Optical Transitions in Dynamic Media"
OPENALEX = "https://api.openalex.org/works/doi:"
LANDING = "https://repository.example/paper"
PDF_URL = f"{LANDING}.pdf"
HOSTED = "https://content.openalex.org/works/W123.pdf"
ARTIFACTS = Path(__file__).resolve().parent / "fulltext-fixtures"


def pdf(*, doi="", title="", text="", positioned_lines=()) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=350, height=100)
    metadata = {}
    if doi:
        metadata["/DOI"] = doi
    if title:
        metadata["/Title"] = title
    writer.add_metadata(metadata)
    lines = positioned_lines or (((50, text),) if text else ())
    if lines:
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        stream = DecodedStreamObject()
        commands = "\n".join(f"BT /F1 10 Tf 10 {y} Td ({line}) Tj ET" for y, line in lines)
        stream.set_data(commands.encode("ascii"))
        page.replace_contents(stream)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


class Response:
    def __init__(self, code=200, *, metadata=None, content=b""):
        self.status_code = code
        self.content = content
        self.metadata = metadata

    def json(self):
        return self.metadata


def location(url=PDF_URL, *, is_oa=True):
    return {"pdf_url": url, "landing_page_url": LANDING, "is_oa": is_oa}


def work(*locations, hosted=False):
    return Response(metadata={
        "doi": f"https://doi.org/{DOI}", "locations": list(locations),
        "best_oa_location": locations[0] if locations and locations[0]["is_oa"] else None,
        "has_content": {"pdf": hosted}, "content_urls": {"pdf": HOSTED if hosted else None},
    })


class PublicFullTextChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ARTIFACTS.mkdir(exist_ok=True)
        cls.run_dir = Path(mkdtemp(prefix="offline-", dir=ARTIFACTS))
        print(f"Accepted fixtures are retained in {cls.run_dir}")

    def setUp(self):
        self.output = Path(mkdtemp(prefix="case-", dir=self.run_dir))
        self.provider = OpenFullTextProvider(self.output)
        for patcher in (
            patch.dict(os.environ, {"OPENALEX_API_KEY": "", "UNPAYWALL_EMAIL": ""}),
            patch.object(openalex, "get_config", return_value={}),
            patch.object(unpaywall, "get_config", return_value={}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def assert_empty_output(self):
        self.assertEqual(list(self.output.glob("*")), [])

    def test_explicit_choice_only_and_no_generic_url_requests(self):
        reference = FullTextRequest(url="https://publisher.example/download.pdf", title=TITLE)
        with patch("requests.get") as get:
            self.assertEqual(acquire_full_text(reference).status, "not_configured")
            result = acquire_full_text(reference, self.provider)
        get.assert_not_called()
        self.assertEqual(result.status, "not_found")
        self.assert_empty_output()

    def test_closed_work_skips_the_publisher_and_metered_openalex_pdf(self):
        with patch("requests.get", return_value=work(location(is_oa=False), hosted=True)) as get:
            result = self.provider.acquire(FullTextRequest(doi=DOI))
        self.assertEqual([request.args[0] for request in get.call_args_list], [OPENALEX + DOI])
        self.assertEqual((result.status, result.path, result.source), ("not_found", None, None))
        self.assert_empty_output()

    def test_open_locations_advance_past_html_wrong_doi_and_supplement(self):
        urls = [f"{LANDING}/{name}" for name in ("login", "wrong", "supplement", "article")]
        article = pdf(doi=DOI, title=TITLE)
        replies = [
            work(*(location(url) for url in urls)),
            Response(content=b"<html>Sign In</html>"),
            Response(content=pdf(doi=DOI + "-different", title=TITLE)),
            Response(content=pdf(doi=DOI, title="Supplementary Information")),
            Response(content=article),
        ]
        with patch("requests.get", side_effect=replies) as get:
            result = self.provider.acquire(FullTextRequest(doi=DOI, title=TITLE))
        self.assertEqual([request.args[0] for request in get.call_args_list], [OPENALEX + DOI, *urls])
        self.assertEqual((result.status, result.source), ("found", "OpenAlex OA"))
        self.assertEqual(result.path.read_bytes(), article)
        self.assertEqual(list(self.output.iterdir()), [result.path])

    def test_rejected_pdf_reports_mismatch_without_leaving_an_artifact(self):
        with patch("requests.get", side_effect=[work(location()), Response(content=pdf(doi=DOI + "-other", title=TITLE))]):
            result = self.provider.acquire(FullTextRequest(doi=DOI, title=TITLE))
        self.assertEqual((result.status, result.path, result.source), ("failed", None, None))
        self.assertIn("different DOI", result.error)
        self.assert_empty_output()

    def test_fallback_requires_the_exact_trusted_title(self):
        with patch("requests.get", side_effect=[work(location()), Response(content=pdf(title=TITLE + " at High Power"))]):
            result = self.provider.acquire(FullTextRequest(doi=DOI, title=TITLE))
        self.assertEqual(result.status, "failed")
        self.assert_empty_output()
        with patch("requests.get", side_effect=[work(location()), Response(content=pdf(title="Tides"))]):
            result = self.provider.acquire(FullTextRequest(doi=DOI, title="Tides"))
        self.assertEqual(result.status, "found")

    def test_layout_title_fallback_recovers_publisher_draw_order(self):
        lines = ((33, "Abstract"), (18, "Research text"), (75, "Optical Transitions"), (62, "in Dynamic Media"))
        paper = pdf(title="publisher-layout.indd", positioned_lines=lines)
        with patch("requests.get", side_effect=[work(location()), Response(content=paper)]):
            result = self.provider.acquire(FullTextRequest(doi=DOI, title=TITLE))
        self.assertEqual((result.status, result.source), ("found", "OpenAlex OA"))
        self.assertEqual(result.path.read_bytes(), paper)

    def test_layout_title_fallback_rejects_conflicts_and_supplements(self):
        baseline = ((33, "Abstract"), (18, "Research text"), (75, "Optical Transitions"), (62, "in Dynamic Media"))
        markers = (
            ((49, f"DOI: {DOI}-other"), "different DOI"),
            ((90, "Supplementary Information"), "supplementary material"),
        )
        for marker, message in markers:
            with self.subTest(message=message):
                paper = pdf(title="publisher-layout.indd", positioned_lines=(*baseline, marker))
                with patch("requests.get", side_effect=[work(location()), Response(content=paper)]):
                    result = self.provider.acquire(FullTextRequest(doi=DOI, title=TITLE))
                self.assertEqual((result.status, result.path), ("failed", None))
                self.assertIn(message, result.error)
                self.assert_empty_output()

    def test_unpaywall_recovers_from_unavailable_openalex(self):
        record = {"doi": DOI, "best_oa_location": {"url_for_pdf": PDF_URL}}
        replies = [Response(503), Response(metadata=record), Response(content=pdf(doi=DOI))]
        with patch.dict(os.environ, {"UNPAYWALL_EMAIL": "contact@example.org"}):
            with patch("requests.get", side_effect=replies) as get:
                result = self.provider.acquire(FullTextRequest(url=f"https://doi.org/{DOI}"))
        self.assertEqual((result.status, result.source), ("found", "Unpaywall"))
        self.assertTrue(get.call_args_list[1].args[0].startswith("https://api.unpaywall.org/v2/"))

    def test_unpaywall_can_extend_openalex_landing_page_only_result(self):
        record = {"doi": DOI, "best_oa_location": {"url_for_pdf": PDF_URL}}
        replies = [work(location(None)), Response(metadata=record), Response(content=pdf(doi=DOI))]
        with patch.dict(os.environ, {"UNPAYWALL_EMAIL": "contact@example.org"}):
            with patch("requests.get", side_effect=replies) as get:
                result = self.provider.acquire(FullTextRequest(doi=DOI))
        self.assertEqual((result.status, result.source), ("found", "Unpaywall"))
        self.assertEqual(get.call_count, 3)

    def test_lookup_unavailable_reports_failed_with_no_download(self):
        with patch("requests.get", side_effect=requests.ConnectionError):
            result = self.provider.acquire(FullTextRequest(doi=DOI))
        self.assertEqual((result.status, result.path), ("failed", None))
        self.assertIn("OpenAlex", result.error)
        self.assert_empty_output()

    def test_oa_http_challenge_does_not_attempt_hosted_download_even_with_key(self):
        replies = [work(location(), hosted=True), Response(403)]
        with patch.dict(os.environ, {"OPENALEX_API_KEY": "offline-test-key"}):
            with patch("requests.get", side_effect=replies) as get:
                result = self.provider.acquire(FullTextRequest(doi=DOI))
        self.assertEqual((result.status, result.source), ("not_found", None))
        self.assertEqual([request.args[0] for request in get.call_args_list], [OPENALEX + DOI, PDF_URL])
        self.assertNotIn("Authorization", get.call_args_list[1].kwargs["headers"])
        self.assert_empty_output()

    def test_repeat_reverifies_and_reuses_existing_download(self):
        replies = [work(location()), Response(content=pdf(doi=DOI)), work(location())]
        reference = FullTextRequest(doi=DOI)
        with patch("requests.get", side_effect=replies) as get:
            first = self.provider.acquire(reference)
            repeated = self.provider.acquire(reference)
        self.assertEqual(first, repeated)
        self.assertEqual([request.args[0] for request in get.call_args_list], [OPENALEX + DOI, PDF_URL, OPENALEX + DOI])
        self.assertEqual(list(self.output.iterdir()), [first.path])

    def test_bare_doi_can_use_one_trusted_crossref_title_lookup(self):
        first_route, second_route = location(PDF_URL), location(f"{LANDING}/article.pdf")
        paper = pdf(title=TITLE)
        recorded = {"doi": DOI.upper(), "title": TITLE}
        replies = [work(first_route, second_route), Response(content=pdf(title="Different")), Response(content=paper)]
        with patch("requests.get", side_effect=replies):
            with patch.object(fulltext, "fetch_metadata", return_value=recorded) as metadata:
                result = self.provider.acquire(FullTextRequest(doi=DOI))
        self.assertEqual(result.status, "found")
        self.assertEqual(result.path.read_bytes(), paper)
        metadata.assert_called_once_with(DOI)

    def test_crossref_title_for_different_doi_is_not_trusted(self):
        replies = [work(location()), Response(content=pdf(title=TITLE))]
        with patch("requests.get", side_effect=replies):
            with patch.object(fulltext, "fetch_metadata", return_value={"doi": DOI + "-other", "title": TITLE}):
                result = self.provider.acquire(FullTextRequest(doi=DOI))
        self.assertEqual(result.status, "failed")
        self.assert_empty_output()

    def test_versioned_arxiv_links_and_legacy_ids_use_official_download(self):
        forms = (
            ("2305.18290v2", "2305.18290v2"),
            ("arXiv:2305.18290v2", "2305.18290v2"),
            ("https://arxiv.org/pdf/2305.18290v2.pdf?download=1", "2305.18290v2"),
            ("https://arxiv.org/abs/hep-th/9711200v3", "hep-th/9711200v3"),
            ("https://doi.org/10.48550/arXiv.2305.18290v2", "2305.18290v2"),
        )
        for index, (reference, identifier) in enumerate(forms):
            with self.subTest(reference=reference):
                article = pdf(text=f"arXiv:{identifier}")
                with patch("requests.get", return_value=Response(content=article)) as get:
                    provider = OpenFullTextProvider(self.output / str(index))
                    result = provider.acquire(FullTextRequest(url=reference))
                self.assertEqual((result.status, result.source), ("found", "arXiv"))
                self.assertEqual(get.call_args.args[0], f"https://arxiv.org/pdf/{identifier}")
                self.assertEqual(get.call_count, 1)
                self.assertEqual(result.path.read_bytes(), article)

    def test_arxiv_mismatched_explicit_version_cannot_use_trusted_title(self):
        replies = [Response(content=pdf(title=TITLE, text="arXiv:2305.18290v1")), Response(404)]
        with patch("requests.get", side_effect=replies):
            result = self.provider.acquire(FullTextRequest(url="2305.18290v2", title=TITLE))
        self.assertEqual((result.status, result.path), ("failed", None))
        self.assertIn("different arXiv identifier or version", result.error)
        self.assert_empty_output()


if __name__ == "__main__":
    unittest.main(verbosity=2)
