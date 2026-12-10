from unittest import TestCase

from app.domain.contracts import DEMOS,POLICY,Q,RECORDS
from app.domain.engine import evaluate
from app.domain.snapshot import Skills
from app.domain.workflow import apply


CTX={"actor":"demo-viewer","generation":1}
V2={"actor":"demo-viewer","version":2,"serial":5,"observed":105,"practice_seconds":[{"id":"drill","seconds":2149}],
    "permissions":{"rapier":2},"practice_needs":{"thread":9}}


class WeaveTrainingTests(TestCase):
    def test_examples_and_expiry(self):
        for q,key in DEMOS:
            self.assertEqual(next(iter(evaluate(q,RECORDS,POLICY,CTX)["items"]),{}).get("id"),key)
        self.assertEqual(evaluate({**Q,"day":121},RECORDS,POLICY,CTX)["feature_state"],"verified")

    def test_version2_deduplicates_training_before_conversion(self):
        segments=V2["practice_seconds"]*2
        self.assertEqual(Skills.parse({**V2,"practice_seconds":segments},POLICY).minutes,35)
        with self.assertRaisesRegex(ValueError,"duplicate"):
            Skills.parse({**V2,"practice_seconds":[*segments,{"id":"drill","seconds":60}]},POLICY)

    def test_missing_evidence_does_not_inherit_other_actor(self):
        result=evaluate(Q,RECORDS,POLICY,{**CTX,"actor":"unknown"})
        self.assertEqual((result["feature_state"],result["items"][0]["id"]),("missing","W-INTRO"))

    def test_dirty_latest_feature_falls_back_without_using_older_permissions(self):
        row=apply("ingest_skill_features",{**V2,"version":99},RECORDS,POLICY,CTX)["changes"][0]
        result=evaluate(Q,[*RECORDS,row],POLICY,CTX)
        self.assertEqual((result["feature_state"],result["items"][0]["id"]),("schema_unreadable","W-INTRO"))

    def test_staff_snapshot_updates_feature_version_and_practice_threshold(self):
        row=apply("ingest_skill_features",V2,RECORDS,POLICY,CTX)["changes"][0]
        result=evaluate(Q,[*RECORDS,row],POLICY,CTX)
        self.assertEqual((result["feature_format"],result["items"][0]["verified_minutes"]),(2,35))

    def test_late_feeds_cannot_restore_old_qualification(self):
        with self.assertRaisesRegex(ValueError,"old feature"):
            apply("ingest_skill_features",{**V2,"serial":4},RECORDS,POLICY,CTX)

    def test_registration_rechecks_seats_and_records_once(self):
        request={"ref":"shift-9","query":Q,"course":"W-EYE"}
        course,receipt=apply("enroll_practice",request,RECORDS,POLICY,CTX)["changes"]
        self.assertEqual(course["seats"],1)
        self.assertTrue(apply("enroll_practice",request,[*RECORDS,receipt],POLICY,CTX)["response"]["replay"])
        without=[{**course,"seats":0},*RECORDS[1:]]
        with self.assertRaisesRegex(ValueError,"no longer"):
            apply("enroll_practice",request,without,POLICY,CTX)
