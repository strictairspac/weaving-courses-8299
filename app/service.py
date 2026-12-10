from app import deltas, feedback, inventory, journal, lesson_sheet, observability, policies, release_checks, releases
from app.access import Actor
from app.db import Store
from app.domain.contracts import COMMANDS, DEMOS, OTHER_POLICY, POLICY, PROFILE, RECORDS
from app.errors import BusinessError
from app.jsoncodec import integer, object_value
import platform
import time
from app.mutations import operate
from app.search import live_search


class CatalogService:
    def __init__(self, database):
        self.store = Store(database)
        self.store.initialize()

    def seed(self):
        with self.store.transaction(write=True) as db:
            current = releases.active(db)
            if current is not None:
                return {"created": False, **current}
            inventory.ingest(db, [{"id": row["id"], "sequence": 1, "record": row} for row in RECORDS])
            revision = policies.stage(db, POLICY, "seed")["revision"]
            alternate = policies.stage(db, OTHER_POLICY, "seed")["revision"]
            release = releases.publish(db, revision, 0, "seed", "seed")
            journal.append(db, "seed", "seed", release["generation"], {"alternate_revision": alternate})
            return {"created": True, **release}

    def profile(self):
        return {**PROFILE, "operations": COMMANDS, "sample_queries": [item[0] for item in DEMOS]}

    def status(self):
        mode = self.store.check()
        with self.store.transaction() as db:
            release = releases.active(db)
        return {"status": "ok", "python": platform.python_version(), "journal_mode": mode, "generation": release["generation"] if release else 0}

    def info(self, actor):
        actor.require("preview")
        with self.store.transaction() as db:
            return {"current": releases.active(db), "policies": policies.inventory(db),
                    "releases": releases.all_releases(db), "input_high_water": inventory.change_number(db)}

    def search(self, actor, query, observe=False):
        actor.require("search")
        if type(observe) is not bool:
            raise BusinessError("observe must be boolean")
        with self.store.transaction(write=observe) as db:
            result = live_search(db, query, actor)
            if observe:
                result["impression_id"] = feedback.expose(db, actor.name, result["generation"], result)
            return result

    def preview(self, actor, payload):
        actor.require("preview")
        with self.store.transaction() as db:
            return release_checks.preview(db, actor, payload)

    def deltas(self, actor, after=0, ceiling=None, limit=25):
        actor.require("preview")
        with self.store.transaction() as db:
            return deltas.changes_page(db, after, ceiling, limit)

    def events(self, actor, after=0):
        actor.require("audit")
        with self.store.transaction() as db:
            return journal.recent(db, after)

    def measurements(self, actor, generation):
        actor.require("audit")
        with self.store.transaction() as db:
            return observability.measurements(db, generation)

    def add_feedback(self, actor, payload):
        actor.require("feedback")
        with self.store.transaction(write=True) as db:
            return feedback.record(db, actor.name, payload)

    def edit(self, actor, action, body, key):
        actor.require("publish" if action in {"publish", "rollback"} else
                      "workflow" if action == "operate" else "edit")
        body = object_value(body)
        with self.store.transaction(write=True) as db:
            def apply():
                if action == "ingest":
                    output = inventory.ingest(db, body.get("events"))
                elif action == "stage":
                    output = policies.stage(db, body.get("policy"), actor.name)
                elif action == "publish":
                    output = release_checks.publish(db, actor, body)
                elif action == "rollback":
                    current = releases.require_generation(db, body.get("expected_generation"))
                    if current is None:
                        raise BusinessError("No publication to roll back")
                    output = releases.publish(db, current["revision"], current["generation"], actor.name,
                                              "rollback", integer(body.get("target_generation"), "target_generation", 1))
                elif action == "operate":
                    output = operate(db, actor, body.get("command"), body.get("payload", {}),
                                     body.get("expected_generation"))
                else:
                    raise BusinessError("Unknown change operation")
                current = releases.active(db)
                journal.append(db, actor.name, action, current["generation"] if current else None,
                               {"result": {name: item for name, item in output.items() if name != "response"}})
                return output
            return journal.once(db, actor.name, key, action, body, apply)

    def demo(self):
        self.seed()
        actor = Actor("demo-viewer", "viewer")
        examples = []
        for query, expected in DEMOS:
            result = self.search(actor, query)
            actual = result["items"][0]["id"] if result["items"] else None
            examples.append({"query": query, "expected": expected, "actual": actual,
                             "pass": actual == expected, "generation": result["generation"]})
        return {"project": PROFILE["title"], "examples": examples,
                "passed": sum(example["pass"] for example in examples)}

    # -- 验课单（开班派工） -------------------------------------------------

    def verify_lesson_sheet(self, actor, payload=None):
        """只跑验课归并与派工决策，不写库；返回完整验课单。"""
        actor.require("search")
        try:
            spec = lesson_sheet.normalize_spec(payload)
            return lesson_sheet.build_sheet(spec)
        except (ValueError, TypeError) as error:
            raise BusinessError(str(error)[:300]) from error

    def issue_lesson_sheet(self, actor, payload, key):
        """签发验课单并落派工。同 actor+key+同内容重试读回原单，不重复派工。"""
        actor.require("workflow")
        body = object_value(payload if payload is not None else {}, "sheet spec")
        try:
            spec = lesson_sheet.normalize_spec(body)
        except (ValueError, TypeError) as error:
            raise BusinessError(str(error)[:300]) from error
        with self.store.transaction(write=True) as db:
            def apply():
                sheet = lesson_sheet.build_sheet(spec)
                lesson_sheet.persist_issued(db, sheet, actor.name, key)
                journal.append(db, actor.name, "issue_lesson_sheet", None,
                               {"sheet_id": sheet["sheet_id"],
                                "dispatch_id": sheet["decision"]["dispatch_id"],
                                "target": sheet["decision"]["target_machine"],
                                "passed_kinds": sheet["summary"]["passed_kinds_total"]})
                return lesson_sheet.load_stored(db, sheet["sheet_id"])
            return journal.once(db, actor.name, key, "issue_lesson_sheet", spec, apply)

    def get_lesson_sheet(self, actor, sheet_id):
        actor.require("search")
        from app.jsoncodec import text
        sheet_id = text(sheet_id, "sheet_id", 96)
        with self.store.transaction() as db:
            return lesson_sheet.load_stored(db, sheet_id)

    def sign_lesson_card(self, actor, payload):
        """登记纸课卡签收/补签；返回最新卡签收结果（可见“卡已送达”）。"""
        actor.require("workflow")
        body = object_value(payload, "card signature")
        try:
            with self.store.transaction(write=True) as db:
                return lesson_sheet.record_card_signature(db, body)
        except (ValueError, TypeError) as error:
            raise BusinessError(str(error)[:300]) from error

    def sheet_demo(self, actor):
        """跑通叙述中的完整一班：验课→签发→无回执重试→喷气机旁补签→
        再查签收→8 班组并发查单性能测量。"""
        actor.require("workflow")
        spec = lesson_sheet.canonical_spec()
        key = "sheet-demo-issue-key-20261210"
        built = lesson_sheet.build_sheet(spec)
        build_started = time.perf_counter()
        lesson_sheet.build_sheet(spec)
        build_ms = round((time.perf_counter() - build_started) * 1000, 3)

        issued = self.issue_lesson_sheet(actor, spec, key)
        retried = self.issue_lesson_sheet(actor, spec, key)
        same_sheet = retried["sheet_id"] == issued["sheet_id"]
        same_dispatch = retried["dispatch"] == issued["dispatch"]
        sign_result = self.sign_lesson_card(actor, {
            "sheet_id": spec["sheet_id"],
            "event_id": lesson_sheet.CANONICAL_CARD_EVENT_ID,
            "signer": "喷气机机旁收卡人",
            "location": "喷气机旁",
            "kind": "late_supplement",
            "note": "教务签发后未收到回执期间，卡已到喷气机旁，收卡人补签",
        })
        final_sheet = self.get_lesson_sheet(actor, spec["sheet_id"])
        with self.store.transaction() as db:
            counts = lesson_sheet.dispatch_counts(db, spec["sheet_id"])

        perf = lesson_sheet.concurrent_read_probe(
            lambda: self.get_lesson_sheet(actor, spec["sheet_id"]),
            workers=lesson_sheet.CONCURRENT_GROUPS, per_worker=25)
        verify_perf = lesson_sheet.concurrent_read_probe(
            lambda: self.verify_lesson_sheet(actor, spec),
            workers=lesson_sheet.CONCURRENT_GROUPS, per_worker=25)

        return {
            "scenario": "开班验课单：剑杆10分钟短练99次同项 + 喷气15分钟基础练1次；"
                        "1500门停课练习连同验；师傅派往喷气机。",
            "sheet": final_sheet,
            "markdown": lesson_sheet.render_markdown(final_sheet, perf),
            "lifecycle": {
                "issued_sheet_id": issued["sheet_id"],
                "issued_dispatch_id": issued["dispatch"]["dispatch_id"],
                "decision_target": issued["decision"]["target_machine"],
                "retry_returned_same_sheet": same_sheet,
                "retry_returned_same_dispatch": same_dispatch,
                "retry_response_identical": retried == issued,
                "storage_counts": counts,
                "late_signature": sign_result,
                "final_card_label": final_sheet["card"]["delivery_label"],
                "dispatch_unchanged_after_sign":
                    final_sheet["dispatch"]["target_machine"] == "airjet"
                    and final_sheet["dispatch"]["dispatch_id"] == issued["dispatch"]["dispatch_id"],
            },
            "verification_build_ms": build_ms,
            "performance": perf,
            "performance_verify_alongside_1500_suspended": verify_perf,
            "built_summary": built["summary"]["header"],
        }
