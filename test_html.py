import contextlib
from email.message import Message
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import monitor as m
from html_source import MAX_ROWS


class HtmlTests(unittest.TestCase):
    def setUp(self):
        self.cfg = m.config_from(m.ROOT / "services.json")
        self.service = self.cfg["services"][0]
        self.cfg["services"] = [self.service]
        self.url = self.service["url"]
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.db = stack.enter_context(m.database(None, False))
        self.request = stack.enter_context(patch("monitor.request"))
        self.model = Mock(side_effect=self.select_rows)
        self.sent = []

    def select_rows(self, prompt, payload):
        return {"entries": [dict(title_row=r["i"], evidence_rows=[r["i"]+1],
                                 generated_title=f"model paraphrase {self.model.call_count}")
                            for r in payload["rows"] if r["heading"] == "h2"]}

    def load(self, body, etag):
        headers = Message()
        headers["Content-Type"] = "text/html; charset=utf-8"
        headers["ETag"] = etag
        self.request.return_value = body.encode(), headers

    def run_once(self):
        def assess(s, item):
            return {"changes": [dict(evidence=item["notes"].splitlines()[-1], rollout=None,
                                     category="新機能・改善", summary=item["title"],
                                     why="検証環境が対象です。", action="", deadline_quote="")]}
        with contextlib.redirect_stderr(io.StringIO()):
            return m.run(self.db, self.cfg, m.fetch, assess, self.sent.append, self.model)

    def test_original_repeat_chrome_added_and_retry(self):
        original = "<h2 id='one'>Release One</h2><p>First improvement.</p>"
        second = "<h2>Release Two</h2><p>Another improvement.</p>"
        self.load("<nav>old</nav><main>" + original + "</main>", "first")
        self.assertTrue(self.run_once())
        self.assertIn(self.url + "#one", self.sent[-1])
        self.load("<nav>new</nav><main>" + original + "</main>", "second")
        self.assertTrue(self.run_once())
        self.assertEqual(self.model.call_count, 1)
        # A banner inside main shifts the rows and forces rediscovery.
        self.load("<main><p>Site notice</p>" + original + "</main>", "third")
        self.assertTrue(self.run_once())
        self.assertEqual(self.model.call_count, 2)
        self.assertEqual(len(self.sent), 1)
        self.load("<main>" + second + original + "</main>", "fourth")
        self.model.side_effect = m.Problem("unavailable")
        self.assertFalse(self.run_once())
        self.model.side_effect = self.select_rows
        self.assertTrue(self.run_once())
        req = self.request.call_args.args[0]
        self.assertEqual(req.full_url, self.url)
        self.assertEqual(req.get_header("If-none-match"), "third")
        self.assertEqual(len(self.sent), 2)
        self.assertIn("Release Two", self.sent[-1])
        self.assertNotIn("Release One", self.sent[-1])
        self.assertTrue(self.run_once())
        self.assertEqual(len(self.sent), 2)

    def test_unsupported_and_invalid_discovery_never_advance_state(self):
        for body, response in [
            ("<script>render()</script>", None),
            ("<main>Enable JavaScript</main>", {"entries":[]}),
            ("<h2>A</h2><p>B</p>", {"entries":[{"title_row":0,"evidence_rows":[5]}]}),
            ("<h2>A</h2><h2>B</h2><p>Other entry</p>",
             {"entries":[{"title_row":0,"evidence_rows":[2]}]}),
        ]:
            with self.subTest(body=body):
                self.load(body, "bad")
                self.model.side_effect = None
                self.model.return_value = response
                self.assertFalse(self.run_once())
                for table in ("feeds", "releases", "messages"):
                    self.assertEqual(self.db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)

    def test_bounds_links_and_unanchored_entries(self):
        body = ("<script>private-js</script><main><h2>A</h2><p>Improvement</p>"
                "<h2><a href='https://other.example'>B</a></h2><p>Another</p>" +
                "<div>unused</div>" * 500 + "</main>")
        page = m.Page.read(self.url, body.encode())
        self.assertLessEqual(len(page.rows), MAX_ROWS)
        self.assertNotIn("private-js", str(page.rows))
        entries = page.entries(self.url, self.model)
        self.assertEqual([x["link"] for x in entries], [self.url]*2)
        self.assertNotEqual(entries[0]["id"], entries[1]["id"])

    def test_two_services_mixed_categories_real_payload_and_cli_preview(self):
        config = m.config_from(m.ROOT / "services.json")
        config["services"] = [self.service, config["services"][-1]]
        fixtures = json.loads((m.ROOT / "fixture.json").read_text())
        def fetch(service, *validators):
            f = fixtures[m.source_url(service)]
            if "url" in service:
                return m.Page.read(service["url"], f["html"].encode()), None, None
            return m.parse_feed(service, f["atom"].encode()), None, None
        def analyze(service, item):
            return fixtures[m.source_url(service)]["assessment"]
        def discover(prompt, data):
            return fixtures[data["page"]]["discovery"]
        self.assertTrue(m.run(self.db, config, fetch, analyze, self.sent.append, discover))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "services.json"
            path.write_text(json.dumps(config))
            output = subprocess.check_output(["python3", str(m.ROOT / "monitor.py"),
                                              "--config", str(path), "--fixture"], text=True)
        rendered = io.StringIO()
        with contextlib.redirect_stdout(rendered):
            for body in self.sent:
                m.preview(body)
        self.assertEqual(output, rendered.getvalue())
        digest = json.loads(self.sent[0])
        sections = [b["text"]["text"] for b in digest["blocks"] if "text" in b]
        self.assertEqual([s for s in sections if s.startswith(("■", "【"))],
                         ["■ Claude","【セキュリティ】","■ GitHub CLI","【廃止・互換性】","【不具合修正】"])
        self.assertEqual(sum(b["type"] == "context" for b in digest["blocks"]), 3)
        self.assertEqual(len(self.sent), 3)
        self.assertTrue(m.run(self.db, config, fetch, analyze, self.sent.append, discover))
        self.assertEqual(len(self.sent), 3)

    def test_duplicate_or_ungrounded_changes_are_retried(self):
        item = {"notes":"Added audit logs. Fixed date display."}
        first = dict(category="セキュリティ", evidence="Added audit logs.", summary="監査ログを追加。", rollout=None,
                     why="監査手順に関係します。", action="", deadline_quote="")
        for second in [dict(first, evidence="audit logs", category="新機能・改善", summary="監査機能を改善。"),
                       dict(first, evidence="A claim absent from the source.")]:
            with self.assertRaises(m.Problem):
                m.assessment({"changes":[first, second]}, item)
