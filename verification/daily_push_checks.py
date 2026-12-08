"""Verify daily watches and digest recovery using isolated SQLite and Zotero fixtures."""

from __future__ import annotations

import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import mkdtemp
from threading import Barrier
from unittest.mock import Mock, patch

from lit import daily, inbox, watch
from lit.library import LibraryError, LibraryUnavailable


REPORT_DAY = "2026-12-07"
FIRST_DAY = "2026-12-05"
DOI = "10.5555/followed"
SECOND_DOI = "10.5555/second"
KNOWN_DOI = "10.5555/known"
ADA_COLLECTION = "People/Ada"
GRACE_COLLECTION = "People/Grace"


def paper(doi=DOI, publication_date=REPORT_DAY, **fields):
    return {
        "doi": doi, "publication_date": publication_date, "title": "Source paper title",
        "source": "Fixture source", **fields,
    }


class InterruptedSave(BaseException):
    """Simulate the process ending after the remote insert."""


class FixtureLibrary:
    def __init__(self):
        self.papers = {}
        self.writes = 0
        self.unavailable = False
        self.interrupt = False
        self.calls = []
        self.failed_collections = set()
        self.removed_memberships = {}

    def save(self, doi, collection=None, *, before_create):
        self.calls.append((doi, collection))
        if self.unavailable:
            raise LibraryUnavailable("Fixture Zotero timed out before lookup.")
        if collection in self.failed_collections:
            raise LibraryError("Fixture collection could not be confirmed.")
        item = self.papers.get(doi)
        status = "existing"
        if item is None:
            before_create()
            self.writes += 1
            item = {"doi": doi, "item_key": f"ITEM{self.writes:04d}", "title": "Canonical Zotero title", "abstract": ""}
            self.papers[doi] = item
            status = "created"
        if collection:
            memberships = item.setdefault("collections", [])
            if collection not in memberships:
                memberships.append(collection)
            if self.removed_memberships.get(collection) in memberships:
                memberships.remove(self.removed_memberships[collection])
        if self.interrupt and status == "created":
            raise InterruptedSave
        return {**item, "status": status, "collection_key": collection}


class DailyPushChecks(unittest.TestCase):
    def setUp(self):
        fixtures = Path(__file__).resolve().parent / "management-fixtures"
        fixtures.mkdir(exist_ok=True)
        self.state = Path(mkdtemp(prefix="daily-", dir=fixtures)) / "state.sqlite3"
        self.profile_settings = {}
        patched = patch.object(watch, "_load_profile", side_effect=lambda name: {
            "name": name, "s2_ids": ["fixture-id"], **self.profile_settings.get(name, {}),
        })
        patched.start()
        self.addCleanup(patched.stop)
        self.library = FixtureLibrary()

    def subscribe(self, *names):
        for name in names:
            watch.add_author(name, path=self.state)

    def configure(self, name, collection):
        self.profile_settings[name] = {"zotero_collection_path": collection}

    def run_day(self, papers=(), *, date=REPORT_DAY, warning=None, dry_run=False):
        return daily.run(date=date, path=self.state, dry_run=dry_run, library=self.library,
                         fetch=lambda profile: (list(papers), warning))

    def test_window_intersects_followed_profiles_and_uses_exact_dates(self):
        self.subscribe("Ada", "Grace")
        self.library.papers[KNOWN_DOI] = {
            "doi": KNOWN_DOI, "item_key": "KNOWN001", "title": "Existing title",
            "abstract": "<jats:p>Actual &amp; available abstract.</jats:p>",
        }
        records = [
            paper("https://doi.org/10.5555/FOLLOWED", FIRST_DAY, abstract="Original abstract from source."),
            paper(KNOWN_DOI), paper("10.5555/old", "2026-12-04"), paper("10.5555/future", "2026-12-08"),
            paper("10.5555/partial", "2026-12"), paper("10.5555/invalid", "2026-11-31"),
            paper("10.5555/iso-week", "2026-W49-6"), paper(None),
        ]
        result = self.run_day(records)
        self.assertEqual((result["status"], result["window_start"], result["window_end"]), ("ok", FIRST_DAY, REPORT_DAY))
        self.assertEqual((result["created"], result["recovered"], result["existing"], result["report_pending"]), (1, 0, 1, 1))
        self.assertEqual(self.library.writes, 1)
        new = next(row for row in result["papers"] if row["doi"] == DOI)
        self.assertEqual((new["title"], new["abstract"], new["abstract_source"]),
                         ("Canonical Zotero title", "Original abstract from source.", "Fixture source"))
        self.assertEqual(new["followed_authors"], ["Ada", "Grace"])
        self.assertEqual(new["watch_ids"], ["author:Ada", "author:Grace"])
        existing = next(row for row in result["papers"] if row["doi"] == KNOWN_DOI)
        self.assertEqual((existing["status"], existing["report_pending"], existing["abstract_source"]),
                         ("existing", False, "Zotero"))
        self.assertEqual(existing["abstract"], "Actual & available abstract.")
        self.assertEqual([row["status"] for row in inbox.list_candidates(path=self.state)], ["saved", "saved"])
        for source in result["runs"]:
            self.assertEqual((source["skipped_no_doi"], source["skipped_no_date"], source["skipped_outside_window"]),
                             (1, 3, 2))

    def test_undelivered_survives_empty_runs_and_acknowledges_idempotently(self):
        self.subscribe("Ada")
        result = self.run_day([paper()])
        self.assertIsNone(result["papers"][0]["abstract"])
        self.assertIsNone(result["papers"][0]["abstract_source"])
        repeated = self.run_day(date="2026-12-20")
        self.assertEqual((repeated["created"], repeated["report_pending"], repeated["papers"][0]["doi"]), (0, 1, DOI))
        self.assertEqual(daily.acknowledge([DOI.upper(), DOI], path=self.state)["acknowledged"], 1)
        self.assertEqual(daily.acknowledge([DOI], path=self.state)["acknowledged"], 0)
        self.assertEqual(self.run_day([paper()])["papers"], [])
        self.assertEqual(self.library.writes, 1)

    def test_ack_is_atomic_and_rejects_unsaved_or_existing_dois(self):
        self.subscribe("Ada")
        self.library.papers[KNOWN_DOI] = {"doi": KNOWN_DOI, "item_key": "KNOWN001", "title": "Already here"}
        self.run_day([paper(), paper(KNOWN_DOI)])
        with self.assertRaisesRegex(ValueError, "No created daily digest entry"):
            daily.acknowledge([DOI, KNOWN_DOI], path=self.state)
        self.assertEqual(self.run_day()["report_pending"], 1)

    def test_dry_run_previews_candidates_without_mutating_watch_or_library(self):
        self.subscribe("Ada")
        self.configure("Ada", ADA_COLLECTION)
        with patch.object(daily, "Library") as gateway, patch.object(daily.config, "has_web_credentials", return_value=False):
            result = daily.run(date=REPORT_DAY, path=self.state, dry_run=True, fetch=lambda profile: ([paper()], None))
        gateway.assert_not_called()
        self.assertEqual(result["write_setup"]["status"], "not_configured")
        self.assertEqual((result["status"], result["created"], result["report_pending"]), ("ok", 0, 0))
        self.assertEqual(result["papers"][0]["status"], "eligible")
        self.assertEqual(result["papers"][0]["collection_paths"], [ADA_COLLECTION])
        self.assertEqual(result["papers"][0]["collection_paths_pending"], [ADA_COLLECTION])
        self.assertEqual(inbox.list_candidates(path=self.state), [])
        self.assertIsNone(watch.list_watches(path=self.state)[0]["last_run"])

    def test_missing_credentials_leave_retryable_rows_and_no_report(self):
        self.subscribe("Ada")
        with patch.object(daily, "Library") as library, \
                patch.object(daily.config, "has_web_credentials", return_value=False):
            result = daily.run(date=REPORT_DAY, path=self.state, fetch=lambda profile: ([paper()], None))
        library.assert_not_called()
        self.assertEqual((result["status"], result["failed"], result["report_pending"]), ("partial", 1, 0))
        self.assertEqual(result["write_setup"]["status"], "not_configured")
        self.assertIn("LIT_ZOTERO_WEB_API_KEY", result["papers"][0]["error"])
        self.assertEqual(inbox.get_candidate(f"doi:{DOI}", path=self.state)["status"], "pending")
        self.assertEqual(self.run_day(date="2026-12-20")["created"], 1)

    def test_source_failures_report_partial_or_failed_and_keep_pending_queue(self):
        self.subscribe("Ada")
        result = self.run_day([paper()], warning="Semantic Scholar returned 429 for another profile ID.")
        self.assertEqual((result["status"], result["runs"][0]["status"], result["created"]), ("partial", "partial", 1))

        def unavailable(profile):
            raise RuntimeError("Fixture provider unavailable (429).")

        result = daily.run(date=REPORT_DAY, path=self.state, fetch=unavailable, library=self.library)
        self.assertEqual((result["status"], result["report_pending"]), ("partial", 1))
        daily.acknowledge([DOI], path=self.state)
        result = daily.run(date=REPORT_DAY, path=self.state, fetch=unavailable, library=self.library)
        self.assertEqual((result["status"], result["report_pending"]), ("failed", 0))
        self.assertIn("(429)", result["runs"][0]["error"])

    def test_retry_without_prior_creation_intent_does_not_turn_existing_into_recovered(self):
        self.subscribe("Ada")
        self.library.unavailable = True
        self.assertEqual(self.run_day([paper()])["failed"], 1)
        self.library.unavailable = False
        self.library.papers[DOI] = {"doi": DOI, "item_key": "OTHERS01", "title": "Saved by another workflow"}
        result = self.run_day(date="2026-12-20")
        self.assertEqual((result["existing"], result["recovered"], result["report_pending"]), (1, 0, 0))

    def test_interruption_recovers_confirmed_presence_after_write_attempt(self):
        self.subscribe("Ada")
        self.library.interrupt = True
        with self.assertRaises(InterruptedSave):
            self.run_day([paper()])
        self.assertEqual(inbox.get_candidate(f"doi:{DOI}", path=self.state)["status"], "pending")
        self.library.interrupt = False
        result = self.run_day(date="2026-12-20")
        self.assertEqual((result["created"], result["existing"], result["recovered"], result["report_pending"]), (0, 0, 1, 1))
        self.assertEqual(result["papers"][0]["status"], "recovered")
        self.assertEqual(self.library.writes, 1)
        self.assertEqual(self.run_day()["papers"][0]["status"], "recovered")
        self.assertEqual(daily.acknowledge([DOI], path=self.state)["acknowledged"], 1)

    def test_dismissed_papers_never_write_during_fresh_fetch_or_retry(self):
        self.subscribe("Ada")
        self.library.unavailable = True
        self.assertEqual(self.run_day([paper()])["failed"], 1)
        inbox.dismiss(f"doi:{DOI}", path=self.state)
        self.library.unavailable = False
        result = self.run_day([paper()])
        self.assertEqual((result["papers"], self.library.writes), ([], 0))
        self.assertEqual(inbox.get_candidate(f"doi:{DOI}", path=self.state)["status"], "dismissed")
        self.assertEqual(self.run_day([paper()], dry_run=True)["papers"], [])

    def test_concurrent_runs_save_one_record(self):
        self.subscribe("Ada")
        barrier = Barrier(2)

        def synchronized_fetch(profile):
            barrier.wait(timeout=5)
            return [paper()], None

        def work():
            return daily.run(date=REPORT_DAY, path=self.state, fetch=synchronized_fetch, library=self.library)

        with ThreadPoolExecutor(2) as workers:
            first, second = workers.submit(work), workers.submit(work)
            results = [entry.result(timeout=10) for entry in (first, second)]
        self.assertEqual(self.library.writes, 1)
        self.assertEqual(sum(row["created"] for row in results), 1)
        self.assertEqual(self.run_day()["report_pending"], 1)

    def test_no_watches_and_invalid_report_day_are_explicit(self):
        result = self.run_day([paper(SECOND_DOI)])
        self.assertEqual((result["status"], result["runs"], result["papers"]), ("no_watches", [], []))
        with self.assertRaisesRegex(ValueError, "valid YYYY-MM-DD"):
            self.run_day(date="2026-12")

    def test_existing_paper_routes_once_for_shared_destination_and_preserves_other_collections(self):
        self.subscribe("Ada", "Grace", "Lin")
        self.configure("Ada", " People / Ada ")
        self.configure("Grace", ADA_COLLECTION)
        self.profile_settings["Lin"] = {"zotero_collection": "Legacy only"}
        self.library.papers[DOI] = {
            "doi": DOI, "item_key": "OTHER001", "title": "Earlier paper", "collections": ["Unrelated"],
        }
        result = self.run_day([paper()])
        self.assertEqual((result["existing"], result["created"], result["report_pending"]), (1, 0, 0))
        self.assertEqual(self.library.calls, [(DOI, ADA_COLLECTION)])
        self.assertEqual(self.library.papers[DOI]["collections"], ["Unrelated", ADA_COLLECTION])
        self.assertEqual(result["papers"][0]["collection_paths"], [ADA_COLLECTION])
        self.assertEqual(result["papers"][0]["collection_paths_pending"], [])

    def test_waits_for_all_targets_before_reporting_and_recovers_a_confirmed_partial_create(self):
        self.subscribe("Ada", "Grace")
        self.configure("Ada", ADA_COLLECTION)
        self.configure("Grace", GRACE_COLLECTION)
        self.library.failed_collections.add(GRACE_COLLECTION)
        result = self.run_day([paper()])
        self.assertEqual((result["status"], result["failed"], result["report_pending"]), ("partial", 1, 0))
        self.assertEqual(result["papers"][0]["collection_paths_pending"], [GRACE_COLLECTION])
        self.assertEqual(self.library.papers[DOI]["collections"], [ADA_COLLECTION])
        self.assertEqual(inbox.get_candidate(f"doi:{DOI}", path=self.state)["status"], "pending")
        with self.assertRaisesRegex(ValueError, "No created daily digest entry"):
            daily.acknowledge([DOI], path=self.state)

        self.library.failed_collections.clear()
        result = self.run_day(date="2026-12-20")
        self.assertEqual((result["created"], result["recovered"], result["report_pending"]), (1, 0, 1))
        self.assertEqual(self.library.writes, 1)
        self.assertEqual(self.library.papers[DOI]["collections"], [ADA_COLLECTION, GRACE_COLLECTION])
        self.assertEqual(result["papers"][0]["collection_paths_pending"], [])
        self.assertEqual(daily.acknowledge([DOI], path=self.state)["acknowledged"], 1)

    def test_lost_create_response_checks_all_requested_memberships_before_recovering(self):
        self.subscribe("Ada", "Grace")
        self.configure("Ada", ADA_COLLECTION)
        self.configure("Grace", GRACE_COLLECTION)
        self.library.interrupt = True
        with self.assertRaises(InterruptedSave):
            self.run_day([paper()])
        self.assertEqual(self.library.papers[DOI]["collections"], [ADA_COLLECTION])
        self.library.interrupt = False
        result = self.run_day(date="2026-12-20")
        self.assertEqual((self.library.writes, result["recovered"], result["report_pending"]), (1, 1, 1))
        self.assertEqual(result["papers"][0]["collection_paths"], [ADA_COLLECTION, GRACE_COLLECTION])
        self.assertEqual(result["papers"][0]["collection_paths_pending"], [])

    def test_prior_inbox_match_routes_an_existing_doi_when_only_other_watch_rediscovers_it(self):
        self.subscribe("Ada", "Grace")
        self.configure("Grace", GRACE_COLLECTION)
        watch.run("author:Grace", path=self.state, fetch=lambda profile, limit: [paper()])
        inbox.mark_saved(f"doi:{DOI}", "OTHER001", path=self.state)
        self.library.papers[DOI] = {"doi": DOI, "item_key": "OTHER001", "title": "Manually saved paper"}

        def discover(profile):
            return ([paper()] if profile["name"] == "Ada" else []), None

        preview = daily.run(date=REPORT_DAY, path=self.state, fetch=discover, library=self.library, dry_run=True)
        self.assertEqual(preview["papers"][0]["collection_paths_pending"], [GRACE_COLLECTION])
        self.assertEqual(self.library.calls, [])
        result = daily.run(date=REPORT_DAY, path=self.state, fetch=discover, library=self.library)
        self.assertEqual((result["existing"], result["report_pending"], self.library.writes), (1, 0, 0))
        self.assertEqual(self.library.papers[DOI]["collections"], [GRACE_COLLECTION])

    def test_new_recent_route_on_an_acknowledged_doi_does_not_repeat_digest(self):
        self.subscribe("Ada")
        self.configure("Ada", ADA_COLLECTION)
        self.assertEqual(self.run_day([paper()])["created"], 1)
        daily.acknowledge([DOI], path=self.state)

        self.subscribe("Grace")
        self.configure("Grace", GRACE_COLLECTION)
        result = self.run_day([paper()])
        self.assertEqual((result["created"], result["existing"], result["report_pending"]), (0, 1, 0))
        self.assertEqual(self.library.papers[DOI]["collections"], [ADA_COLLECTION, GRACE_COLLECTION])
        self.assertEqual(self.library.writes, 1)

    def test_preview_of_recent_known_paper_exposes_new_route_even_when_source_returns_no_papers(self):
        self.subscribe("Ada")
        self.assertEqual(self.run_day([paper()])["report_pending"], 1)
        self.configure("Ada", ADA_COLLECTION)
        prior_calls = self.library.calls.copy()
        preview = self.run_day(dry_run=True)
        self.assertEqual(preview["papers"][0]["collection_paths_pending"], [ADA_COLLECTION])
        self.assertEqual(preview["report_pending"], 0)
        self.assertEqual(self.library.calls, prior_calls)

        result = self.run_day()
        self.assertEqual((result["created"], result["existing"], result["report_pending"]), (0, 1, 1))
        self.assertEqual(result["papers"][0]["collection_paths_pending"], [])
        self.assertEqual(self.library.writes, 1)

    def test_new_route_blocks_acknowledging_previously_created_unreported_doi(self):
        self.subscribe("Ada")
        self.configure("Ada", ADA_COLLECTION)
        self.assertEqual(self.run_day([paper()])["report_pending"], 1)

        self.subscribe("Grace")
        self.configure("Grace", GRACE_COLLECTION)
        self.library.failed_collections.add(GRACE_COLLECTION)
        result = self.run_day([paper()])
        self.assertEqual((result["failed"], result["report_pending"]), (1, 0))
        with self.assertRaisesRegex(ValueError, "Collection confirmation remains pending"):
            daily.acknowledge([DOI], path=self.state)

        self.library.failed_collections.clear()
        result = self.run_day(date="2026-12-20")
        self.assertEqual(result["report_pending"], 1)
        self.assertEqual(len(result["papers"]), 1)
        self.assertEqual(result["papers"][0]["status"], "created")
        self.assertEqual(self.library.writes, 1)

    def test_path_correction_routes_pending_paper_after_the_window_advances(self):
        self.subscribe("Ada")
        self.configure("Ada", "People/Typo")
        self.library.failed_collections.add("People/Typo")
        self.assertEqual(self.run_day([paper()])["failed"], 1)
        self.configure("Ada", ADA_COLLECTION)
        result = self.run_day(date="2026-12-20")
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["papers"][0]["collection_paths"], [ADA_COLLECTION])

    def test_does_not_report_when_a_prior_membership_disappears_during_routing(self):
        self.subscribe("Ada", "Grace")
        self.configure("Ada", ADA_COLLECTION)
        self.configure("Grace", GRACE_COLLECTION)
        self.library.removed_memberships[GRACE_COLLECTION] = ADA_COLLECTION
        failed = self.run_day([paper()])
        self.assertEqual((failed["failed"], failed["report_pending"]), (1, 0))
        self.assertEqual(failed["papers"][0]["collection_paths_pending"], [ADA_COLLECTION])
        self.library.removed_memberships.clear()
        result = self.run_day()
        self.assertEqual((result["created"], result["report_pending"]), (1, 1))

    def test_semantic_scholar_uses_paced_transport_and_preserves_evidence(self):
        response = Mock()
        response.json.return_value = {"data": [
            {"externalIds": {"DOI": DOI}, "title": "Verified English title",
             "abstract": "Actual abstract.", "publicationDate": REPORT_DAY},
            {"externalIds": {}, "title": "No DOI", "publicationDate": REPORT_DAY},
        ]}
        records = []
        with patch.object(watch.s2_client, "get", return_value=response) as request:
            self.assertIsNone(watch._author_papers("fixture-id", {}, records))
        self.assertIn("abstract", request.call_args.kwargs["params"]["fields"].split(","))
        self.assertEqual((records[0]["abstract"], records[0]["publication_date"], records[1]["doi"]),
                         ("Actual abstract.", REPORT_DAY, None))


if __name__ == "__main__":
    unittest.main()
