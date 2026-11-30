from http.server import HTTPServer
import json
import os
import threading
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from api.sync import handler, run_pending
from cloud.storage import empty_state


class RuntimeWrappedHandler(handler):
    # Vercel adds this method above the application's class in its MRO.
    def handle_request(self):
        getattr(self, "do_" + self.command)()


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), RuntimeWrappedHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.env = patch.dict(os.environ, {"CRON_SECRET": "synthetic-admin-key"}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def tearDown(self):
        self.server.shutdown()
        self.thread.join()
        self.server.server_close()

    def request(self, data=None, key=None, query=""):
        headers = {"Authorization": "Bearer " + key} if key else {}
        request = Request("http://127.0.0.1:" + str(self.server.server_port) + query,
            data=json.dumps(data).encode() if data is not None else None, headers=headers)
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def test_unauthenticated_status_is_private(self):
        self.assertEqual(self.request()[0], 401)

    def test_authenticated_unconfigured_status_reports_missing_setup(self):
        code, value = self.request(key="synthetic-admin-key")
        self.assertEqual(code, 503)
        self.assertIn("DATABASE_URL", value["missing"])

    def test_unknown_post_action_is_rejected(self):
        self.assertEqual(self.request({"action": "erase"}, "synthetic-admin-key")[0], 400)

    def test_preview_cannot_write_or_consume_real_pending_work(self):
        values = {"SYNC_ENABLED": "true", "DROPBOX_VAULT_PATH": "/obsidian/example-vault",
            "DROPBOX_APP_KEY": "synthetic", "DROPBOX_APP_SECRET": "synthetic",
            "DROPBOX_REFRESH_TOKEN": "synthetic", "DROPBOX_ACCOUNT_ID": "synthetic",
            "NOTION_TOKEN": "synthetic", "NOTION_PARENT_ID": "12345678-1234-4234-8234-123456789abc"}
        store = MagicMock()
        store.acquire.return_value = (empty_state(), 7, 0)
        with patch.dict(os.environ, values), patch("api.sync.CloudBridge") as engine:
            engine.return_value.run.return_value = []
            result = run_pending(store, dry_run=True)
        self.assertEqual(result["status"], "preview")
        self.assertFalse(engine.call_args.kwargs["enabled"])
        store.finish.assert_not_called()
        store.release.assert_called_once()

    def configure_pairs(self):
        pairs = [
            {"id": "knowledge", "NOTION_PARENT_ID": "12345678-1234-4234-8234-123456789abc",
             "DROPBOX_VAULT_PATH": "/obsidian/knowledge"},
            {"id": "blog", "NOTION_PARENT_ID": "87654321-4321-4321-8321-cba987654321",
             "DROPBOX_VAULT_PATH": "/obsidian/blog", "INCLUDE_DATABASES": "true",
             "NOTION_REFERENCE_ONLY": "true"},
        ]
        os.environ.update({key: "synthetic" for key in (
            "DATABASE_URL", "NOTION_TOKEN", "DROPBOX_APP_KEY", "DROPBOX_APP_SECRET",
            "DROPBOX_REFRESH_TOKEN", "DROPBOX_ACCOUNT_ID")})
        os.environ.update(SYNC_PAIRS=json.dumps(pairs), SYNC_ENABLED="true")

    def test_all_pairs_run_with_independent_configuration(self):
        self.configure_pairs()
        with patch("api.sync.store_from_env") as factory, patch("api.sync.run_pending") as run:
            run.return_value = {"status": "complete", "events": []}
            code, result = self.request({"action": "cron"}, "synthetic-admin-key")
        self.assertEqual(code, 200)
        self.assertEqual(set(result["syncs"]), {"knowledge", "blog"})
        self.assertEqual([call.args[0]["DROPBOX_VAULT_PATH"] for call in factory.call_args_list],
                         ["/obsidian/knowledge", "/obsidian/blog"])
        self.assertEqual([call.kwargs["config"]["NOTION_REFERENCE_ONLY"] for call in run.call_args_list],
                         ["false", "true"])
        self.assertNotIn("DROPBOX_VAULT_PATH", os.environ)
        self.assertEqual(factory.return_value.__enter__.return_value.enqueue.call_count, 2)

    def test_failure_in_one_pair_does_not_skip_the_other(self):
        self.configure_pairs()
        with patch("api.sync.store_from_env") as factory, patch("api.sync.run_pending") as run:
            factory.side_effect = [RuntimeError("sensitive-dsn-example"), MagicMock()]
            run.return_value = {"status": "complete", "events": []}
            code, result = self.request({"action": "cron"}, "synthetic-admin-key")
        self.assertEqual(code, 503)
        self.assertEqual(result["syncs"]["blog"]["status"], "complete")
        self.assertNotIn("sensitive-dsn-example", json.dumps(result))
        run.assert_called_once()

    def test_select_pair_and_reject_unknown_pair(self):
        self.configure_pairs()
        with patch("api.sync.store_from_env") as factory:
            factory.return_value.__enter__.return_value.status.return_value = {"mapped_notes": 54}
            code, result = self.request(key="synthetic-admin-key", query="?sync=blog")
            bad_code, _ = self.request({"action": "run", "sync": "missing"}, "synthetic-admin-key")
        self.assertEqual((code, result["mapped_notes"]), (200, 54))
        self.assertEqual(bad_code, 400)
        factory.assert_called_once()
        self.assertEqual(factory.call_args.args[0]["DROPBOX_VAULT_PATH"], "/obsidian/blog")

    def test_verification_stays_with_first_pair(self):
        self.configure_pairs()
        with patch("api.sync.store_from_env") as factory:
            factory.return_value.__enter__.return_value.verification.return_value = "synthetic-candidate"
            code, result = self.request({"action": "verification"}, "synthetic-admin-key")
        self.assertEqual(code, 200)
        self.assertEqual(result["verification_token"], "synthetic-candidate")
        self.assertEqual(factory.call_args.args[0]["DROPBOX_VAULT_PATH"], "/obsidian/knowledge")


if __name__ == "__main__":
    unittest.main()
