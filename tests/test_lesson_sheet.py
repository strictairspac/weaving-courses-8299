"""验课单（开班派工）业务规则、幂等签发、补签回执与并发性能测试。

对应任务叙述中的硬要求：
- 剑杆 10 分钟短练 / 喷气 15 分钟基础练；100 次验课逐条留痕，空记录照实；
- 单头按两种机型写清“过了几种”，同机型全部符合预期才算过；
- 99 次同项重复不得报成 100 项过 99；
- 师傅派往喷气机组，并写明派错耽误的事项与剑杆考评取舍；
- 1500 门已停课练习连同验；8 班组并发查单 p95 <= 200ms；
- 签发重试幂等：不重复派工，读回原单；喷气机旁补签后再查可见卡已送达，
  且补签不改已签发派工。
"""

import http.client
import json
import os
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Thread

from app import lesson_sheet as ls
from app.access import Actor
from app.errors import Conflict
from app.http_api import create_server
from tests.support import CatalogCase

PUBLISHER = Actor("test-jiaowu", "publisher")
VIEWER = Actor("test-viewer", "viewer")
EDITOR = Actor("test-editor", "editor")

VIEW_TOKEN = "fixture-viewer-verification-0001"
PUBLISH_TOKEN = "fixture-publisher-verification-0003"


class LessonSheetDomainTests(unittest.TestCase):
    def setUp(self):
        self.sheet = ls.build_sheet(ls.canonical_spec())
        self.summary = self.sheet["summary"]

    def test_canonical_composition_is_99_rapier_repeats_and_one_airjet(self):
        checks = self.sheet["checks"]
        self.assertEqual(len(checks), 100)
        rapier = [c for c in checks if c["machine"] == ls.MACHINE_RAPIER]
        airjet = [c for c in checks if c["machine"] == ls.MACHINE_AIRJET]
        self.assertEqual(len(rapier), 99)
        self.assertEqual(len(airjet), 1)
        self.assertEqual([c["seq"] for c in rapier], list(range(1, 100)))
        self.assertEqual(airjet[0]["seq"], 100)
        self.assertEqual(airjet[0]["check_id"], "CHK-0100")
        self.assertTrue(all(c["expected_minutes"] == 10 for c in rapier))
        self.assertEqual(airjet[0]["expected_minutes"], 15)
        self.assertEqual(airjet[0]["drill"], ls.DRILL_BASIC)
        self.assertEqual(rapier[0]["drill"], ls.DRILL_SHORT)

    def test_per_machine_header_reports_kinds_passed_not_record_counts(self):
        rapier = self.summary["machines"][ls.MACHINE_RAPIER]
        airjet = self.summary["machines"][ls.MACHINE_AIRJET]
        self.assertEqual((rapier["checked_kinds"], rapier["passed_kinds"]), (1, 1))
        self.assertTrue(rapier["machine_passed"])
        self.assertEqual((airjet["checked_kinds"], airjet["passed_kinds"]), (1, 0))
        self.assertFalse(airjet["machine_passed"])
        self.assertEqual(self.summary["checked_kinds_total"], 2)
        self.assertEqual(self.summary["passed_kinds_total"], 1)
        header = self.summary["header"]["machines"]
        self.assertEqual(header["rapier"]["passed_kinds"], 1)
        self.assertEqual(header["airjet"]["passed_kinds"], 0)
        self.assertIn("剑杆机验1种", self.summary["header"]["headline"])
        self.assertIn("喷气机验1种", self.summary["header"]["headline"])
        self.assertIn("过0种", self.summary["header"]["headline"])

    def test_legacy_wrong_header_is_preserved_and_corrected(self):
        self.assertEqual(self.sheet["legacy_header"]["claim"], "100项过了99项")
        # 正确单头不再把 99 次重复报成 99 个通过项
        self.assertEqual(self.summary["total_checks"], 100)
        self.assertEqual(self.summary["matched_checks"], 99)
        self.assertNotEqual(self.summary["passed_kinds_total"], 99)
        self.assertEqual(self.summary["passed_kinds_total"], 1)

    def test_each_of_100_checks_keeps_resolved_course_and_empty_one_is_truthful(self):
        for check in self.sheet["checks"]:
            self.assertIn("resolved_course_id", check)
            self.assertIn("resolution", check)
        rapier_ids = {c["resolved_course_id"] for c in
                      self.sheet["checks"] if c["machine"] == ls.MACHINE_RAPIER}
        self.assertEqual(rapier_ids, {"LS-RAPIER-SHORT-10"})
        empty = [c for c in self.sheet["checks"] if c["resolved_course_id"] is None]
        self.assertEqual(len(empty), 1)
        self.assertEqual(empty[0]["check_id"], "CHK-0100")
        self.assertFalse(empty[0]["expectation_met"])
        self.assertEqual(empty[0]["resolution"], "draft_course_not_found")
        self.assertIsNone(empty[0]["resolved_title"])

    def test_1500_suspended_courses_are_indexed_and_lookalike_does_not_match(self):
        corpus = self.sheet["corpus"]
        self.assertEqual(corpus["suspended_courses"], 1500)
        self.assertTrue(corpus["suspended_courses_included"])
        courses = ls.build_courses(1500)
        suspended = [c for c in courses if c["state"] == "suspended"]
        self.assertEqual(len(suspended), 1500)
        index = ls.CourseIndex(courses)
        # 喷气 15 分钟基础练在草案在役表中不存在
        result = index.resolve(ls.MACHINE_AIRJET, 15, ls.DRILL_BASIC)
        self.assertFalse(result["matched"])
        self.assertIn("LS-SUSP-AIRJET-BASIC-15-OLD", result["suspended_lookalikes"])
        # 剑杆 10 分钟短练在役新版优先于停课旧版
        rapier = index.resolve(ls.MACHINE_RAPIER, 10, ls.DRILL_SHORT)
        self.assertTrue(rapier["matched"])
        self.assertEqual(rapier["course"]["id"], "LS-RAPIER-SHORT-10")
        self.assertIn("LS-SUSP-RAPIER-SHORT-10-OLD", rapier["suspended_lookalikes"])

    def test_machine_passes_only_when_every_check_matches(self):
        specs = [
            {"machine": ls.MACHINE_RAPIER, "drill": ls.DRILL_SHORT, "seq": 1,
             "check_id": "X-1"},
            {"machine": ls.MACHINE_RAPIER, "drill": ls.DRILL_SHORT, "seq": 2,
             "check_id": "X-2"},
            {"machine": ls.MACHINE_AIRJET, "drill": ls.DRILL_BASIC, "seq": 3,
             "check_id": "X-3"},
        ]
        sheet = ls.build_sheet({"checks": specs, "suspended_courses": 0})
        rapier = sheet["summary"]["machines"][ls.MACHINE_RAPIER]
        airjet = sheet["summary"]["machines"][ls.MACHINE_AIRJET]
        # 前两条剑杆短练在干净语料（0 停课）里仍能命中在役短练
        self.assertTrue(rapier["machine_passed"], rapier)
        # 喷气基础练仍查不到 -> 机型不过
        self.assertFalse(airjet["machine_passed"])

        # 人为制造同一课种里一次不符合：把喷气检查换成不存在的练型会被
        # 规格校验拒绝；这里直接构造记录验证聚合规则。
        checks = [
            {"seq": 1, "check_id": "A", "machine": ls.MACHINE_RAPIER,
             "drill": ls.DRILL_SHORT, "expectation_met": True},
            {"seq": 2, "check_id": "B", "machine": ls.MACHINE_RAPIER,
             "drill": ls.DRILL_SHORT, "expectation_met": False},
        ]
        agg = ls.aggregate(checks)
        kind = agg["machines"][ls.MACHINE_RAPIER]["kinds"][0]
        self.assertFalse(kind["passed"])
        self.assertFalse(agg["machines"][ls.MACHINE_RAPIER]["machine_passed"])
        self.assertEqual(agg["machines"][ls.MACHINE_RAPIER]["passed_kinds"], 0)

    def test_decision_picks_airjet_and_states_wrong_dispatch_cost(self):
        decision = self.sheet["decision"]
        self.assertEqual(decision["target_machine"], ls.MACHINE_AIRJET)
        self.assertEqual(decision["target_group"], "喷气机组")
        self.assertTrue(decision["lock_after_issue"])
        wrong = decision["misdispatch"]
        self.assertEqual(wrong["wrong_target_machine"], ls.MACHINE_RAPIER)
        self.assertIn("喷气机", wrong["delayed_matter"])
        self.assertIn("15分钟基础练", wrong["detail"])
        self.assertIn("卡仍在送卡人手里", wrong["detail"])
        self.assertIn("剑杆机组本班唯一一次现场考评",
                      decision["accepted_tradeoff"]["matter"])
        self.assertGreaterEqual(len(decision["rationale"]), 3)

    def test_markdown_sheet_records_all_ledger_rows_and_decision(self):
        markdown = ls.render_markdown(self.sheet)
        self.assertIn("派往：喷气机组", markdown)
        self.assertIn("YS-20261210-AM-01", markdown)
        self.assertEqual(markdown.count("| `CHK-"), 100)
        self.assertIn("CHK-0100", markdown)
        self.assertIn("（空：草案查不到，照实记）", markdown)
        self.assertIn("送卡人进了车间，签收栏还空着", markdown)

    def test_latency_percentiles(self):
        stats = ls.latency_stats([1.0] * 95 + [10.0] * 5)
        self.assertEqual(stats["samples"], 100)
        self.assertLessEqual(stats["p95_ms"], 10.0)
        self.assertTrue(stats["p95_within_limit"])


class LessonSheetServiceTests(CatalogCase):
    def issue(self, key="issue-key-1", actor=PUBLISHER, spec=None):
        return self.catalog.issue_lesson_sheet(
            actor, spec if spec is not None else ls.canonical_spec(), key)

    def test_issue_persists_sheet_100_checks_and_one_dispatch(self):
        issued = self.issue()
        self.assertEqual(issued["sheet_id"], ls.CANONICAL_SHEET_ID)
        self.assertEqual(issued["dispatch"]["dispatch_id"], ls.CANONICAL_DISPATCH_ID)
        self.assertEqual(issued["dispatch"]["target_machine"], "airjet")
        self.assertEqual(issued["ledger"],
                         {"records": 100, "resolved": 99, "empty_records": 1})
        self.assertEqual(issued["card"]["receipt_status"], "unsigned")
        with self.catalog.store.transaction() as db:
            self.assertEqual(ls.dispatch_counts(db, ls.CANONICAL_SHEET_ID)["dispatch_rows"], 1)
            rows = db.execute(
                "SELECT resolved_course_id, COUNT(*) n FROM lesson_sheet_checks "
                "WHERE sheet_id=? GROUP BY resolved_course_id",
                (ls.CANONICAL_SHEET_ID,)).fetchall()
            groups = {r["resolved_course_id"] or "<NULL>": r["n"] for r in rows}
        self.assertEqual(groups, {"LS-RAPIER-SHORT-10": 99, "<NULL>": 1})

    def test_retry_same_key_returns_identical_original_sheet_without_duplicate_dispatch(self):
        first = self.issue("shared-key")
        second = self.issue("shared-key")
        self.assertEqual(second, first)
        self.assertEqual(second["dispatch"]["dispatch_id"], first["dispatch"]["dispatch_id"])
        with self.catalog.store.transaction() as db:
            counts = ls.dispatch_counts(db, ls.CANONICAL_SHEET_ID)
        self.assertEqual(counts["sheet_rows"], 1)
        self.assertEqual(counts["dispatch_rows"], 1)
        self.assertEqual(counts["check_rows"], 100)
        self.assertEqual(counts["audit_events"], 1)

    def test_same_key_with_different_content_is_conflict(self):
        self.issue("reuse-key")
        different = ls.canonical_spec()
        different["shift_label"] = "被篡改的班次"
        with self.assertRaises(Conflict):
            self.issue("reuse-key", spec=different)

    def test_same_sheet_under_different_key_is_conflict(self):
        self.issue("key-a")
        with self.assertRaises(Conflict):
            self.issue("key-b")

    def test_concurrent_identical_issue_has_one_dispatch_and_one_audit(self):
        workers = 4
        gate = Barrier(workers)
        spec = ls.canonical_spec()

        def issue_one(_):
            gate.wait(timeout=5)
            return self.catalog.issue_lesson_sheet(PUBLISHER, spec, "concurrent-key")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(issue_one, range(workers)))
        self.assertEqual(results, [results[0]] * workers)
        with self.catalog.store.transaction() as db:
            counts = ls.dispatch_counts(db, ls.CANONICAL_SHEET_ID)
        self.assertEqual(counts["dispatch_rows"], 1)
        self.assertEqual(counts["audit_events"], 1)

    def test_late_airjet_signature_then_query_shows_delivered_and_keeps_dispatch(self):
        issued = self.issue("life-key")
        self.assertEqual(issued["card"]["delivery_label"], "签收栏空·卡送达待证实")
        result = self.catalog.sign_lesson_card(PUBLISHER, {
            "sheet_id": ls.CANONICAL_SHEET_ID,
            "event_id": ls.CANONICAL_CARD_EVENT_ID,
            "signer": "喷气机机旁收卡人",
            "location": "喷气机旁",
            "kind": "late_supplement",
            "note": "其间喷气机旁补了签收",
        })
        self.assertTrue(result["recorded"])
        self.assertEqual(result["card"]["delivery_label"], "卡已送达")
        self.assertTrue(result["card"]["signed"])
        # 同一补签事件重复提交不重复记账
        again = self.catalog.sign_lesson_card(PUBLISHER, {
            "sheet_id": ls.CANONICAL_SHEET_ID,
            "event_id": ls.CANONICAL_CARD_EVENT_ID,
            "signer": "喷气机机旁收卡人",
            "location": "喷气机旁",
        })
        self.assertFalse(again["recorded"])
        self.assertTrue(again["duplicate"])
        self.assertEqual(len(again["card"]["events"]), 2)  # 进车间 + 补签
        # 教务再查签收结果
        viewed = self.catalog.get_lesson_sheet(PUBLISHER, ls.CANONICAL_SHEET_ID)
        self.assertEqual(viewed["card"]["delivery_label"], "卡已送达")
        self.assertEqual(viewed["card"]["location"], "喷气机旁")
        # 派工不因补签改变；重试仍读回签发原单
        retry = self.issue("life-key")
        self.assertEqual(retry["dispatch"], issued["dispatch"])
        self.assertEqual(retry["decision"]["target_machine"], "airjet")
        self.assertEqual(viewed["dispatch"]["dispatch_id"], issued["dispatch"]["dispatch_id"])

    def test_eight_groups_concurrent_queries_p95_under_200ms(self):
        self.issue("perf-key")
        stats = ls.concurrent_read_probe(
            lambda: self.catalog.get_lesson_sheet(PUBLISHER, ls.CANONICAL_SHEET_ID),
            workers=ls.CONCURRENT_GROUPS, per_worker=25)
        self.assertEqual(stats["workers"], 8)
        self.assertEqual(stats["total_requests"], 200)
        self.assertLessEqual(stats["p95_ms"], ls.SLA_P95_MS, stats)
        self.assertTrue(stats["p95_within_limit"])
        # 连同 1500 门已停课练习一起验的纯计算路径，8 并发同样满足 SLA
        verify_stats = ls.concurrent_read_probe(
            lambda: self.catalog.verify_lesson_sheet(PUBLISHER, ls.canonical_spec()),
            workers=ls.CONCURRENT_GROUPS, per_worker=25)
        self.assertEqual(verify_stats["total_requests"], 200)
        self.assertLessEqual(verify_stats["p95_ms"], ls.SLA_P95_MS, verify_stats)
        self.assertTrue(verify_stats["p95_within_limit"])

    def test_viewer_can_verify_and_query(self):
        sheet = self.catalog.verify_lesson_sheet(VIEWER, {})
        self.assertEqual(sheet["decision"]["target_machine"], "airjet")
        self.issue("viewer-key", actor=VIEWER)
        viewed = self.catalog.get_lesson_sheet(VIEWER, ls.CANONICAL_SHEET_ID)
        self.assertEqual(viewed["ledger"]["records"], 100)

    def test_sheet_demo_orchestrates_full_shift_scenario(self):
        report = self.catalog.sheet_demo(PUBLISHER)
        life = report["lifecycle"]
        self.assertTrue(life["retry_response_identical"])
        self.assertTrue(life["retry_returned_same_sheet"])
        self.assertEqual(life["storage_counts"]["dispatch_rows"], 1)
        self.assertEqual(life["storage_counts"]["check_rows"], 100)
        self.assertEqual(life["final_card_label"], "卡已送达")
        self.assertTrue(life["dispatch_unchanged_after_sign"])
        self.assertTrue(report["performance"]["p95_within_limit"])
        self.assertLessEqual(report["performance"]["p95_ms"], 200)
        self.assertTrue(report["performance_verify_alongside_1500_suspended"]["p95_within_limit"])
        self.assertIn("派往：喷气机组", report["markdown"])
        self.assertEqual(report["built_summary"]["passed_kinds_total"], 1)


class LessonSheetHttpTests(CatalogCase):
    def setUp(self):
        super().setUp()
        tokens = {VIEW_TOKEN: VIEWER, PUBLISH_TOKEN: PUBLISHER}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = Thread(target=self.server.serve_forever,
                             kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, verb, path, token=None, body=None, key=None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        if key is not None:
            headers["Idempotency-Key"] = key
        client = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            client.request(verb, path, json.dumps(body) if body is not None else None, headers)
            response = client.getresponse()
            return response.status, json.loads(response.read())
        finally:
            client.close()

    def test_verify_route_returns_correct_sheet(self):
        status, body = self.request("POST", "/v1/verification", VIEW_TOKEN, {})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["summary"]["header"]["machines"]["airjet"]["passed_kinds"], 0)
        self.assertEqual(body["decision"]["target_machine"], "airjet")
        self.assertEqual(len(body["checks"]), 100)

    def test_issue_retry_get_and_late_sign_over_http(self):
        spec = ls.canonical_spec()
        status, issued = self.request("POST", "/v1/verification/issue",
                                      PUBLISH_TOKEN, spec, key="http-issue-key")
        self.assertEqual(status, 200, issued)
        self.assertEqual(issued["dispatch"]["target_machine"], "airjet")
        status, retry = self.request("POST", "/v1/verification/issue",
                                     PUBLISH_TOKEN, spec, key="http-issue-key")
        self.assertEqual(status, 200)
        self.assertEqual(retry["sheet_id"], issued["sheet_id"])
        self.assertEqual(retry["dispatch"]["dispatch_id"], issued["dispatch"]["dispatch_id"])

        status, viewed = self.request(
            "GET", f"/v1/verification/sheets/{ls.CANONICAL_SHEET_ID}", VIEW_TOKEN)
        self.assertEqual(status, 200, viewed)
        self.assertEqual(viewed["card"]["receipt_status"], "unsigned")

        status, signed = self.request("POST", "/v1/verification/card-sign",
                                       PUBLISH_TOKEN, {
                                           "sheet_id": ls.CANONICAL_SHEET_ID,
                                           "event_id": ls.CANONICAL_CARD_EVENT_ID})
        self.assertEqual(status, 200, signed)
        self.assertEqual(signed["card"]["delivery_label"], "卡已送达")
        status, viewed = self.request(
            "GET", f"/v1/verification/sheets/{ls.CANONICAL_SHEET_ID}", VIEW_TOKEN)
        self.assertEqual(status, 200)
        self.assertEqual(viewed["card"]["delivery_label"], "卡已送达")
        self.assertEqual(viewed["dispatch"]["target_machine"], "airjet")

    def test_issue_requires_idempotency_key_and_auth(self):
        status, body = self.request("POST", "/v1/verification/issue",
                                    PUBLISH_TOKEN, ls.canonical_spec())
        self.assertEqual(status, 400, body)
        status, _ = self.request(
            "GET", f"/v1/verification/sheets/{ls.CANONICAL_SHEET_ID}")
        self.assertEqual(status, 401)
        status, _ = self.request("POST", "/v1/verification", None, {})
        self.assertEqual(status, 401)

    def test_unknown_sheet_is_404(self):
        status, body = self.request("GET", "/v1/verification/sheets/NOPE", PUBLISH_TOKEN)
        self.assertEqual(status, 404, body)


class LessonSheetCliTests(CatalogCase):
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def run_cli(self, *args, actor="cli-jiaowu", role="publisher", input_json=None):
        env = dict(os.environ, PYTHONPATH=self.ROOT)
        command = [sys.executable, "-m", "app", "--db", str(self.database),
                   "--actor", actor, "--role", role, *args]
        return subprocess.run(command,
                             input=json.dumps(input_json) if input_json is not None else None,
                             capture_output=True, text=True, timeout=30, env=env)

    def test_cli_sheet_demo_prints_full_report(self):
        result = self.run_cli("sheet-demo")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report["lifecycle"]["retry_response_identical"])
        self.assertEqual(report["lifecycle"]["final_card_label"], "卡已送达")
        self.assertLessEqual(report["performance"]["p95_ms"], 200)
        self.assertIn("派往：喷气机组", report["markdown"])

    def test_cli_verify_and_get_sheet(self):
        result = self.run_cli("verify-sheet", actor="cli-viewer", role="viewer")
        self.assertEqual(result.returncode, 0, result.stderr)
        sheet = json.loads(result.stdout)
        self.assertEqual(sheet["summary"]["passed_kinds_total"], 1)
        # 先签发
        spec_path = self.database.parent / "spec.json"
        spec_path.write_text(json.dumps(ls.canonical_spec(), ensure_ascii=False), encoding="utf-8")
        issue = self.run_cli("issue-sheet", str(spec_path), "--key", "cli-key")
        self.assertEqual(issue.returncode, 0, issue.stderr)
        issued = json.loads(issue.stdout)
        self.assertEqual(issued["dispatch"]["target_group"], "喷气机组")
        got = self.run_cli("get-sheet", ls.CANONICAL_SHEET_ID,
                           actor="cli-viewer", role="viewer")
        self.assertEqual(got.returncode, 0, got.stderr)
        viewed = json.loads(got.stdout)
        self.assertEqual(viewed["ledger"]["records"], 100)
