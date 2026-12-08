"""Check layered local configuration with fixture credentials only."""

import os
from pathlib import Path
from tempfile import mkdtemp
from unittest import TestCase
from unittest.mock import patch

from lit.core import config
from lit.core.zotero_local import LocalZotero


class LocalConfigChecks(TestCase):
    def setUp(self):
        fixtures = Path(__file__).resolve().parent / "management-fixtures"
        fixtures.mkdir(exist_ok=True)
        self.root = Path(mkdtemp(prefix="local-config-", dir=fixtures))
        self.project = self.root / "project"
        self.project.mkdir()
        environment = {"LOCALAPPDATA": str(self.root / "appdata"), "LIT_ZOTERO_WEB_API_KEY": ""}
        for patcher in (patch.dict(os.environ, environment), patch.object(config, "_cache", None),
                        patch.object(config, "_SKILL_BASE", self.project)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.local = config.user_config_path()
        self.local.parent.mkdir(parents=True)

    def test_local_values_override_project_and_preserve_nested_siblings(self):
        (self.project / "config.yaml").write_text(
            "zotero:\n  library_type: user\n  library_id: 100\n  api_key: project-key\n"
            "watch:\n  options:\n    limit: 50\n    lookback: 7\n", encoding="utf-8",
        )
        self.local.write_text(
            "zotero:\n  library_id: 200\n  api_key: local-key\n"
            "semantic_scholar:\n  api_key: fixture-scholar-key\n"
            "watch:\n  options:\n    limit: 20\n", encoding="utf-8",
        )
        self.assertEqual(config.load()["watch"], {"options": {"limit": 20, "lookback": 7}})
        self.assertEqual(config.zotero()["api_key"], "local-key")
        self.assertEqual(config.load()["semantic_scholar"]["api_key"], "fixture-scholar-key")
        self.assertEqual(LocalZotero.from_config()._library, "/users/200")
        with patch.dict(os.environ, {"LIT_ZOTERO_WEB_API_KEY": "environment-key"}):
            self.assertEqual(config.zotero()["api_key"], "environment-key")

    def test_effective_config_can_come_entirely_from_user_directory(self):
        self.assertEqual(config.load(optional=True), {})
        self.local.write_text("zotero: {library_type: group, library_id: 300, api_key: fixture-key}\n",
                              encoding="utf-8")
        self.assertTrue(config.has_web_credentials())
        self.assertEqual(LocalZotero.from_config()._library, "/groups/300")

    def test_malformed_yaml_error_omits_credential_line(self):
        marker = "synthetic-secret-that-must-stay-out-of-errors"
        self.local.write_text(f"zotero: [api_key: {marker}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Could not read the configuration") as error:
            config.load(optional=True)
        self.assertNotIn(marker, str(error.exception))
        self.assertTrue(error.exception.__suppress_context__)
