"""Exercise researcher recommendation offline, or smoke one profile in isolated state."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
import json
import os
from pathlib import Path
from tempfile import mkdtemp
from threading import Barrier
import unittest
from unittest.mock import Mock, patch

import requests

from lit import inbox, recommend, watch
from lit.core import s2_client


FIXTURES = Path(__file__).resolve().parent / "management-fixtures"
TODAY = date(2026, 12, 7)


def paper(identifier, year, *, citations=0, title=None, authors=(), doi=None):
    return {
        "paperId": identifier, "year": year, "citationCount": citations, "title": title or identifier,
        "authors": [{"authorId": author, "name": f"Author {author}"} for author in authors],
        "externalIds": {"DOI": doi} if doi else {},
    }


def seeds():
    return [paper(f"seed-{year}", year, authors=("10",), doi=f"10.5555/seed-{year}") for year in (2024, 2025)]


def complete_bibliography(prefix):
    return [paper(f"{prefix}-{year}-{rank}", year, citations=6 - rank) for year in range(2016, 2026) for rank in range(6)]


class FixtureSource:
    def __init__(self, bibliographies, *, missing=(), alternate=None, ranked=None, identities=None):
        self.bibliographies = bibliographies
        self.missing = set(missing)
        self.alternate = alternate or {}
        self.paper_calls = []
        self.abstract_calls = []
        self.alternate_calls = []
        self.discovery_calls = []
        self.ranked = ranked if ranked is not None else [author for author in bibliographies if author not in {"10", "11", "12"}]
        self.identities = identities or {}

    def papers(self, author_id):
        self.paper_calls.append(author_id)
        bibliography = self.bibliographies[author_id]
        if isinstance(bibliography, Exception):
            raise bibliography
        return bibliography

    def abstracts(self, paper_ids):
        self.abstract_calls.append(paper_ids)
        return {identifier: f"Verifiable abstract for {identifier}." for identifier in paper_ids if identifier not in self.missing}

    def alternate_abstracts(self, papers):
        self.alternate_calls.append([paper["paper_id"] for paper in papers])
        return self.alternate

    def discover(self, **options):
        self.discovery_calls.append(options)
        candidates = [
            {
                "author_id": f"A{author}", "name": f"Researcher {author}", "url": f"https://openalex.org/A{author}",
                "s2_fixture": self.identities.get(author, author), "field_papers": [{
                    "doi": f"10.5555/field-{year}", "title": f"Spectroscopy paper {year}", "year": year,
                    "citation_count": 29, "url": f"https://doi.org/10.5555/field-{year}",
                } for year in (2023, 2024)],
            }
            for author in self.ranked
        ]
        return {
            "status": "ok" if candidates else "no_match", "candidates": candidates,
            "topics": [{"label": "Raman microscopy"}], "coverage": {}, "coverage_warnings": [],
        }


class ResearcherRecommendationChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        FIXTURES.mkdir(exist_ok=True)
        cls.folder = Path(mkdtemp(prefix="researcher-tests-", dir=FIXTURES))
        print(f"Researcher verification database files are retained in {cls.folder}")

    def setUp(self):
        self.path = Path(mkdtemp(prefix="case-", dir=self.folder)) / "state.sqlite3"
        profiles = {"First": {"s2_ids": ["10", "11"]}, "Second": {"s2_ids": ["12"]}}
        patcher = patch.object(watch, "_load_profile", side_effect=profiles.__getitem__)
        patcher.start()
        self.addCleanup(patcher.stop)
        mocks = (
            patch.object(recommend.config, "load", return_value={}),
            patch.object(recommend.field_discovery, "rank_candidates", side_effect=self._discovery),
            patch.object(recommend.field_identity, "resolve_identity", side_effect=self._identity),
        )
        for patcher in mocks:
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _discovery(*, source, **options):
        return source.discover(**options)

    @staticmethod
    def _identity(candidate, **options):
        author_id = candidate["s2_fixture"]
        if author_id is None:
            return None
        return {"author_id": author_id, "evidence": [], "followed_coauthorship": []}

    def _build(self, source, topics=None):
        return recommend.build_recommendation(
            path=self.path, today=TODAY, source=source, topics=topics, field_source=source, identity_source=source,
        )

    def _add_first(self):
        return watch.add_author("First", path=self.path)

    def _assert_no_pending(self):
        with inbox._connect(self.path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM researcher_recommendations").fetchone()[0], 0)

    def test_no_watches_needs_no_external_calls(self):
        self.assertEqual(self._build(Mock()).get("status"), "no_watches")
        self._assert_no_pending()

    def test_filters_followed_ids_and_unverified_identities_without_reading_their_bibliographies(self):
        self._add_first()
        source = FixtureSource({"10": seeds(), "11": []}, ranked=["11", "30"], identities={"30": None})
        self.assertEqual(self._build(source)["status"], "partial")
        self.assertEqual(source.paper_calls, ["10", "11"])
        self._assert_no_pending()

    def test_manual_topics_skip_author_seed_requests_even_without_watches(self):
        source = FixtureSource({"20": [paper("field-20", 2025)]})
        result = self._build(source, ["Raman microscopy", "T11324"])
        self.assertEqual(result["researcher"]["author_id"], "20")
        self.assertEqual(source.paper_calls, ["20"])
        self.assertEqual(source.discovery_calls[0]["topics"], ["Raman microscopy", "T11324"])
        self.assertEqual(source.discovery_calls[0]["profile_dois"], {})
        self.assertEqual(self._build(source, ["another topic"])["status"], "pending")
        self.assertEqual(self._build(source), result)

    def test_ranked_years_hold_ranks_and_report_missing_abstracts(self):
        before = self._add_first()
        cohort = [paper(f"p-{rank}", 2025, citations=rank, doi=f"10.5555/p-{rank}") for rank in range(6)]
        cohort += [paper("too-recent", 2026, citations=999), paper("undated", None, citations=999)]
        source = FixtureSource({"10": seeds(), "11": [], "20": cohort}, missing=("p-5",))
        result = self._build(source)
        self.assertEqual(result["researcher"]["author_id"], "20")
        self.assertEqual([year["year"] for year in result["years"]], list(range(2025, 2015, -1)))
        self.assertEqual(result["years"][0]["indexed_paper_count"], 6)
        self.assertEqual(result["years"][0]["papers"][0]["abstract_status"], "missing")
        self.assertEqual(result["years"][1]["status"], "no_indexed_papers")
        self.assertEqual((result["evidence_status"], result["abstract_count"], result["undated_paper_count"]), ("partial", 4, 1))
        self.assertEqual(source.abstract_calls, [["p-5", "p-4", "p-3", "p-2", "p-1"]])
        self.assertIn("Abstract unavailable from the sources checked.", recommend.render_recommendation(result))
        self.assertIn("## Field evidence", recommend.render_recommendation(result))
        self.assertEqual(result["researcher"]["openalex_id"], "A20")
        self.assertEqual(source.discovery_calls[0]["profile_dois"], {"First": ["10.5555/seed-2025", "10.5555/seed-2024"]})
        self.assertEqual(watch.list_watches(path=self.path), [before])
        self.assertEqual(inbox.list_candidates(path=self.path), [])

    def test_higher_field_rank_wins_when_both_have_abstract_evidence(self):
        self._add_first()
        source = FixtureSource({
            "10": seeds(), "11": [],
            "20": [paper("sparse", 2025)], "21": complete_bibliography("complete"),
        })
        result = self._build(source)
        self.assertEqual((result["researcher"]["author_id"], result["evidence_status"], result["abstract_count"]), ("20", "partial", 1))
        self.assertEqual(source.paper_calls, ["10", "11", "20"])
        self.assertFalse(source.alternate_calls)

    def test_crossref_adds_missing_abstract_without_changing_rank(self):
        self._add_first()
        source = FixtureSource({
            "10": seeds(), "11": [],
            "21": [paper("a", 2025, title="A", citations=9), paper("b", 2025, title="B", citations=9),
                   paper("c", 2025, title="C", citations=12, doi="10.5555/c")],
        }, missing=("c",), alternate={"c": "A DOI-matched Crossref abstract."})
        result = self._build(source)
        self.assertEqual(result["researcher"]["author_id"], "21")
        self.assertEqual([paper["paper_id"] for paper in result["years"][0]["papers"]], ["c", "a", "b"])
        self.assertEqual(result["years"][0]["papers"][0]["abstract_source"], "Crossref")
        self.assertIn("DOI-matched Crossref abstract", recommend.render_recommendation(result))
        self.assertEqual(source.alternate_calls, [["c"]])

    def test_incomplete_seed_scan_keeps_results_from_complete_seeds(self):
        self._add_first()
        source = FixtureSource({
            "10": seeds(), "11": recommend.SourceUnavailable("Semantic Scholar request failed (429)."),
            "20": [paper("complete-candidate", 2025)],
        })
        report = self._build(source)
        self.assertEqual(report["researcher"]["author_id"], "20")
        self.assertEqual(report["discovery_coverage"], {"scanned": 1, "total": 2})
        self.assertIn("429", report["coverage_warnings"][0])
        self.assertIn("Completed 1 of 2", recommend.render_recommendation(report))
        self.assertEqual(source.paper_calls, ["10", "11", "20"])

    def test_incomplete_seed_scan_does_not_claim_no_match(self):
        self._add_first()
        source = FixtureSource({"10": [], "11": recommend.IncompleteScan("Page cap reached.")})
        report = self._build(source)
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["discovery_coverage"], {"scanned": 1, "total": 2})
        self.assertEqual(source.paper_calls, ["10", "11"])
        self._assert_no_pending()

    def test_no_completed_seed_scan_remains_partial(self):
        self._add_first()
        source = FixtureSource({"10": recommend.SourceUnavailable("(429)"), "11": recommend.IncompleteScan("Page cap reached.")})
        report = self._build(source)
        self.assertEqual(report["status"], "partial")
        self.assertEqual(report["discovery_coverage"], {"scanned": 0, "total": 2})
        self.assertEqual(len(report["coverage_warnings"]), 2)
        self._assert_no_pending()

    def test_pending_payload_replays_then_ack_excludes_previous_author(self):
        self._add_first()
        source = FixtureSource({
            "10": seeds(), "11": [], "20": [paper("p20", 2025)], "21": [paper("p21", 2025)],
        })
        initial = self._build(source)
        self.assertEqual(initial["researcher"]["author_id"], "20")
        unused = Mock()
        self.assertEqual(self._build(unused), initial)
        unused.papers.assert_not_called()
        self.assertFalse(recommend.acknowledge_recommendation("999", path=self.path))
        self.assertTrue(recommend.acknowledge_recommendation("20", path=self.path))
        self.assertTrue(recommend.acknowledge_recommendation("20", path=self.path))
        source.identities["20"] = "22"
        self.assertEqual(self._build(source)["researcher"]["author_id"], "21")

    def test_overlapping_builds_return_one_durable_pending_researcher(self):
        self._add_first()
        barrier = Barrier(2)

        class ConcurrentSource(FixtureSource):
            def papers(self, author_id):
                if author_id == "10":
                    barrier.wait(timeout=5)
                return super().papers(author_id)

        left, right = [ConcurrentSource({"10": seeds(), "11": [], identifier: [paper("evidence", 2025)]})
                       for identifier in ("20", "21")]
        with ThreadPoolExecutor(max_workers=2) as pool:
            result_a, result_b = [job.result(timeout=10) for job in (pool.submit(self._build, left), pool.submit(self._build, right))]
        self.assertEqual(result_a, result_b)
        with inbox._connect(self.path) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM researcher_recommendations WHERE status = 'pending'").fetchone()[0], 1)


class SemanticScholarChecks(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(recommend.config, "load", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_metadata_pages_and_ranked_abstract_batch_fields(self):
        first_page = Mock()
        first_page.json.return_value = {"data": [paper("p1", 2025)], "next": 1}
        second_page = Mock()
        second_page.json.return_value = {"data": [paper("p2", 2024)]}
        batch = Mock()
        batch.json.return_value = [{"paperId": "p1", "abstract": "A genuine abstract."}, None]
        source = recommend.SemanticScholarSource()
        with patch.object(s2_client, "get", side_effect=[first_page, second_page]) as get:
            self.assertEqual([record["paperId"] for record in source.papers("123")], ["p1", "p2"])
        with patch.object(s2_client, "post", return_value=batch) as post:
            self.assertEqual(source.abstracts(["p1", "p2"]), {"p1": "A genuine abstract."})
        self.assertEqual([request.kwargs["params"]["offset"] for request in get.call_args_list], [0, 1])
        self.assertEqual(get.call_args.args[0], "https://api.semanticscholar.org/graph/v1/author/123/papers")
        self.assertNotIn("abstract", get.call_args.kwargs["params"]["fields"])
        self.assertEqual(post.call_args.kwargs["json"], {"ids": ["p1", "p2"]})

    def test_page_cap_and_mismatched_abstract_response_are_failures(self):
        payload = Mock()
        payload.json.return_value = {"data": [paper("p1", 2025)], "next": 1}
        source = recommend.SemanticScholarSource()
        with patch.object(s2_client, "get", return_value=payload), patch.object(recommend, "_PAGE_LIMIT", 1):
            with self.assertRaisesRegex(recommend.IncompleteScan, "page limit"):
                source.papers("123")
        payload.json.return_value = [{"paperId": "different", "abstract": "Do not import this abstract."}]
        with patch.object(s2_client, "post", return_value=payload):
            with self.assertRaisesRegex(recommend.SourceUnavailable, "unexpected paper"):
                source.abstracts(["p1"])

    def test_crossref_lookup_matches_exact_doi_and_is_bounded(self):
        selected = [{"paper_id": f"p{index}", "doi": f"10.5555/p{index}"} for index in range(7)]
        responses = [
            {"doi": "10.5555/p0", "abstract": "<jats:p>An indexed abstract.</jats:p>"},
            {"doi": "10.5555/p7", "abstract": "Do not associate this with the wrong DOI."},
            {"doi": "10.5555/p2", "abstract": None}, None,
        ]
        with patch.object(recommend, "fetch_metadata", side_effect=responses) as fetch:
            result = recommend.SemanticScholarSource().alternate_abstracts(selected)
        self.assertEqual(result, {"p0": "An indexed abstract."})
        self.assertEqual(fetch.call_count, 4)

    def test_rate_limit_honors_retry_after_and_declines_long_wait(self):
        rate_limited = requests.Response()
        rate_limited.status_code = 429
        rate_limited.headers["Retry-After"] = "2"
        success = requests.Response()
        success.status_code = 200
        clock = [100.0]

        def sleep(seconds):
            clock[0] += seconds

        with (
            patch.object(s2_client, "_next_request", 0), patch.object(s2_client, "_limited_until", 0),
            patch.object(s2_client, "_limit_response", None),
            patch.object(s2_client.time, "monotonic", side_effect=lambda: clock[0]),
            patch.object(s2_client.time, "sleep", side_effect=sleep) as pause,
            patch.object(s2_client.requests, "get", side_effect=[rate_limited, success, rate_limited]) as get,
        ):
            self.assertEqual(s2_client.get("https://api.semanticscholar.org/example").status_code, 200)
            pause.assert_called_once_with(2.0)
            rate_limited.headers["Retry-After"] = "120"
            self.assertEqual(s2_client.get("https://api.semanticscholar.org/example").status_code, 429)
            with self.assertRaises(requests.HTTPError):
                s2_client.get("https://api.semanticscholar.org/example")
            self.assertEqual(get.call_count, 3)


def live(profile_name: str):
    FIXTURES.mkdir(exist_ok=True)
    folder = Path(mkdtemp(prefix="researcher-live-", dir=FIXTURES))
    state = folder / "state.sqlite3"
    names = [profile_name]
    if profile_name == "--all":
        profiles = Path(__file__).resolve().parents[1] / "people"
        names = sorted(profile.parent.name for profile in profiles.glob("*/profile.json"))
    with patch.dict(os.environ, {"LIT_STATE_PATH": str(state)}):
        for name in names:
            watch.add_author(name)
        report = recommend.build_recommendation()
        replay_matched = False
        if report["status"] == "recommended":
            replay = Mock()
            assert recommend.build_recommendation(source=replay) == report
            replay.papers.assert_not_called()
            replay_matched = True
    (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "status": report["status"], "profiles": names, "discovery_coverage": report.get("discovery_coverage"),
        "coverage_warnings": report.get("coverage_warnings", []), "replay_matched": replay_matched,
    }
    if report["status"] == "recommended":
        (folder / "report.md").write_text(recommend.render_recommendation(report), encoding="utf-8")
        summary.update({key: report[key] for key in ("abstract_count", "evidence_status", "selected_paper_count", "evaluated_researcher_count")})
        summary["researcher"] = {key: report["researcher"][key] for key in ("author_id", "name")}
    else:
        summary["reason"] = report["reason"]
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"Live test database and report saved at {folder}")


if __name__ == "__main__":
    import sys

    if len(sys.argv) == 3 and sys.argv[1] == "--live":
        live(sys.argv[2])
    else:
        unittest.main(verbosity=2)
