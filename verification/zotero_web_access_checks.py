"""Verify read-only Web API preflight and write reconciliation with fake Zotero."""

from unittest import TestCase
from unittest.mock import Mock, call, patch

import requests
from pyzotero import zotero_errors
from pyzotero.zotero import Zotero

from lit.library import Library, LibraryError, LibraryUnavailable, WebGateway

DOI = "10.5555/split-library"
KEY = "fixture-web-key"
ITEM_KEY = "PAPER222"
COLLECTION = "COLLE222"
PAPER = {"doi": DOI, "title": "Fixture paper", "item_type": "journalArticle"}


def item_record(*, doi=DOI, collections=None, item_key=ITEM_KEY):
    return {
        "key": item_key,
        "version": 33,
        "data": {
            "DOI": doi, "itemType": "journalArticle", "title": "Verified paper",
            "collections": list(collections or []),
        },
    }


def api_response(data, status=200):
    response = Mock(status_code=status, headers={})
    response.json.return_value = data
    return response


class ZoteroWebAccessChecks(TestCase):
    def setUp(self):
        self.web = Mock()
        self.web.top.return_value = []
        self.web.everything.side_effect = lambda page: page
        self.web.request.headers = {"Last-Modified-Version": "31"}
        self.web.collections.return_value = [{"key": COLLECTION, "data": {"name": "Reviewed"}}]
        self.web.create_items.return_value = {"successful": {"0": item_record()}}
        self.settings = {"library_type": "user", "library_id": "123", "api_key": KEY}
        self.start_patch(patch("lit.core.zotero._client", return_value=self.web))
        self.start_patch(patch("lit.library.config.has_web_credentials", return_value=True))
        self.start_patch(patch("lit.library.config.zotero", return_value=self.settings))
        self.get = self.start_patch(patch("lit.library.requests.get"))

    def start_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def test_personal_preflight_uses_read_only_endpoint_and_header(self):
        self.get.return_value = api_response({
            "userID": 123, "username": "Fixture", "access": {"user": {"library": True, "write": True}},
        })
        outcome = Library().check_write_access()
        self.assertEqual(outcome, {"status": "ok", "library_type": "user", "write_access": True})
        self.get.assert_called_once_with(
            "https://api.zotero.org/keys/current",
            headers={"Zotero-API-Version": "3", "Zotero-API-Key": KEY},
            timeout=(3, 10), allow_redirects=False,
        )
        self.assertFalse(self.web.method_calls)

    def test_personal_preflight_rejects_wrong_owner_and_read_only_key(self):
        tests = [(456, True, "different Zotero user"), (123, False, "read and write")]
        for user_id, write, message in tests:
            with self.subTest(user_id=user_id, write=write):
                self.get.return_value = api_response({
                    "userID": user_id, "access": {"user": {"library": True, "write": write}},
                })
                with self.assertRaisesRegex(LibraryUnavailable, message):
                    WebGateway().check_write_access()
        self.assertFalse(self.web.method_calls)

    def test_group_preflight_checks_target_scope(self):
        self.settings.update(library_type="group", library_id="456")
        self.get.return_value = api_response({
            "userID": 123, "access": {"groups": {"456": {"library": True, "write": True}}},
        })
        self.assertEqual(WebGateway().check_write_access()["library_type"], "group")
        self.get.assert_called_once()
        self.get.return_value = api_response({
            "userID": 123, "access": {"groups": {"789": {"library": True, "write": True}}},
        })
        with self.assertRaisesRegex(LibraryUnavailable, "read and write"):
            WebGateway().check_write_access()

    def test_all_groups_preflight_checks_target_user_role(self):
        self.settings.update(library_type="group", library_id="456")
        access = api_response({"userID": 123, "access": {"groups": {
            "456": {"library": True, "write": False}, "all": {"library": True, "write": True},
        }}})
        data = {"id": 456, "owner": 789, "members": [123]}
        self.get.side_effect = [access, api_response({"data": {**data, "libraryEditing": "members"}})]
        self.assertTrue(WebGateway().check_write_access()["write_access"])
        self.assertEqual([call.args[0] for call in self.get.call_args_list], [
            "https://api.zotero.org/keys/current", "https://api.zotero.org/groups/456",
        ])
        self.get.side_effect = [access, api_response({"data": {**data, "libraryEditing": "admins"}})]
        with self.assertRaisesRegex(LibraryUnavailable, "read and write"):
            WebGateway().check_write_access()

    def test_revoked_key_and_transport_error_never_expose_secret(self):
        self.get.return_value = api_response({"message": KEY}, status=403)
        with self.assertRaisesRegex(LibraryUnavailable, "did not accept") as revoked:
            WebGateway().check_write_access()
        self.assertNotIn(KEY, str(revoked.exception))

        self.get.side_effect = requests.ConnectionError(KEY)
        with self.assertRaisesRegex(LibraryUnavailable, "Could not reach") as unreachable:
            WebGateway().check_write_access()
        self.assertNotIn(KEY, str(unreachable.exception))
        self.assertTrue(unreachable.exception.__suppress_context__)

    def test_local_reads_and_web_create_use_distinct_gateways(self):
        local = Mock()
        local.items.return_value = [item_record()]
        self.web.item.return_value = item_record(collections=[COLLECTION])
        def stage():
            self.web.top.assert_called_once()
            self.web.create_items.assert_not_called()

        staged = Mock(side_effect=stage)
        with patch("lit.library.DesktopGateway", return_value=local) as desktop:
            library = Library()
            result = library.save(PAPER, collection="Reviewed", before_create=staged)
            self.assertEqual(result["status"], "created")
            self.assertEqual(result["item_key"], ITEM_KEY)
            self.assertEqual(result["title"], "Verified paper")
            desktop.assert_not_called()
            self.assertEqual(library.list_papers()[0]["doi"], DOI)
        local.items.assert_called_once()
        local.find_by_doi.assert_not_called()
        staged.assert_called_once_with()
        self.assertEqual([entry[0] for entry in self.web.method_calls], [
            "collections", "everything", "top", "everything", "create_items", "item",
        ])
        self.assertEqual(self.web.create_items.call_args.kwargs["last_modified"], 31)
        self.web.item.assert_called_once_with(ITEM_KEY)

    def test_update_confirms_actual_item_and_membership(self):
        existing = item_record()
        self.web.top.return_value = [existing]
        self.web.item.return_value = item_record(collections=[COLLECTION])
        staged = Mock()
        result = Library().save(PAPER, collection="Reviewed", before_create=staged)
        self.assertEqual(result["status"], "existing")
        self.assertTrue(result["collection_added"])
        update = self.web.update_item.call_args.args[0]
        self.assertEqual(update["version"], existing["version"])
        self.assertEqual(update["data"]["collections"], [COLLECTION])
        self.web.item.assert_called_once_with(ITEM_KEY)
        staged.assert_not_called()
        self.web.create_items.assert_not_called()

    def test_web_confirmation_rejects_wrong_doi_key_or_collection(self):
        candidates = [
            item_record(doi="10.5555/different", collections=[COLLECTION]),
            item_record(item_key="OTHER222", collections=[COLLECTION]),
            item_record(),
        ]
        for observed in candidates:
            with self.subTest(data=observed["data"]):
                self.web.item.return_value = observed
                with self.assertRaisesRegex(LibraryError, "did not confirm"):
                    Library().save(PAPER, collection="Reviewed")

    def test_lost_create_result_is_reconciled_from_fresh_exact_doi(self):
        def create_then_timeout(_data, last_modified):
            self.assertEqual(last_modified, 31)
            self.web.top.return_value = [item_record()]
            raise TimeoutError("mock response lost after remote commit")

        self.web.create_items.side_effect = create_then_timeout
        library = Library()
        with self.assertRaises(LibraryUnavailable):
            library.save(PAPER)
        self.assertEqual(library.save(PAPER)["status"], "existing")
        self.assertEqual(self.web.top.call_args_list, [call(), call()])
        self.web.create_items.assert_called_once()

    def test_precondition_conflict_does_not_retry_stale_write(self):
        self.web.create_items.side_effect = zotero_errors.PreConditionFailedError("mock conflict")
        with self.assertRaisesRegex(LibraryError, "Recheck the item and retry"):
            Library().save(PAPER)
        self.web.create_items.assert_called_once()
        self.web.item.assert_not_called()

    def test_missing_or_invalid_library_version_blocks_create(self):
        for headers in ({}, {"Last-Modified-Version": "unknown"}, {"Last-Modified-Version": "-1"}):
            with self.subTest(headers=headers):
                self.web.request.headers = headers
                with self.assertRaisesRegex(LibraryError, "valid library version for the DOI check"):
                    Library().save(PAPER)
        self.web.create_items.assert_not_called()

    def test_pyzotero_encodes_library_version_as_write_precondition(self):
        client = Zotero("123", "user", KEY)
        created = {"successful": {"0": item_record()}}
        for version in (0, 31):
            with self.subTest(version=version), patch.object(client, "_write", return_value=api_response(created)) as send:
                client.create_items([item_record()["data"]], last_modified=version)
                self.assertEqual(send.call_args.args, ("POST",))
                self.assertEqual(send.call_args.kwargs["headers"]["If-Unmodified-Since-Version"], str(version))
