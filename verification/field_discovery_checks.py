"""Verify OpenAlex field discovery offline, with one bounded opt-in API probe."""

from __future__ import annotations

import json
import sys
import unittest
from unittest.mock import Mock, patch

from lit import field_discovery as field


TOPIC = "T123"
TEXT = "stimulated Raman scattering"


def doi(number: int) -> str:
    return f"10.5555/field-{number}"


def authorship(number: int, **overrides) -> dict:
    return {
        "author": {"id": f"https://openalex.org/A{number}", "display_name": f"Author {number}", "type": "human"},
        "author_position": "first", "is_corresponding": False, **overrides,
    }


def work(number: int, year: int, citations: int, authors: list[dict], **overrides) -> dict:
    return {
        "id": f"https://openalex.org/W{number}", "doi": f"https://doi.org/{doi(number)}",
        "display_name": f"Paper {number}", "type": "article", "is_retracted": False,
        "publication_year": year, "cited_by_count": citations, "primary_topic": {"id": TOPIC},
        "authorships": authors, "citation_normalized_percentile": {"value": 0.94}, **overrides,
    }


def seed(number: int, identifier: str, *, score=0.9) -> dict:
    return {
        "doi": f"https://doi.org/{doi(number)}",
        "primary_topic": {"id": f"https://openalex.org/{identifier}", "display_name": f"Field {identifier}", "score": score},
    }


class FixtureSource:
    def __init__(self, seeds=(), works=None):
        self.seeds = list(seeds)
        self.works = works or {}
        self.seed_batches = []
        self.queried = []
        self.topics = []

    def seed_works(self, dois):
        self.seed_batches.append(dois)
        return self.seeds

    def topic(self, topic_id):
        self.topics.append(topic_id)
        return {"id": f"https://openalex.org/{topic_id}", "display_name": f"Field {topic_id}"}

    def top_works(self, topic, year, limit):
        self.queried.append((topic["id"] or topic["label"], year, limit))
        response = self.works.get((topic["id"] or topic["label"], year), [])
        if isinstance(response, Exception):
            raise response
        return response


class FieldDiscoveryChecks(unittest.TestCase):
    def rank(self, source, *, topics=None, profile_dois=None, first_year=2024, last_year=2025):
        return field.rank_candidates(
            profile_dois=profile_dois or {}, topics=topics or [],
            first_year=first_year, last_year=last_year, source=source,
        )

    def test_auto_topics_value_cross_profile_support_and_require_repeated_exact_doi(self):
        records = [seed(n, "T124") for n in range(1, 7)]
        records += [seed(7, TOPIC), seed(8, TOPIC), seed(9, TOPIC), seed(10, "T125", score=0.49)]
        # The provider returns a strong topic for a DOI that was not requested.
        records += [seed(999, "T125")]
        source = FixtureSource(records)
        result = self.rank(source, profile_dois={
            "A prolific profile": [doi(n) for n in range(1, 9)],
            "Second profile": [doi(9), doi(10)],
            "Third profile": [doi(9)],
        })
        self.assertEqual(result["status"], "no_match")
        self.assertEqual(result["coverage"]["seed_dois_classified"], 9)
        self.assertEqual([entry["id"] for entry in result["topics"]], [TOPIC, "T124"])
        topic = result["topics"][0]
        self.assertEqual(topic["followed_profiles"], ["A prolific profile", "Second profile", "Third profile"])
        self.assertEqual(topic["seed_dois"], [doi(7), doi(8), doi(9)])
        self.assertEqual(result["coverage"]["topic_years_completed"], 4)

    def test_seed_cap_and_duplicate_across_profiles_does_not_create_topic(self):
        seed_dois = [doi(n) for n in range(1, 15)]
        source = FixtureSource([seed(1, TOPIC), seed(9, TOPIC)])
        result = self.rank(source, profile_dois={"A": seed_dois, "B": [doi(1)]})
        self.assertEqual(source.seed_batches, [seed_dois[:8]])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["topics"], [])
        self.assertEqual(source.queried, [])
        self.assertIn("No repeated", result["coverage_warnings"][0])

    def test_manual_topics_deduplicate_and_take_precedence_over_inference(self):
        source = FixtureSource()
        result = self.rank(source, profile_dois={"A": [doi(1)]}, topics=[f"https://openalex.org/{TOPIC}", TEXT, TOPIC, TEXT.upper()])
        self.assertEqual(source.topics, [TOPIC])
        self.assertEqual(source.seed_batches, [])
        self.assertEqual([topic["kind"] for topic in result["topics"]], ["manual_topic", "manual_text"])
        self.assertEqual([entry[0] for entry in source.queried], [TOPIC, TOPIC, TEXT, TEXT])

    def test_year_balanced_rank_does_not_favor_one_extreme_citation_count(self):
        first_2025 = work(1, 2025, 5000, [authorship(1)])
        second_2025 = work(2, 2025, 100, [authorship(2), authorship(3)])
        first_2024 = work(3, 2024, 98, [authorship(2)])
        second_2024 = work(4, 2024, 10, [authorship(3, is_corresponding=True)])
        source = FixtureSource(works={
            (TEXT, 2025): [second_2025, first_2025],
            (TEXT, 2024): [second_2024, first_2024],
        })
        result = self.rank(source, topics=[TEXT])
        self.assertEqual(result["status"], "ok")
        self.assertEqual([author["author_id"] for author in result["candidates"]], ["A2", "A3"])
        first, second = result["candidates"]
        self.assertEqual((first["field_paper_count"], first["field_year_count"]), (2, 2))
        self.assertEqual([paper["citation_rank"] for paper in first["field_papers"]], [1, 2])
        self.assertEqual(second["field_papers"][-1]["role"], "first and corresponding")
        self.assertEqual(first["field_papers"][0]["citation_percentile"], 0.94)
        self.assertEqual(first["field_papers"][0]["doi"], doi(3))

    def test_overlapping_queries_and_duplicate_index_entries_do_not_repeat_a_doi(self):
        common = work(1, 2025, 50, [authorship(1)])
        duplicate = {**common, "id": "W999", "cited_by_count": 40}
        source = FixtureSource(works={(TEXT, 2025): [common, duplicate], (TOPIC, 2025): [common]})
        result = self.rank(source, topics=[TEXT, TOPIC], first_year=2025)
        self.assertEqual(result["status"], "no_match")
        self.assertEqual(result["coverage"]["unique_doi_works"], 1)
        self.assertEqual(result["candidates"], [])

    def test_topic_year_relevance_retraction_missing_doi_and_nonhuman_authors(self):
        consortium = authorship(8, author={"id": "A8", "display_name": "Consortium", "type": "organization"})
        authors = [authorship(2), consortium]
        source = FixtureSource(works={(TOPIC, 2025): [
            work(1, 2025, 200, authors, doi=None),
            work(2, 2024, 200, authors), work(3, 2025, 200, authors, is_retracted=True),
            work(4, 2025, 200, authors, primary_topic={"id": "T999"}), work(5, 2025, 200, authors, type="dataset"),
            work(6, 2025, 100, authors), work(7, 2025, 80, authors, citation_normalized_percentile=None),
        ]})
        result = self.rank(source, topics=[TOPIC], first_year=2025)
        self.assertEqual(result["coverage"]["work_results_missing_doi"], 1)
        self.assertEqual(result["coverage"]["unique_doi_works"], 2)
        self.assertEqual([author["author_id"] for author in result["candidates"]], ["A2"])
        papers = result["candidates"][0]["field_papers"]
        self.assertEqual([paper["citation_rank"] for paper in papers], [2, 3])
        self.assertEqual([paper["doi"] for paper in papers], [doi(6), doi(7)])
        self.assertIsNone(papers[1]["citation_percentile"])

    def test_alias_and_orcid_are_provenance_carried_through_the_field_evidence(self):
        canonical = authorship(1, author={
            "id": "A1", "display_name": "Ada Y. Lee", "orcid": "https://orcid.org/0000-0002-1825-0097",
        }, raw_author_name="A. Y. Lee")
        source = FixtureSource(works={(TEXT, 2025): [
            work(1, 2025, 100, [canonical]),
            work(2, 2025, 90, [canonical]),
        ]})
        report = self.rank(source, topics=[TEXT])
        researcher, = report["candidates"]
        self.assertEqual(researcher["aliases"], ["A. Y. Lee"])
        self.assertEqual(researcher["orcid"], "https://orcid.org/0000-0002-1825-0097")

    def test_partial_buckets_preserve_valid_candidates_and_budget_exhaustion_stops_queries(self):
        source = FixtureSource(works={
            (TEXT, 2025): [work(1, 2025, 30, [authorship(2)]), work(2, 2025, 20, [authorship(2)])],
            (TEXT, 2024): field.SourceUnavailable("OpenAlex returned HTTP 429.", stop=True),
        })
        result = self.rank(source, topics=[TEXT, "unused topic"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual((result["coverage"]["topic_years_completed"], result["coverage"]["topic_years_requested"]), (1, 4))
        self.assertEqual([entry[0] for entry in source.queried], [TEXT, TEXT])
        self.assertIn("429", result["coverage_warnings"][0])
        self.assertEqual(result["candidates"][0]["author_id"], "A2")

    def test_bearer_auth_and_scoped_query_stay_out_of_url(self):
        response = Mock(status_code=200)
        response.json.return_value = {"results": []}
        with patch.dict("os.environ", {"OPENALEX_API_KEY": "fixture-key"}), \
                patch.object(field.config, "load", return_value={}), \
                patch.object(field.requests, "get", return_value=response) as get:
            transport = field.OpenAlexSource()
            self.assertEqual(transport.top_works({"id": None, "label": TEXT}, 2025, 20), [])
        _, kwargs = get.call_args
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer fixture-key"})
        self.assertEqual(kwargs["params"]["search.title_and_abstract"], TEXT)
        self.assertNotIn("api_key", kwargs["params"])
        self.assertIn("publication_year:2025", kwargs["params"]["filter"])
        self.assertEqual(kwargs["params"]["sort"], "cited_by_count:desc")

    def test_timed_out_success_is_not_counted_as_a_completed_result(self):
        response = Mock(status_code=200)
        response.json.return_value = {"meta": {"timed_out": True}, "results": []}
        with patch.object(field.config, "load", return_value={}), \
                patch.object(field.requests, "get", return_value=response):
            result = self.rank(field.OpenAlexSource(), topics=[TEXT], first_year=2025)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["coverage"]["topic_years_completed"], 0)
        self.assertIn("timed out", result["coverage_warnings"][0])


def live_probe() -> int:
    report = field.rank_candidates(profile_dois={}, topics=[TEXT], first_year=2024, last_year=2025)
    preview = {**report, "candidates": report["candidates"][:2]}
    print(json.dumps(preview, ensure_ascii=False, indent=2))
    return int(report["status"] != "ok")


if __name__ == "__main__":
    if sys.argv[1:] == ["--live"]:
        raise SystemExit(live_probe())
    unittest.main()
