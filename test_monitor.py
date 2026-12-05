import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
import urllib.error
import urllib.request

import monitor as m


class MonitorTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.db = stack.enter_context(m.database(None, False))
        self.cfg = m.config_from(m.ROOT / "services.json")
        self.html, self.a, self.b = self.cfg["services"]
        self.cfg["services"] = [self.a, self.b]
        self.fixture = json.loads((m.ROOT / "fixture.json").read_text())
        self.calls = []
        self.sent = []

    def items(self, s):
        return m.parse_feed(s, self.fixture[s["feed"]]["atom"].encode())

    def fetch(self, s, etag, modified):
        self.calls.append((s["name"], etag, modified))
        return None if etag else (self.items(s), "E", "D")

    def analyze(self, s, item):
        return self.fixture[s["feed"]]["assessment"]

    def cycle(self, fetch=None, analyze=None, send=None):
        with contextlib.redirect_stderr(io.StringIO()):
            return m.run(self.db, self.cfg, fetch or self.fetch, analyze or self.analyze,
                         send or self.sent.append)

    def test_first_run_cap_changed_and_reordered_entries(self):
        self.cfg["services"] = [self.a]
        base = self.items(self.a)[0]
        items = [dict(base, link=base["link"] + str(i)) for i in range(5)]
        analyze = Mock(side_effect=self.analyze)
        def load(*args):
            return items, "E", "D"
        self.assertTrue(self.cycle(load, analyze))
        self.assertEqual(analyze.call_count, 2)
        items.reverse()
        items[0]["title"] = "edited"
        items.insert(0, dict(base, link=base["link"] + "new"))
        self.assertTrue(self.cycle(load, analyze))
        self.assertEqual(analyze.call_count, 3)
        self.assertTrue(self.cycle(analyze=analyze))
        self.assertEqual(analyze.call_count, 3)
        self.assertEqual(self.calls[-1], (self.a["name"], "E", "D"))

    def test_fetch_and_model_failures_independent_with_304_replay(self):
        def broken(s, *args):
            if s == self.a:
                raise m.Problem("offline")
            return self.fetch(s, *args)
        self.assertFalse(self.cycle(broken))
        self.assertEqual(len(self.sent), 2)
        self.assertFalse(self.cycle(analyze=Mock(side_effect=m.Problem("model"))))
        self.assertTrue(self.cycle())
        self.assertEqual(len(self.sent), 3)
        self.assertTrue(self.cycle())
        self.assertEqual(len(self.sent), 3)

    def test_partial_delivery_and_order(self):
        def deliver(body):
            self.assertNotIn("対応依頼", json.loads(body)["text"])
            raise m.Problem("unavailable")
        self.assertFalse(self.cycle(send=deliver))
        self.assertEqual(len(self.sent), 0)
        def digest_only(body):
            if json.loads(body)["text"].startswith("対応依頼"):
                raise m.Problem("unavailable")
            self.sent.append(body)
        self.assertFalse(self.cycle(send=digest_only))
        self.assertTrue(self.cycle())
        self.assertTrue(self.cycle())
        self.assertEqual(len(set(self.sent)), 2)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("期限（原文）　Migrate CI consumers by 2030-06-30.", self.sent[-1])

    def test_dry_run_preserves_database(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.sqlite"
            with m.database(path, False):
                pass
            self.assertFalse(path.exists())
            with m.database(path, True) as disk:
                m.ingest(disk, self.b, 2, self.fetch)
            before = path.read_bytes()
            with m.database(path, False) as copy:
                self.assertTrue(m.run(copy, self.cfg, self.fetch, self.analyze, self.sent.append))
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(len(self.sent), 2)

    def test_fixture_ignores_webhook_and_state(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "unused"
            env = dict(os.environ, SLACK_WEBHOOK_URL="invalid")
            args = ["python3", str(m.ROOT / "monitor.py"), "--fixture", "--state", str(path)]
            self.assertIn("サービス更新日報", subprocess.check_output(args, env=env, text=True))
            self.assertNotEqual(subprocess.run(args + ["--post"], capture_output=True).returncode, 0)
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_source_and_deadline_validation(self):
        item = self.items(self.b)[0]
        a = dict(self.analyze(self.b, item)["changes"][0], deadline_quote="by 2040-01-01")
        self.assertEqual(m.assessment({"changes":[a]}, item)[0]["deadline_quote"], "")
        data = self.fixture[self.b["feed"]]["atom"].replace("https://github.com", "https://invalid.example")
        with self.assertRaises(m.Problem):
            m.parse_feed(self.b, data)

    def test_optional_notices_and_unsourced_deadlines(self):
        self.cfg["action_notices"] = False
        self.assertTrue(self.cycle())
        self.assertEqual(len(self.sent), 1)
        item = dict(self.items(self.b)[0], notes="Published by 2030-06-30. Deadline in v2.")
        for quote in ("Published by 2030-06-30.", "Deadline in v2.", "Migrate by 2030-06-30."):
            a = dict(self.analyze(self.b, item)["changes"][0], evidence="Published", deadline_quote=quote)
            self.assertEqual(m.assessment({"changes":[a]}, item)[0]["deadline_quote"], "")

    def test_cli_boundary(self):
        with patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "test-marker",
                                     "SLACK_WEBHOOK_URL": "unused"}, clear=False), \
                patch("monitor.shutil.which", return_value="/bin/claude"), \
                patch("monitor.subprocess.run") as call:
            call.return_value = subprocess.CompletedProcess([], 0, "{}")
            item = dict(self.items(self.a)[0], notes="untrusted-feed-value")
            m.claude(self.a, item)
        argv = call.call_args.args[0]
        kwargs = call.call_args.kwargs
        self.assertEqual(argv[argv.index("--tools")+1], "")
        self.assertNotIn("--bare", argv)
        self.assertNotIn("test-marker", " ".join(argv))
        self.assertNotIn("untrusted-feed-value", " ".join(argv))
        self.assertEqual(json.loads(kwargs["input"])["release"], item)
        self.assertNotIn("SLACK_WEBHOOK_URL", kwargs["env"])

    def test_rate_limit_and_retry_after(self):
        url = "https://example.com"
        error = urllib.error.HTTPError(url, 429, "limited", {"Retry-After": "4"}, None)
        with patch("monitor.urllib.request.build_opener") as op, patch("monitor.time.sleep") as sleep:
            op.return_value.open.side_effect = [error, contextlib.nullcontext(Mock(headers={}, read=lambda n: b"ok"))]
            self.assertEqual(m.request(urllib.request.Request(url, data=b"{}"))[0], b"ok")
            sleep.assert_called_once_with(4)
