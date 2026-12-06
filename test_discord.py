import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

import monitor as m


class WebhookCLI(unittest.TestCase):
    def setUp(self):
        contexts = contextlib.ExitStack()
        self.addCleanup(contexts.close)
        stack = contexts.enter_context
        folder = Path(stack(tempfile.TemporaryDirectory()))
        self.state = folder / "monitor.sqlite"
        self.digest = "https://discord.com/api/webhooks/123/test-digest"
        self.notice = "https://discord.com/api/webhooks/456/test-notice"
        self.slack = "https://hooks.slack.com/services/test/test/test-slack"
        self.env = stack(patch.dict(os.environ, {"DISCORD_WEBHOOK_URL": self.digest}, clear=True))
        stack(patch.object(sys, "argv", ["monitor.py", "--post", "--state", str(self.state)]))
        stack(patch.object(m, "fetch", return_value=None))
        self.opener = stack(patch("monitor.urllib.request.build_opener")).return_value
        self.stderr = stack(contextlib.redirect_stderr(io.StringIO()))
        self.calls = []
        self.replies = []
        self.opener.open.side_effect = self.respond
        self.link = "https://example.org/release"
        # A queued digest and its dependent notice from before the schema upgrade.
        blocks = [m.section("【更新】 @everyone <@123> " + "日😀" * 1600), m.source(self.link)]
        with contextlib.closing(sqlite3.connect(self.state)) as db:
            db.executescript(m.SCHEMA)
            db.execute("INSERT INTO messages VALUES(1,NULL,?)", (m.envelope("サービス更新日報", blocks),))
            db.execute("INSERT INTO messages VALUES(2,1,?)", (m.envelope("対応依頼｜要判断", [m.source(self.link)]),))
            db.commit()

    def respond(self, req, timeout):
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(req.get_header("Content-type"), "application/json")
        self.calls.append((req.full_url, json.loads(req.data)))
        reply = self.replies.pop(0) if self.replies else b'{"id":"123"}'
        if isinstance(reply, Exception):
            raise reply
        res = io.BytesIO(reply)
        res.headers = {}
        return res

    def test_discord_resume_then_separate_action(self):
        self.env["DISCORD_ACTION_WEBHOOK_URL"] = self.notice
        self.replies = [b'{"id":"1"}', b'{}']
        self.assertEqual(m.main(), 1)
        first, failed = self.calls
        self.assertEqual(m.main(), 0)
        self.assertEqual(self.calls[2], failed)
        self.assertEqual(self.calls.count(first), 1)
        self.assertTrue(all(url == self.digest + "?wait=true" for url, _ in self.calls[:-1]))
        self.assertEqual(self.calls[-1][0], self.notice + "?wait=true")
        self.assertIn("要判断", self.calls[-1][1]["content"])
        self.assertIn("<" + self.link + ">", self.calls[-2][1]["content"])
        text = "".join(body["content"] for _, body in [first, *self.calls[2:-1]])
        self.assertIn("@everyone <@123> " + "日😀" * 1600, text)
        for _, body in self.calls:
            self.assertEqual(body["allowed_mentions"], {"parse": []})
            self.assertLessEqual(len(body["content"].encode("utf-16-le")), 4000)
        count = len(self.calls)
        self.assertEqual(m.main(), 0)
        self.assertEqual(len(self.calls), count)
        for token in ("test-notice", "test-digest"):
            self.assertNotIn(token, self.stderr.getvalue())
            self.assertNotIn(token.encode(), self.state.read_bytes())

    def test_discord_rate_limit_and_notice_fallback(self):
        self.replies = [urllib.error.HTTPError(self.digest, 429, "", {},
                                              io.BytesIO(b'{"retry_after":2.5}'))]
        with patch.object(m.time, "sleep") as sleep:
            self.assertEqual(m.main(), 0)
            sleep.assert_called_once_with(2.5)
        self.assertEqual(self.calls[0], self.calls[1])
        self.assertTrue(all(url == self.digest + "?wait=true" for url, _ in self.calls))

    def test_long_rate_limit_defers_other_queued_digests(self):
        with contextlib.closing(sqlite3.connect(self.state)) as db:
            db.execute("INSERT INTO messages SELECT 3,NULL,body FROM messages WHERE id=1")
            db.commit()
        self.replies = [urllib.error.HTTPError(self.digest, 429, "", {"Retry-After": "42.5"}, None)]
        with patch.object(m.time, "sleep") as sleep:
            self.assertEqual(m.main(), 1)
            sleep.assert_not_called()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(m.main(), 0)
        self.assertEqual(self.calls[0], self.calls[1])

    def test_both_select_slack(self):
        self.env["SLACK_WEBHOOK_URL"] = self.slack
        self.replies = [b"ok", b"ok"]
        self.assertEqual(m.main(), 0)
        self.assertEqual([url for url, _ in self.calls], [self.slack, self.slack])
        self.assertTrue(all("blocks" in body for _, body in self.calls))

    def test_slack_only(self):
        del self.env["DISCORD_WEBHOOK_URL"]
        self.test_both_select_slack()

    def test_default_preview_preserves_legacy_state(self):
        sys.argv.remove("--post")
        before = self.state.read_bytes()
        with contextlib.redirect_stdout(io.StringIO()) as preview:
            self.assertEqual(m.main(), 0)
        self.assertIn("サービス更新日報", preview.getvalue())
        self.assertEqual(before, self.state.read_bytes())
        self.assertFalse(self.calls)
