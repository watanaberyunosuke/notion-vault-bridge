import json
import unittest
from unittest.mock import patch

from bridge import BridgeError
from cloud.pairs import sync_pairs
from cloud.storage import store_from_env


PARENT = "12345678-1234-4234-8234-123456789abc"


class PairTests(unittest.TestCase):
    def test_existing_state_keys_and_single_pair_settings_are_preserved(self):
        legacy = {"NOTION_PARENT_ID": PARENT, "DROPBOX_VAULT_PATH": "/obsidian/Knowledge",
                  "DATABASE_URL": "synthetic-dsn", "INCLUDE_DATABASES": "true"}
        self.assertEqual(sync_pairs(legacy), {"default": legacy})
        config = {**legacy, "SYNC_PAIRS": json.dumps([
            {"id": "knowledge", "NOTION_PARENT_ID": PARENT, "DROPBOX_VAULT_PATH": "/obsidian/Knowledge"}])}
        values = sync_pairs(config)["knowledge"]
        self.assertEqual(values["INCLUDE_DATABASES"], "false")
        self.assertEqual(values["NOTION_TRASH_DELETED"], "false")
        with patch("cloud.storage.PostgresStore") as factory:
            with store_from_env(values):
                pass
        factory.assert_called_once_with("synthetic-dsn", PARENT + ":/obsidian/knowledge")
        factory.return_value.close.assert_called_once()

    def test_deletion_policy_is_selected_per_pair(self):
        pairs = [{"id": "first", "NOTION_PARENT_ID": PARENT, "DROPBOX_VAULT_PATH": "/first",
                  "NOTION_TRASH_DELETED": "true"},
                 {"id": "second", "NOTION_PARENT_ID": PARENT, "DROPBOX_VAULT_PATH": "/second"}]
        values = sync_pairs({"SYNC_PAIRS": json.dumps(pairs)})
        self.assertEqual(values["first"]["NOTION_TRASH_DELETED"], "true")
        self.assertEqual(values["second"]["NOTION_TRASH_DELETED"], "false")

    def test_invalid_configuration_fails_before_opening_any_vault(self):
        valid = {"id": "knowledge", "NOTION_PARENT_ID": PARENT, "DROPBOX_VAULT_PATH": "/obsidian/knowledge"}
        for raw in ("secret-invalid-json", "{}", "[]", json.dumps([valid, valid]),
                    json.dumps([{**valid, "NOTION_PARENT_ID": None}]),
                    json.dumps([{**valid, "NOTION_TOKEN": "unapproved-override"}]),
                    json.dumps([{**valid, "NOTION_REFERENCE_ONLY": True}]),
                    json.dumps([valid, {**valid, "id": "nested", "DROPBOX_VAULT_PATH": "/obsidian/Knowledge/child"}]),
                    json.dumps([{**valid, "DROPBOX_VAULT_PATH": "/obsidian/../other"}])):
            with self.subTest(raw=raw), self.assertRaises(BridgeError) as error:
                sync_pairs({"SYNC_PAIRS": raw})
            self.assertNotIn("secret-invalid-json", str(error.exception))
