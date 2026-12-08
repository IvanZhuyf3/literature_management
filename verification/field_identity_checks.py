"""Offline proofs for the DOI-based OpenAlex to Semantic Scholar author bridge."""

import unittest
from unittest.mock import Mock, patch

import requests

from lit import field_identity
from lit.core import s2_client


DOI_1 = "10.5555/a.1"
DOI_2 = "10.5555/a.2"
DOI_3 = "10.5555/a.3"


def paper(doi, identifier, authors):
    return {
        "externalIds": {"DOI": doi}, "paperId": identifier,
        "authors": [{"name": name, "authorId": author_id} for author_id, name in authors],
    }


def candidate(*dois, name="Ji‐Xin Cheng", **extra):
    return {
        "name": name,
        "author_id": "A123",
        "field_papers": [
            {"doi": doi, "work_id": f"W{index}", "url": f"https://openalex.org/W{index}"}
            for index, doi in enumerate(dois, start=1)
        ],
        **extra,
    }


class FieldIdentityChecks(unittest.TestCase):
    def test_unique_author_with_academic_name_variant_and_followed_evidence(self):
        source = Mock()
        source.papers.return_value = [
            paper(DOI_2.upper(), "s2-2", [("20", "Cheng, J.-X."), ("10", "Followed Author"), ("15", "Other Author")]),
            paper(DOI_1, "s2-1", [("20", "Ji-Xin Cheng"), ("10", "Followed Author"), ("11", "Another Followed Author")]),
        ]
        result = field_identity.resolve_identity(candidate(DOI_1, DOI_2), source=source, followed_ids={"10", "11", "20"})
        self.assertEqual(result["author_id"], "20")
        self.assertEqual(result["openalex_author_id"], "A123")
        self.assertEqual(result["semantic_scholar_name"], "Ji-Xin Cheng")
        self.assertEqual([(item["doi"], item["openalex_work_id"], item["semantic_scholar_paper_id"]) for item in result["evidence"]], [
            (DOI_1, "W1", "s2-1"), (DOI_2, "W2", "s2-2"),
        ])
        self.assertEqual(result["followed_author_ids"], ["10", "11"])
        self.assertEqual(result["followed_coauthorship"], [
            {"author_id": "10", "dois": [DOI_1, DOI_2]}, {"author_id": "11", "dois": [DOI_1]},
        ])
        source.papers.assert_called_once_with([DOI_1, DOI_2])

    def test_unicode_accents_are_supported(self):
        source = Mock()
        source.papers.return_value = [
            paper(DOI_1, "s2-1", [("20", "Herve Rigneault")]),
            paper(DOI_2, "s2-2", [("20", "Rigneault, H.")]),
        ]
        result = field_identity.resolve_identity(candidate(DOI_1, DOI_2, name="Hervé René Rigneault"), source=source)
        self.assertEqual(result["author_id"], "20")

    def test_known_alias_must_still_have_two_doi_matches(self):
        source = Mock()
        source.papers.return_value = [
            paper(DOI_1, "s2-1", [("20", "Maria Torres")]),
            paper(DOI_2, "s2-2", [("20", "M. Torres")]),
        ]
        canonical = candidate(DOI_1, DOI_2, name="María Torres Pérez")
        self.assertIsNone(field_identity.resolve_identity(canonical, source=source))
        canonical["name_aliases"] = ["María Torres"]
        self.assertEqual(field_identity.resolve_identity(canonical, source=source)["author_id"], "20")

    def test_cannot_infer_from_name_or_one_duplicate_doi(self):
        source = Mock()
        self.assertIsNone(field_identity.resolve_identity(candidate(), source=source))
        self.assertIsNone(field_identity.resolve_identity(candidate(DOI_1, f"https://doi.org/{DOI_1.upper()}"), source=source))
        source.papers.assert_not_called()

    def test_incompatible_full_names_do_not_take_the_same_initials(self):
        source = Mock()
        source.papers.return_value = [
            paper(DOI_1, "s2-1", [("20", "John Doe")]), paper(DOI_2, "s2-2", [("20", "John Doe")]),
        ]
        self.assertIsNone(field_identity.resolve_identity(candidate(DOI_1, DOI_2, name="James Doe"), source=source))

    def test_different_doi_returned_by_source_is_not_an_overlap(self):
        source = Mock()
        source.papers.return_value = [
            paper(DOI_1, "s2-1", [("20", "Ji-Xin Cheng")]),
            paper(DOI_3, "s2-3", [("20", "Ji-Xin Cheng")]),
        ]
        self.assertIsNone(field_identity.resolve_identity(candidate(DOI_1, DOI_2), source=source))

    def test_one_s2_paper_cannot_substantiate_two_independent_works(self):
        source = Mock()
        source.papers.return_value = [
            paper(DOI_1, "same-id", [("20", "Ji-Xin Cheng")]),
            paper(DOI_2, "same-id", [("20", "Ji-Xin Cheng")]),
        ]
        self.assertIsNone(field_identity.resolve_identity(candidate(DOI_1, DOI_2), source=source))

    def test_two_compatible_authors_on_one_byline_are_ambiguous(self):
        source = Mock()
        source.papers.return_value = [
            paper(DOI_1, "s2-1", [("20", "Ji-Xin Cheng"), ("21", "J. Cheng")]),
            paper(DOI_2, "s2-2", [("20", "Ji-Xin Cheng")]),
        ]
        self.assertIsNone(field_identity.resolve_identity(candidate(DOI_1, DOI_2), source=source))

    def test_split_author_ids_across_dois_are_ambiguous_even_with_a_majority(self):
        source = Mock()
        source.papers.return_value = [
            paper(DOI_1, "s2-1", [("20", "Ji-Xin Cheng")]),
            paper(DOI_2, "s2-2", [("20", "Ji-Xin Cheng")]),
            paper(DOI_3, "s2-3", [("21", "J. Cheng")]),
        ]
        self.assertIsNone(field_identity.resolve_identity(candidate(DOI_1, DOI_2, DOI_3), source=source))

    def test_repeated_same_author_id_in_a_byline_does_not_count_as_extra_work(self):
        source = Mock()
        source.papers.return_value = [
            paper(DOI_1, "s2-1", [("20", "Ji-Xin Cheng"), ("20", "J. Cheng")]), None,
        ]
        self.assertIsNone(field_identity.resolve_identity(candidate(DOI_1, DOI_2), source=source))

    def test_conflicting_records_for_the_same_doi_are_rejected(self):
        source = Mock()
        source.papers.return_value = [
            paper(DOI_1, "s2-1", [("20", "Ji-Xin Cheng")]),
            paper(DOI_1, "s2-1-duplicated", [("21", "Ji-Xin Cheng")]),
            paper(DOI_2, "s2-2", [("20", "Ji-Xin Cheng")]),
        ]
        self.assertIsNone(field_identity.resolve_identity(candidate(DOI_1, DOI_2), source=source))

    def test_only_eight_distinct_dois_are_batched_and_credentials_are_injected(self):
        response = Mock()
        response.json.return_value = [None] * 8
        source = field_identity.SemanticScholarIdentitySource(headers={"x-api-key": "fixture-only"})
        dois = [f"10.5555/topic.{index}" for index in range(12)]
        with patch.object(s2_client, "post", return_value=response) as post:
            self.assertIsNone(field_identity.resolve_identity(candidate(*dois), source=source))
        post.assert_called_once_with(
            "https://api.semanticscholar.org/graph/v1/paper/batch",
            headers={"x-api-key": "fixture-only"}, timeout=(5, 15),
            params={"fields": "paperId,externalIds,authors"}, json={"ids": [f"DOI:{doi}" for doi in dois[:8]]},
        )

    def test_upstream_errors_remain_distinct_from_insufficient_evidence(self):
        source = field_identity.SemanticScholarIdentitySource()
        with patch.object(s2_client, "post", side_effect=requests.ConnectionError("unavailable")):
            with self.assertRaisesRegex(field_identity.IdentitySourceUnavailable, "ConnectionError"):
                field_identity.resolve_identity(candidate(DOI_1, DOI_2), source=source)
        response = Mock()
        response.json.return_value = [None]
        with patch.object(s2_client, "post", return_value=response):
            with self.assertRaisesRegex(field_identity.IdentitySourceUnavailable, "incomplete response"):
                field_identity.resolve_identity(candidate(DOI_1, DOI_2), source=source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
