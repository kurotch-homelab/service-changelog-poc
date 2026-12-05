import contextlib
import copy
from email.message import Message
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import monitor as m


CONFIG = m.ROOT / "examples/rollout.json"


class RolloutTest(unittest.TestCase):
    def setUp(self):
        self.cfg = m.config_from(CONFIG)
        self.service = self.cfg["services"][0]
        fixtures = json.loads((m.ROOT / "fixture.json").read_text())
        self.example = fixtures[self.service["url"]]
        self.change = self.example["assessment"]["changes"][0]

    def test_fixture_plan_and_dry_run(self):
        with tempfile.TemporaryDirectory() as folder:
            config, state = Path(folder) / "config", Path(folder) / "state"
            for plan, mark, alerts in [("架空 Business","【要判断】",1), ("架空 Personal","対象外",0),
                                       ("未確認","適用要確認",1)]:
                self.service["plan"] = plan
                config.write_text(json.dumps(self.cfg))
                text = subprocess.check_output([sys.executable, str(m.ROOT/"monitor.py"), "--fixture",
                                                "--dry-run", "--config", str(config), "--state", str(state)], text=True)
                self.assertIn(mark, text)
                self.assertEqual(text.count("対応依頼｜"), alerts)
                self.assertIn("May 10, 2031", text)
                self.assertIn("展開・発効（原文）　Rollout starts June 1, 2031.", text)
                self.assertNotIn("00:00", text)
                self.assertFalse(state.exists())
                if plan != "架空 Business":
                    self.assertNotIn("【要判断】", text)

    def test_html_revised_deadline_and_repeat_through_post_entrypoint(self):
        responses = copy.deepcopy(self.example)
        sent = []
        def fake_request(req):
            self.assertEqual(req.full_url, self.service["url"])
            headers = Message()
            headers["Content-Type"] = "text/html"
            return responses["html"].encode(), headers
        def model(prompt, data):
            if "rows" in data:
                return responses["discovery"]
            self.assertEqual(data["plan"], self.service["plan"])
            return responses["assessment"]
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state"
            argv = ["monitor.py","--config",str(CONFIG),"--state",str(state),"--post"]
            with patch.object(sys, "argv", argv), patch.object(m, "request", side_effect=fake_request), \
                    patch.object(m, "model_json", side_effect=model), patch.object(m, "post", side_effect=sent.append):
                self.assertEqual(m.main(), 0)
                self.assertEqual(len(sent), 2)
                responses = json.loads(json.dumps(responses).replace("May 10", "May 17"))
                responses["html"] = responses["html"].replace("sharing defaults", "sharing defaults (revised)")
                # A preview must see the revision without consuming it.
                argv[-1] = "--dry-run"
                preview = io.StringIO()
                with contextlib.redirect_stdout(preview):
                    self.assertEqual(m.main(), 0)
                self.assertIn("【告知更新】【要判断】", preview.getvalue())
                self.assertIn("May 17", preview.getvalue())
                argv[-1] = "--post"
                self.assertEqual(m.main(), 0)
                self.assertEqual(m.main(), 0)
                self.assertEqual(len(sent), 4)
                self.assertNotIn("May 10", sent[-1])
                self.assertIn("May 17", sent[-1])
                self.assertIn("June 1", sent[-1])
                change = responses["assessment"]["changes"][0]
                removed = change["rollout"]["cutoff"]
                change["rollout"].update(choice=change["rollout"]["steps"], cutoff="")
                responses["html"] = responses["html"].replace("<p>" + removed + "</p>", "")
                change["evidence"] = change["evidence"].replace(removed + "\n", "")
                responses["discovery"]["entries"][0]["evidence_rows"] = [1,2,3,4]
                self.assertEqual(m.main(), 0)
                self.assertEqual(m.main(), 0)
                self.assertEqual(len(sent), 6)
                self.assertIn("【告知更新】【要判断】", sent[-1])
                self.assertIn("辞退期限（原文）　明示なし・要確認", sent[-1])
                self.assertNotIn("May 17", sent[-1])

    def test_japanese_atom_missing_cutoff_then_revision_replaces_undelivered_decision(self):
        cfg = m.config_from(m.ROOT/"services.json")
        cfg["services"] = [cfg["services"][-1]]
        service = cfg["services"][0]
        service["plan"] = "架空 Business"
        scope = "Business 契約の組織"
        consequence = "管理者から連絡がなければ共有範囲を全社に変更します。"
        steps = "現在の設定を維持するには管理者窓口へ連絡してください。"
        effective = "2031年6月1日から適用します。"
        change = copy.deepcopy(self.change)
        terms = change["rollout"]
        terms.update(audience=scope, consequence=consequence, choice=steps, steps=steps, cutoff="", effective=effective)
        sibling = dict(change, rollout=None, evidence="一覧の表示を改善しました。", summary="一覧表示を改善。")
        link = "https://github.com/cli/cli/releases/tag/fictional-test"
        def loader(service, etag, modified):
            change["evidence"] = " ".join(x for x in (scope, consequence, steps, terms["cutoff"], effective) if x)
            atom = (f'<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>架空例</title><link href="{link}"/>'
                    f'<content>{change["evidence"]} {sibling["evidence"]}</content></entry></feed>')
            return m.parse_feed(service, atom.encode()), None, None
        def analyze(service, item):
            return {"changes":[change, sibling]}
        with m.database(None, False) as db:
            failed = []
            def offline(body):
                failed.append(body)
                raise m.Problem("mock delivery unavailable")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertFalse(m.run(db, cfg, loader, analyze, offline))
            self.assertEqual(len(failed), 1)
            self.assertIn("辞退期限（原文）　明示なし・要確認", failed[0])
            self.assertIn("展開・発効（原文）　" + effective, failed[0])
            terms["cutoff"] = "旧設定を希望する場合は5月10日までに申請してください。"
            sent = []
            self.assertTrue(m.run(db, cfg, loader, analyze, sent.append))
            self.assertTrue(m.run(db, cfg, loader, analyze, sent.append))
            self.assertEqual(len(sent), 3)  # pending unrelated item, revised digest, revised notice
            self.assertEqual(sum(sibling["summary"] in body for body in sent), 1)
            self.assertIn("【告知更新】【要判断】", sent[-1])
            self.assertIn("辞退期限（原文）　" + terms["cutoff"], sent[-1])
            self.assertTrue(all("明示なし・要確認" not in body for body in sent))

    def test_opt_in_mandatory_and_ambiguous_dates(self):
        for kind, quote, expected in [
            ("opt_in","管理者が申請した場合のみ利用できます。","申込制"),
            ("mandatory","全組織に適用します。延期はできません。","必須変更"),
        ]:
            change = copy.deepcopy(self.change)
            change["evidence"] = "全組織。 " + quote
            change["rollout"].update(kind=kind,audience="全組織",consequence=quote,choice="",steps="",cutoff="",effective="")
            result = m.assessment({"changes":[change]}, {"notes":change["evidence"]})[0]
            self.assertIn(expected, m.rollout.headline(result["rollout"]))
            self.assertNotIn("辞退期限", m.rollout.details(result["rollout"]))
            self.assertEqual(result["action"], "")
        terms = self.change["rollout"].copy()
        terms["cutoff"] = terms["effective"]
        evidence = self.change["evidence"]
        self.assertEqual(m.rollout.validate(terms, evidence, evidence)["cutoff"], "")
        terms["cutoff"] = "May 10, 2031 00:00 JST"
        with self.assertRaises(m.Problem):
            m.rollout.validate(terms, evidence, evidence)
        terms["cutoff"] = "Submit your selection within 30 days of this notice."
        combined = evidence + " " + terms["cutoff"]
        self.assertEqual(m.rollout.validate(terms, combined, combined)["cutoff"], terms["cutoff"])

    def test_legacy_state_refresh_avoids_resending_history(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state"
            with contextlib.closing(sqlite3.connect(state)) as old:
                old.executescript(m.SCHEMA + "ALTER TABLE feeds ADD COLUMN fingerprint TEXT;")
                old.execute("INSERT INTO feeds VALUES(?,?,?,?)", (self.service["url"], "old", "date", "oldhash"))
                old.execute("INSERT INTO releases VALUES(?,?,NULL)", ("old-item", self.service["url"]))
                old.commit()
            item = dict(id="old-item", link=self.service["url"], notes="Original.", title="Original")
            def loader(service, etag, modified):
                self.assertIsNone(etag)
                return [item], None, None
            with m.database(state, True) as db:
                m.ingest(db, self.service, 1, loader)
                self.assertIsNone(db.execute("SELECT pending FROM releases").fetchone()[0])
                item["notes"] = "Revised."
                m.ingest(db, self.service, 1, loader)
                self.assertIn("Revised.", db.execute("SELECT pending FROM releases").fetchone()[0])
