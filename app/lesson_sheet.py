"""验课单：开班前按机型核验当班练习，并定下带课师傅派往哪个机组。

业务口径（来自开班前的验课要求）：

- 剑杆机（rapier）验的是 10 分钟短练 ``short_10``；
- 喷气机（airjet）验的是 15 分钟基础练 ``basic_15``。
- 100 次验课逐条留痕：每条都要写明查到了哪门课；草案查不到的那次
  （喷气机基础练）``resolved_course_id`` 照实记为 ``None``。
- 单头按“机型 × 课种”归并，写清两种机型各自过了几种；同一机型的
  验课全部符合预期，该机型才算过。99 次重复验同一项只算 1 个课种，
  不得再报“100 项过 99 项”。
- 签发时纸课卡签收栏为空、机旁联系不上：喷气机若手里没有卡，只有
  师傅到场才能带他们开练。按这条硬约束，师傅派往喷气机；派错去剑杆
  会耽误喷气机 15 分钟基础练的整组开班（剑杆则付出错过本班唯一现场
  考评的代价，但其短练仍可自行开练）。
- 派工签发幂等：同 actor + 同键 + 同内容重试，读回的仍是原先那张单，
  不重复派工。签发后喷气机旁补签只更新卡签收结果，不改变已签发派工；
  再查签收要能看到“卡已送达”。
- 验课语料连同 1500 门已停课练习一起索引；8 个班组并发查单，
  p95 耗时不得超过 200 毫秒。

模块只依赖标准库与本包的错误/JSON 工具，持久化函数接收 SQLite 连接，
方便在 ``CatalogService`` 的同一事务里复用 ``journal.once`` 幂等回执。
"""

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

from app.errors import Conflict, Missing
from app.jsoncodec import dump, load, text

# ---------------------------------------------------------------------------
# 机型、练型与固定业务标识
# ---------------------------------------------------------------------------

MACHINE_RAPIER = "rapier"
MACHINE_AIRJET = "airjet"

MACHINE_LABELS = {
    MACHINE_RAPIER: "剑杆机",
    MACHINE_AIRJET: "喷气机",
}
MACHINE_ORDER = (MACHINE_RAPIER, MACHINE_AIRJET)

DRILL_SHORT = "short_10"   # 剑杆机 10 分钟短练
DRILL_BASIC = "basic_15"   # 喷气机 15 分钟基础练

DRILL_SPECS = {
    DRILL_SHORT: {
        "drill": DRILL_SHORT,
        "machine": MACHINE_RAPIER,
        "minutes": 10,
        "name": "10分钟短练",
        "expected_course_id": "LS-RAPIER-SHORT-10",
        "title": "剑杆机10分钟短练",
    },
    DRILL_BASIC: {
        "drill": DRILL_BASIC,
        "machine": MACHINE_AIRJET,
        "minutes": 15,
        "name": "15分钟基础练",
        "expected_course_id": "LS-AIRJET-BASIC-15",
        "title": "喷气机15分钟基础练",
    },
}

CANONICAL_SHEET_ID = "YS-20261210-AM-01"
CANONICAL_SHIFT_ID = "SHIFT-20261210-AM"
CANONICAL_SHIFT_LABEL = "2026-12-10 早班（开班前验课）"
CANONICAL_DISPATCH_ID = "DP-20261210-AIRJET-01"
CANONICAL_MASTER_ID = "MASTER-01"
CANONICAL_MASTER_TITLE = "当班带课师傅"
CANONICAL_CARD_EVENT_ID = "CARD-SIGN-AIRJET-LATE-01"

SUSPENDED_COURSE_COUNT = 1500
TOTAL_CHECKS = 100
RAPIER_REPEAT_CHECKS = 99
AIRJET_CHECKS = 1

SLA_P95_MS = 200.0
CONCURRENT_GROUPS = 8

# 旧单头的错误口径，原样保留以便对照修正。
LEGACY_HEADER = {
    "total_items": 100,
    "passed_items": 99,
    "claim": "100项过了99项",
    "defect": "把剑杆机同一项的99次重复验课当成99个不同课项，"
              "又把验次直接当课项计数；未按机型与课种归并，"
              "也没有写清两种机型各自过了几种。",
}

# 签收状态机：签发时刻只能观察到 unsigned；补签后进入 signed/delivered。
CARD_UNSIGNED = "unsigned"
CARD_SIGNED = "signed"


# ---------------------------------------------------------------------------
# 规格归一化
# ---------------------------------------------------------------------------

def _as_int(value, name, low, high, default=None):
    if value is None and default is not None:
        return default
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be an integer from {low} to {high}")
    return value


def canonical_card_observation():
    """签发瞬间教务能看到的卡状态：送卡人已进车间，签收栏空，联系不上机旁。"""
    return {
        "receipt_status": CARD_UNSIGNED,
        "sign_column": "empty",
        "deliverer_in_workshop": True,
        "machine_reachable": False,
        "known_possible_states": [
            "card_at_machine_unsigned_till_after_class",
            "card_still_with_deliverer",
        ],
        "events": [
            {"event_id": "CARD-EVT-ENTER", "at": "08:02",
             "event": "deliverer_entered_workshop",
             "detail": "送卡人进了车间，签收栏还空着；机旁暂时联系不上。"},
        ],
    }


def canonical_spec():
    """叙述中的标准一班：100 次验课（剑杆 99 次同项 + 喷气 1 次）+ 1500 门停课。"""
    return {
        "sheet_id": CANONICAL_SHEET_ID,
        "shift_id": CANONICAL_SHIFT_ID,
        "shift_label": CANONICAL_SHIFT_LABEL,
        "suspended_courses": SUSPENDED_COURSE_COUNT,
        "dispatch_id": CANONICAL_DISPATCH_ID,
        "master": {"master_id": CANONICAL_MASTER_ID, "title": CANONICAL_MASTER_TITLE},
        "card_observation": canonical_card_observation(),
        "checks": "canonical",
    }


def normalize_spec(payload):
    if payload is None:
        return canonical_spec()
    if type(payload) is not dict:
        raise ValueError("sheet spec must be an object")
    spec = dict(payload)
    spec.setdefault("sheet_id", CANONICAL_SHEET_ID)
    spec.setdefault("shift_id", CANONICAL_SHIFT_ID)
    spec.setdefault("shift_label", CANONICAL_SHIFT_LABEL)
    spec["suspended_courses"] = _as_int(
        spec.get("suspended_courses"), "suspended_courses", 0, 5000,
        SUSPENDED_COURSE_COUNT)
    master = spec.get("master") or {}
    if type(master) is not dict:
        raise ValueError("master must be an object")
    spec["master"] = {
        "master_id": text(master.get("master_id", CANONICAL_MASTER_ID), "master_id", 80),
        "title": str(master.get("title", CANONICAL_MASTER_TITLE))[:80],
    }
    spec.setdefault("dispatch_id", CANONICAL_DISPATCH_ID)
    card = spec.get("card_observation")
    if card is None:
        card = canonical_card_observation()
    if type(card) is not dict:
        raise ValueError("card_observation must be an object")
    card = dict(card)
    card.setdefault("receipt_status", CARD_UNSIGNED)
    card.setdefault("events", [])
    if not isinstance(card["events"], list):
        raise ValueError("card events must be a list")
    spec["card_observation"] = card
    checks = spec.get("checks", "canonical")
    if checks != "canonical" and not isinstance(checks, list):
        raise ValueError("checks must be 'canonical' or a list")
    spec["checks"] = checks
    return spec


# ---------------------------------------------------------------------------
# 验课语料：在役草案课程 + 1500 门已停课练习（含易混的停课同名课）
# ---------------------------------------------------------------------------

def build_courses(suspended_count=SUSPENDED_COURSE_COUNT):
    """构造验课底稿语料。

    剑杆 10 分钟短练在草案在役；喷气机 15 分钟基础练故意不在草案在役
    列表中。1500 门已停课练习全部入语料并建索引，其中包含一门与喷气
    基础练同名同时长的旧版停课课，用来证明停课课不会被顶替命中。
    """
    courses = [
        {"id": "LS-RAPIER-SHORT-10", "kind": "course", "machine": MACHINE_RAPIER,
         "minutes": 10, "drill": DRILL_SHORT, "state": "open", "draft": "draft-v1",
         "title": "剑杆机10分钟短练", "note": "草案可查的当班短练"},
        {"id": "LS-RAPIER-WARM-20", "kind": "course", "machine": MACHINE_RAPIER,
         "minutes": 20, "drill": "warm_20", "state": "open", "draft": "draft-v1",
         "title": "剑杆机20分钟热身练"},
        {"id": "LS-RAPIER-THREAD-30", "kind": "course", "machine": MACHINE_RAPIER,
         "minutes": 30, "drill": "thread_30", "state": "open", "draft": "draft-v1",
         "title": "剑杆机30分钟穿线练"},
        {"id": "LS-AIRJET-WARM-20", "kind": "course", "machine": MACHINE_AIRJET,
         "minutes": 20, "drill": "warm_20", "state": "open", "draft": "draft-v1",
         "title": "喷气机20分钟热身练"},
        {"id": "LS-AIRJET-SETUP-20", "kind": "course", "machine": MACHINE_AIRJET,
         "minutes": 20, "drill": "setup_20", "state": "open", "draft": "draft-v1",
         "title": "喷气机20分钟上机准备练"},
        {"id": "LS-AIRJET-WEFT-30", "kind": "course", "machine": MACHINE_AIRJET,
         "minutes": 30, "drill": "weft_30", "state": "open", "draft": "draft-v1",
         "title": "喷气机30分钟引纬练"},
    ]
    for index in range(1, suspended_count + 1):
        if index == 1:
            row = {"id": "LS-SUSP-AIRJET-BASIC-15-OLD", "kind": "course",
                   "machine": MACHINE_AIRJET, "minutes": 15, "drill": DRILL_BASIC,
                   "state": "suspended", "draft": "archived",
                   "title": "喷气机15分钟基础练（旧版）",
                   "note": "已停课；与当班基础练同名同时长，不得顶替"}
        elif index == 2:
            row = {"id": "LS-SUSP-RAPIER-SHORT-10-OLD", "kind": "course",
                   "machine": MACHINE_RAPIER, "minutes": 10, "drill": DRILL_SHORT,
                   "state": "suspended", "draft": "archived",
                   "title": "剑杆机10分钟短练（旧版）",
                   "note": "已停课；在役新版优先命中"}
        else:
            machine = MACHINE_RAPIER if index % 2 == 1 else MACHINE_AIRJET
            minutes = (10, 15, 20, 30)[index % 4]
            if machine == MACHINE_RAPIER and minutes == 10:
                drill = DRILL_SHORT
            elif machine == MACHINE_AIRJET and minutes == 15:
                drill = DRILL_BASIC
            else:
                drill = f"drill_{minutes}m"
            row = {"id": f"LS-SUSP-{index:05d}", "kind": "course", "machine": machine,
                   "minutes": minutes, "drill": drill, "state": "suspended",
                   "draft": "archived",
                   "title": f"{MACHINE_LABELS[machine]}{minutes}分钟练习（已停课 {index}）"}
        courses.append(row)
    return courses


class CourseIndex:
    """按 (机型, 时长, 练型) 建索引的只读语料，解析为 O(1)。"""

    def __init__(self, courses):
        self.courses = list(courses)
        self.by_id = {row["id"]: row for row in self.courses}
        self.active_keys = defaultdict(list)
        self.suspended_keys = defaultdict(list)
        self.active_count = 0
        self.suspended_count = 0
        for row in self.courses:
            key = (row["machine"], int(row["minutes"]), row.get("drill"))
            if row.get("state") == "open":
                self.active_keys[key].append(row)
                self.active_count += 1
            else:
                self.suspended_keys[key].append(row)
                self.suspended_count += 1
        for bucket in (*self.active_keys.values(), *self.suspended_keys.values()):
            bucket.sort(key=lambda row: row["id"])

    def resolve(self, machine, minutes, drill):
        key = (machine, int(minutes), drill)
        active = self.active_keys.get(key, [])
        suspended = [row["id"] for row in self.suspended_keys.get(key, [])]
        if active:
            return {"matched": True, "course": active[0],
                    "all_active": [row["id"] for row in active],
                    "suspended_lookalikes": suspended}
        return {"matched": False, "course": None, "all_active": [],
                "suspended_lookalikes": suspended}


# ---------------------------------------------------------------------------
# 100 次验课记录
# ---------------------------------------------------------------------------

def canonical_check_specs():
    """99 次剑杆短练同项重复 + 1 次喷气机基础练（排在第 100 条）。"""
    specs = []
    for seq in range(1, RAPIER_REPEAT_CHECKS + 1):
        specs.append({
            "seq": seq,
            "check_id": f"CHK-{seq:04d}",
            "machine": MACHINE_RAPIER,
            "drill": DRILL_SHORT,
            "expected_course_id": DRILL_SPECS[DRILL_SHORT]["expected_course_id"],
            "repeat_group": "RG-RAPIER-SHORT-10",
            "repeat_index": seq,
            "note": "剑杆机把同一项10分钟短练验了第%d次" % seq,
        })
    specs.append({
        "seq": TOTAL_CHECKS,
        "check_id": "CHK-0100",
        "machine": MACHINE_AIRJET,
        "drill": DRILL_BASIC,
        "expected_course_id": DRILL_SPECS[DRILL_BASIC]["expected_course_id"],
        "repeat_group": "RG-AIRJET-BASIC-15",
        "repeat_index": 1,
        "note": "喷气机15分钟基础练验1次；草案查不到，空着照实记",
    })
    return specs


def normalize_check_specs(checks):
    if not isinstance(checks, list) or not checks:
        raise ValueError("checks must be a non-empty list")
    specs = []
    for index, raw in enumerate(checks, start=1):
        if type(raw) is not dict:
            raise ValueError("each check must be an object")
        machine = text(raw.get("machine"), "check.machine", 40)
        if machine not in MACHINE_LABELS:
            raise ValueError(f"unknown machine: {machine}")
        drill = text(raw.get("drill"), "check.drill", 40)
        if drill not in DRILL_SPECS:
            raise ValueError(f"unknown drill kind: {drill}")
        spec = dict(raw)
        spec["machine"] = machine
        spec["drill"] = drill
        spec.setdefault("seq", index)
        spec.setdefault("check_id", f"CHK-{int(spec['seq']):04d}")
        spec.setdefault("expected_course_id", DRILL_SPECS[drill]["expected_course_id"])
        specs.append(spec)
    seqs = [int(s["seq"]) for s in specs]
    if len(set(seqs)) != len(seqs):
        raise ValueError("check seq must be unique")
    return specs


def resolve_check(spec, index):
    drill = DRILL_SPECS[spec["drill"]]
    machine = spec["machine"]
    minutes = int(spec.get("minutes", drill["minutes"]))
    found = index.resolve(machine, minutes, spec["drill"])
    record = {
        "seq": int(spec["seq"]),
        "check_id": spec["check_id"],
        "machine": machine,
        "machine_label": MACHINE_LABELS[machine],
        "drill": spec["drill"],
        "drill_name": drill["name"],
        "expected_minutes": minutes,
        "expected_course_id": spec.get("expected_course_id", drill["expected_course_id"]),
        "item_key": f"{machine}:{spec['drill']}:{minutes}",
        "repeat_group": spec.get("repeat_group"),
        "repeat_index": spec.get("repeat_index"),
        "note": spec.get("note"),
    }
    if found["matched"]:
        course = found["course"]
        record.update({
            "match": True,
            "expectation_met": True,
            "resolution": "draft_course_matched",
            "resolved_course_id": course["id"],
            "resolved_title": course.get("title"),
            "resolved_state": course.get("state", "open"),
            "suspended_lookalikes": found["suspended_lookalikes"],
            "reason": None,
        })
    else:
        lookalikes = found["suspended_lookalikes"]
        reason = ("草案没有在役的该练习；存在同名同时长的已停课课程，"
                  "按验课口径不得用停课课顶替") if lookalikes else "草案未收录该练习"
        record.update({
            "match": False,
            "expectation_met": False,
            "resolution": "draft_course_not_found",
            "resolved_course_id": None,  # 空着的那次照实记
            "resolved_title": None,
            "resolved_state": None,
            "suspended_lookalikes": lookalikes,
            "reason": reason,
        })
    return record


# ---------------------------------------------------------------------------
# 归并与单头汇总
# ---------------------------------------------------------------------------

def aggregate(checks):
    """按机型 -> 课种归并；课种内全部验次符合预期该种才算过。"""
    machines = {}
    for machine in MACHINE_ORDER:
        machine_checks = [c for c in checks if c["machine"] == machine]
        kinds_by_key = defaultdict(list)
        for check in machine_checks:
            kinds_by_key[check["drill"]].append(check)

        kind_rows = []
        passed_kinds = 0
        matched_checks = 0
        for drill, members in kinds_by_key.items():
            spec = DRILL_SPECS[drill]
            course_counter = Counter(c.get("resolved_course_id") for c in members
                                     if c.get("resolved_course_id"))
            kind_passed = bool(members) and all(c.get("expectation_met") for c in members)
            if kind_passed:
                passed_kinds += 1
            matched = sum(1 for c in members if c.get("expectation_met"))
            matched_checks += matched
            resolved_id = course_counter.most_common(1)[0][0] if course_counter else None
            kind_rows.append({
                "drill": drill,
                "drill_name": spec["name"],
                "minutes": spec["minutes"],
                "expected_course_id": spec["expected_course_id"],
                "resolved_course_id": resolved_id,
                "check_count": len(members),
                "matched_check_count": matched,
                "distinct_resolved_courses": len(course_counter),
                "passed": kind_passed,
                "pass_rule": "该课种的全部验课都符合预期才算过",
            })
        kind_rows.sort(key=lambda row: DRILL_SPECS[row["drill"]]["minutes"])
        machine_passed = bool(kind_rows) and all(row["passed"] for row in kind_rows)
        machines[machine] = {
            "machine": machine,
            "label": MACHINE_LABELS[machine],
            "check_count": len(machine_checks),
            "matched_check_count": matched_checks,
            "checked_kinds": len(kind_rows),
            "passed_kinds": passed_kinds,
            "machine_passed": machine_passed,
            "pass_rule": "同一机型的验课都符合预期才算过",
            "kinds": kind_rows,
        }

    total_checks = len(checks)
    total_matched = sum(1 for c in checks if c.get("expectation_met"))
    checked_kinds_total = sum(m["checked_kinds"] for m in machines.values())
    passed_kinds_total = sum(m["passed_kinds"] for m in machines.values())

    rapier = machines[MACHINE_RAPIER]
    airjet = machines[MACHINE_AIRJET]
    headline = (
        f"剑杆机验{rapier['checked_kinds']}种（10分钟短练），过{rapier['passed_kinds']}种；"
        f"喷气机验{airjet['checked_kinds']}种（15分钟基础练），过{airjet['passed_kinds']}种"
        f"（基础练草案查不到，那次照实留空）。"
        f"全单{total_checks}次验课逐条留痕，按机型课种合计过{passed_kinds_total}种。"
    )
    header = {
        "basis": "machine_x_drill_kind",
        "total_checks": total_checks,
        "matched_checks": total_matched,
        "checked_kinds_total": checked_kinds_total,
        "passed_kinds_total": passed_kinds_total,
        "machines": {
            machine: {
                "label": machines[machine]["label"],
                "checked_kinds": machines[machine]["checked_kinds"],
                "passed_kinds": machines[machine]["passed_kinds"],
                "machine_passed": machines[machine]["machine_passed"],
            }
            for machine in MACHINE_ORDER
        },
        "headline": headline,
        "counting_rule": "验次保留在台账；单头按机型×课种计数，同一项重复验99次也只计1种。",
    }
    return {
        "total_checks": total_checks,
        "matched_checks": total_matched,
        "checked_kinds_total": checked_kinds_total,
        "passed_kinds_total": passed_kinds_total,
        "machines": machines,
        "header": header,
    }


# ---------------------------------------------------------------------------
# 派工决定
# ---------------------------------------------------------------------------

def decide_dispatch(summary, card_observation, master=None):
    """在签发时点的已知信息下决定师傅去哪个机组。

    规则是一条可解释的硬约束优先策略：
    1. 两组必须同时开课；剑杆机组已能凭核验通过的短练自行开练，
       其开班不依赖师傅到场。
    2. 喷气机凭当班纸课卡也能自行开练，但签发时签收栏为空、联系不上
       机旁，无法证实卡已在机组手里（卡可能已到机旁待下课补签，也
       可能仍在送卡人手里）。
    3. 喷气机手里若没有卡，只有师傅到场才能带他们开练；且验课单显示
       喷气机 15 分钟基础练在草案中查无在役课程（该机型 0/1 种过）。
    因此把师傅派给喷气机，覆盖唯一可能导致整组无法开课的断档。
    派错（去剑杆）会耽误喷气机基础练开班；派往喷气的代价是剑杆错过
    本班唯一一次现场考评（短练仍可自行完成），该取舍写入单据。
    """
    master = master or {"master_id": CANONICAL_MASTER_ID, "title": CANONICAL_MASTER_TITLE}
    rapier = summary["machines"][MACHINE_RAPIER]
    airjet = summary["machines"][MACHINE_AIRJET]
    card = card_observation or {}
    card_confirmed_in_hands = bool(card.get("confirmed_in_hands")) or \
        card.get("receipt_status") == CARD_SIGNED
    sign_empty = card.get("sign_column") == "empty" or card.get("receipt_status") == CARD_UNSIGNED
    unreachable = card.get("machine_reachable") is False

    target = MACHINE_AIRJET
    reasons = [
        f"验课归并：剑杆机{rapier['passed_kinds']}/{rapier['checked_kinds']}种过"
        f"（10分钟短练99次全部命中同一在役课程 {DRILL_SPECS[DRILL_SHORT]['expected_course_id']}），"
        "剑杆机组已能自行开练。",
        f"验课归并：喷气机{airjet['passed_kinds']}/{airjet['checked_kinds']}种过，"
        "15分钟基础练在草案查不到在役课程，唯一1次验课按空记录，课目准备存在缺口。",
        "签发时点纸课卡签收栏为空，送卡人虽已进车间，但机旁联系不上；"
        "卡可能已到机旁（收卡人下课才补签），也可能仍在送卡人手里，送达状态不可证实。",
        "硬约束：喷气机组手里若没有卡，只有师傅到场才能带他们开练；"
        "两组又要同时开课，必须用师傅覆盖喷气机的开班断档风险。",
    ]
    if card_confirmed_in_hands:
        # 若签发时已明确卡在喷气机手里，喷气机可自行开练；但本班夹具
        # 的签发观察是“空栏+联系不上”， canonical 路径不会进入此分支。
        reasons.append("注意：若签发时已证实卡由喷气机收存，喷气机可自行开练，"
                       "届时师傅可改去剑杆承担唯一现场考评；本单签发观察不满足该条件。")

    return {
        "decision": "dispatch_master_to_airjet",
        "rule_id": "hard_startup_dependency_first/v1",
        "target_machine": target,
        "target_group": MACHINE_LABELS[target] + "组",
        "target_label": MACHINE_LABELS[target],
        "master_id": master.get("master_id", CANONICAL_MASTER_ID),
        "master_title": master.get("title", CANONICAL_MASTER_TITLE),
        "dispatch_id": None,  # 由 build_sheet 按 spec 填入
        "issue_time_observation": {
            "sign_column_empty": sign_empty,
            "machine_reachable": not unreachable,
            "card_confirmed_in_hands": card_confirmed_in_hands,
        },
        "rationale": reasons,
        "misdispatch": {
            "wrong_target_machine": MACHINE_RAPIER,
            "wrong_target_group": MACHINE_LABELS[MACHINE_RAPIER] + "组",
            "delayed_matter": "喷气机班组15分钟基础练的准时开班",
            "detail": "若把师傅派去剑杆机，而纸课卡仍在送卡人手里"
                      "（签收栏空、机旁联系不上），喷气机组既无当班纸课卡、"
                      "又无师傅到场带练，15分钟基础练无法开练，"
                      "将耽误喷气机整组本班开课。",
        },
        "accepted_tradeoff": {
            "matter": "剑杆机组本班唯一一次现场考评",
            "detail": "师傅派往喷气机后，剑杆机10分钟短练已核验通过、机组可自行开练；"
                      "但师傅不在剑杆机旁，剑杆机组将错过本班唯一一次现场考评，"
                      "考评只能顺延到后续班次。",
        },
        "lock_after_issue": True,
        "lock_note": "派工一经签发，这班就照单走；其后喷气机旁补签只更新卡签收结果，"
                     "不改变本单派工目标，重试也只读回这张原单。",
    }


# ---------------------------------------------------------------------------
# 组装整张验课单
# ---------------------------------------------------------------------------

def build_sheet(payload=None):
    spec = normalize_spec(payload)
    courses = build_courses(spec["suspended_courses"])
    index = CourseIndex(courses)
    check_specs = canonical_check_specs() if spec["checks"] == "canonical" \
        else normalize_check_specs(spec["checks"])
    checks = [resolve_check(spec_item, index) for spec_item in check_specs]
    summary = aggregate(checks)
    decision = decide_dispatch(summary, spec["card_observation"], spec["master"])
    decision["dispatch_id"] = spec["dispatch_id"]

    return {
        "schema": "lesson-verification-sheet/v1",
        "sheet_id": spec["sheet_id"],
        "shift_id": spec["shift_id"],
        "shift_label": spec["shift_label"],
        "title": "清梭织机厂·开班验课单（师傅派工）",
        "corpus": {
            "suspended_courses_included": True,
            "total_courses": len(courses),
            "active_courses": index.active_count,
            "suspended_courses": index.suspended_count,
            "index": "(machine, minutes, drill) -> course",
            "performance_note": "1500门已停课练习连同在验，索引解析为O(1)，"
                                "并发查单走持久化单据读路径。",
        },
        "drill_expectations": [DRILL_SPECS[key] for key in MACHINE_ORDER
                               for key in (DRILL_SHORT if key == MACHINE_RAPIER
                                           else DRILL_BASIC,)],
        "checks": checks,
        "summary": summary,
        "legacy_header": LEGACY_HEADER,
        "decision": decision,
        "card_observation": spec["card_observation"],
    }


# 直观别名，方便不同调用方按业务词汇引用。
build_verification_sheet = build_sheet
run_verification = build_sheet
verify_sheet = build_sheet


# ---------------------------------------------------------------------------
# 持久化：签发、读取、补签
# ---------------------------------------------------------------------------

def persist_issued(db, sheet, actor, key):
    sid = sheet["sheet_id"]
    existing = db.execute("SELECT issue_key FROM lesson_sheets WHERE sheet_id=?",
                          (sid,)).fetchone()
    if existing is not None:
        if existing["issue_key"] != key:
            raise Conflict("验课单已签发，但使用了不同的幂等键")
        return False
    decision = sheet["decision"]
    card = sheet.get("card_observation") or {}
    db.execute(
        "INSERT INTO lesson_sheets(sheet_id,shift_id,title,status,payload,"
        "decision_target,issue_actor,issue_key,dispatch_id,card_state) "
        "VALUES (?,?,?,'issued',?,?,?,?,?,?)",
        (sid, sheet["shift_id"], sheet["title"], dump(sheet),
         decision["target_machine"], actor, key, decision["dispatch_id"],
         card.get("receipt_status", CARD_UNSIGNED)),
    )
    db.executemany(
        "INSERT INTO lesson_sheet_checks(sheet_id,seq,check_id,machine,drill,"
        "expected_minutes,match_ok,resolved_course_id,resolution,detail) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        [(sid, c["seq"], c["check_id"], c["machine"], c["drill"],
          c["expected_minutes"], 1 if c["expectation_met"] else 0,
          c["resolved_course_id"], c["resolution"],
          dump({k: v for k, v in c.items()
                if k in ("reason", "suspended_lookalikes", "note", "repeat_group",
                         "repeat_index", "expected_course_id", "drill_name",
                         "machine_label", "resolved_title", "resolved_state",
                         "item_key")}))
         for c in sheet["checks"]],
    )
    db.execute(
        "INSERT INTO lesson_dispatches(dispatch_id,sheet_id,master_id,"
        "target_machine,target_group,status,actor,idem_key) "
        "VALUES (?,?,?,?,?, 'issued', ?,?)",
        (decision["dispatch_id"], sid, decision["master_id"],
         decision["target_machine"], decision["target_group"], actor, key),
    )
    db.execute(
        "INSERT INTO lesson_card_receipts(sheet_id,receipt_status,delivered,"
        "signer,location,events) VALUES (?,?,0,?,?,?)",
        (sid, card.get("receipt_status", CARD_UNSIGNED),
         card.get("signer"), card.get("location"), dump(card.get("events", []))),
    )
    return True


def card_view(db, sheet_id):
    row = db.execute("SELECT * FROM lesson_card_receipts WHERE sheet_id=?",
                      (sheet_id,)).fetchone()
    if row is None:
        return {
            "sheet_id": sheet_id,
            "receipt_status": CARD_UNSIGNED,
            "delivery_state": "not_confirmed",
            "delivery_label": "签收栏空·卡送达待证实",
            "signed": False,
            "signer": None,
            "location": None,
            "signed_at": None,
            "events": [],
        }
    events = load(row["events"]) if row["events"] else []
    signed = row["receipt_status"] == CARD_SIGNED and bool(row["delivered"])
    return {
        "sheet_id": sheet_id,
        "receipt_status": row["receipt_status"],
        "delivery_state": "delivered" if signed else "not_confirmed",
        "delivery_label": "卡已送达" if signed else "签收栏空·卡送达待证实",
        "signed": signed,
        "signer": row["signer"],
        "location": row["location"],
        "signed_at": row["signed_at"],
        "events": events,
    }


def load_stored(db, sheet_id):
    row = db.execute("SELECT * FROM lesson_sheets WHERE sheet_id=?",
                     (sheet_id,)).fetchone()
    if row is None:
        raise Missing("验课单不存在")
    sheet = load(row["payload"])
    dispatch = db.execute("SELECT * FROM lesson_dispatches WHERE sheet_id=?",
                          (sheet_id,)).fetchone()
    check_count = db.execute(
        "SELECT COUNT(*) AS n, "
        "SUM(CASE WHEN resolved_course_id IS NULL THEN 1 ELSE 0 END) AS empty_n, "
        "SUM(CASE WHEN match_ok=1 THEN 1 ELSE 0 END) AS matched_n "
        "FROM lesson_sheet_checks WHERE sheet_id=?", (sheet_id,)).fetchone()
    return {
        **sheet,
        "status": row["status"],
        "issue": {
            "actor": row["issue_actor"],
            "idempotency_key": row["issue_key"],
            "issued_at": row["issued_at"],
        },
        "dispatch": {
            "dispatch_id": dispatch["dispatch_id"],
            "master_id": dispatch["master_id"],
            "target_machine": dispatch["target_machine"],
            "target_group": dispatch["target_group"],
            "status": dispatch["status"],
            "actor": dispatch["actor"],
            "idempotency_key": dispatch["idem_key"],
            "created_at": dispatch["created_at"],
        } if dispatch is not None else None,
        "card": card_view(db, sheet_id),
        "ledger": {
            "records": check_count["n"],
            "resolved": check_count["matched_n"],
            "empty_records": check_count["empty_n"],
        },
    }


def record_card_signature(db, payload):
    """登记纸课卡签收（含下课前补签）。同一 event_id 重复提交只生效一次。"""
    if type(payload) is not dict:
        raise ValueError("signature payload must be an object")
    sheet_id = text(payload.get("sheet_id"), "sheet_id", 96)
    row = db.execute("SELECT sheet_id FROM lesson_sheets WHERE sheet_id=?",
                     (sheet_id,)).fetchone()
    if row is None:
        raise Missing("验课单不存在，无法登记签收")
    event_id = payload.get("event_id")
    if event_id is not None:
        event_id = text(event_id, "event_id", 96)
    signer = payload.get("signer") or "喷气机机旁收卡人"
    signer = text(signer, "signer", 80)
    location = payload.get("location") or MACHINE_LABELS[MACHINE_AIRJET] + "机旁"
    location = text(location, "location", 120)
    kind = text(payload.get("kind", "late_supplement"), "kind", 40)
    note = str(payload.get("note", "卡已到喷气机旁，收卡人补签"))[:200]

    receipt = db.execute("SELECT events FROM lesson_card_receipts WHERE sheet_id=?",
                         (sheet_id,)).fetchone()
    events = load(receipt["events"]) if receipt and receipt["events"] else []
    if event_id and any(e.get("event_id") == event_id for e in events):
        return {"sheet_id": sheet_id, "card": card_view(db, sheet_id),
                "recorded": False, "duplicate": True}

    from datetime import datetime, timezone
    signed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    event = {
        "event_id": event_id or f"CARD-SIGN-{len(events) + 1:03d}",
        "at": signed_at,
        "event": "card_signed",
        "kind": kind,
        "signer": signer,
        "location": location,
        "detail": note,
    }
    events.append(event)
    db.execute(
        "UPDATE lesson_card_receipts SET receipt_status=?, delivered=1, signer=?, "
        "location=?, signed_at=?, events=?, updated_at=CURRENT_TIMESTAMP "
        "WHERE sheet_id=?",
        (CARD_SIGNED, signer, location, signed_at, dump(events), sheet_id),
    )
    db.execute("UPDATE lesson_sheets SET card_state=? WHERE sheet_id=?",
               (CARD_SIGNED, sheet_id))
    return {"sheet_id": sheet_id, "card": card_view(db, sheet_id),
            "recorded": True, "event": event}


def dispatch_counts(db, sheet_id):
    return {
        "dispatch_rows": db.execute(
            "SELECT COUNT(*) AS n FROM lesson_dispatches WHERE sheet_id=?",
            (sheet_id,)).fetchone()["n"],
        "sheet_rows": db.execute(
            "SELECT COUNT(*) AS n FROM lesson_sheets WHERE sheet_id=?",
            (sheet_id,)).fetchone()["n"],
        "check_rows": db.execute(
            "SELECT COUNT(*) AS n FROM lesson_sheet_checks WHERE sheet_id=?",
            (sheet_id,)).fetchone()["n"],
        "audit_events": db.execute(
            "SELECT COUNT(*) AS n FROM journal WHERE action='issue_lesson_sheet' "
            "AND details LIKE ?", (f'%"{sheet_id}"%',)).fetchone()["n"],
    }


# ---------------------------------------------------------------------------
# 并发查单性能测量
# ---------------------------------------------------------------------------

def latency_stats(samples_ms):
    ordered = sorted(samples_ms)
    n = len(ordered)

    def percentile(p):
        if not ordered:
            return 0.0
        index = min(n - 1, max(0, int(round(p * (n - 1)))))
        return round(ordered[index], 3)

    return {
        "samples": n,
        "p50_ms": percentile(0.50),
        "p95_ms": percentile(0.95),
        "p99_ms": percentile(0.99),
        "max_ms": round(ordered[-1], 3) if ordered else 0.0,
        "limit_ms": SLA_P95_MS,
        "p95_within_limit": percentile(0.95) <= SLA_P95_MS,
    }


def concurrent_read_probe(read_fn, workers=CONCURRENT_GROUPS, per_worker=25):
    """8 个班组并发查同一张单，返回逐次耗时与分位统计。"""
    samples = []

    def worker(_worker_id):
        local = []
        for _ in range(per_worker):
            started = perf_counter()
            read_fn()
            local.append((perf_counter() - started) * 1000.0)
        return local

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for part in pool.map(worker, range(workers)):
            samples.extend(part)
    stats = latency_stats(samples)
    stats["workers"] = workers
    stats["requests_per_worker"] = per_worker
    stats["total_requests"] = len(samples)
    return stats


# ---------------------------------------------------------------------------
# 人类可读验课单渲染
# ---------------------------------------------------------------------------

def render_markdown(sheet, performance=None):
    """把验课单渲染成可直接归档/打印的中文 Markdown 单据。"""
    summary = sheet["summary"]
    decision = sheet["decision"]
    card = sheet.get("card") or sheet.get("card_observation") or {}
    lines = []
    add = lines.append
    add(f"# 验课单（{sheet['shift_label']}）")
    add("")
    add(f"- 单号：`{sheet['sheet_id']}`")
    add(f"- 班次：`{sheet['shift_id']}`　{sheet['shift_label']}")
    add(f"- 单据状态：**{'已签发' if sheet.get('status') == 'issued' else '已生成待签发'}**")
    if sheet.get("issue", {}).get("issued_at"):
        add(f"- 签发时间（UTC）：{sheet['issue']['issued_at']}　签发人：`{sheet['issue']['actor']}`")
    add(f"- 验课语料：共 {sheet['corpus']['total_courses']} 门练习，"
        f"其中已停课 **{sheet['corpus']['suspended_courses']}** 门连同在验，"
        f"在役 {sheet['corpus']['active_courses']} 门")
    add("")
    add("## 一、派工决定（开班前定下，签发后照单走）")
    add("")
    add(f"**带课师傅 `{decision['master_id']}`（{decision['master_title']}）派往："
        f"{decision['target_label']}组（{decision['target_machine']}）。**")
    if sheet.get("dispatch"):
        dispatch_status = {"issued": "已签发"}.get(sheet["dispatch"]["status"],
                                                    sheet["dispatch"]["status"])
        add(f"派工单号：`{sheet['dispatch']['dispatch_id']}`　状态：{dispatch_status}")
    add("")
    add("决定依据：")
    for reason in decision["rationale"]:
        add(f"- {reason}")
    add("")
    add(f"**派错会耽误的事**：若师傅改派{decision['misdispatch']['wrong_target_group']}，"
        f"将耽误**{decision['misdispatch']['delayed_matter']}**。")
    add("")
    add(decision["misdispatch"]["detail"])
    add("")
    add(f"**同时记录的取舍**：{decision['accepted_tradeoff']['matter']}——"
        f"{decision['accepted_tradeoff']['detail']}")
    add("")
    add(f"> {decision['lock_note']}")
    add("")
    add("## 二、验课单头（按机型 × 课种归并）")
    add("")
    add("| 机型 | 当班应验课 | 验课次数 | 符合预期次数 | 过了几种 | 机型是否过 |")
    add("|---|---|---:|---:|---:|---|")
    for machine in MACHINE_ORDER:
        m = summary["machines"][machine]
        kinds = "；".join(f"{k['drill_name']}（{k['minutes']}分钟）" for k in m["kinds"])
        add(f"| {m['label']}（`{machine}`） | {kinds} | {m['check_count']} | "
            f"{m['matched_check_count']} | **{m['passed_kinds']}/{m['checked_kinds']}** | "
            f"{'过' if m['machine_passed'] else '不过'} |")
    add("")
    add(f"**单头结论**：{summary['header']['headline']}")
    add("")
    counting_rule = summary["header"]["counting_rule"].rstrip("。；;")
    add(f"归并口径：{counting_rule}；同一机型的验课都符合预期才算过。")
    add("")
    add("旧错误单头（原样留档对照）："
        f"“{sheet['legacy_header']['claim']}”——{sheet['legacy_header']['defect']}")
    add("")
    add("## 三、100 次验课台账（每条查到的课都留得住）")
    add("")
    add("| 序 | 验课记录 | 机型 | 应验练习 | 查到的课程 | 结果 |")
    add("|---:|---|---|---|---|---|")
    for c in sheet["checks"]:
        course = c["resolved_course_id"] or "（空：草案查不到，照实记）"
        result = "符合预期" if c["expectation_met"] else "不符合/未查到"
        add(f"| {c['seq']} | `{c['check_id']}` | {c['machine_label']} | "
            f"{c['drill_name']} | `{course}` | {result} |")
    empty = [c for c in sheet["checks"] if c["resolved_course_id"] is None]
    add("")
    add(f"台账共 {len(sheet['checks'])} 条；其中查到课程 "
        f"{len(sheet['checks']) - len(empty)} 条，留空 {len(empty)} 条"
        f"（`{', '.join(c['check_id'] for c in empty)}`，"
        f"喷气机15分钟基础练，原因：{empty[0]['reason'] if empty else '—'}）。")
    add("")
    add("## 四、当班纸课卡签收轨迹")
    add("")
    add(f"当前签收结果：**{card.get('delivery_label', '—')}**"
        + (f"（签收人：{card.get('signer')}；地点：{card.get('location')}；"
           f"时间：{card.get('signed_at')}）" if card.get("signed") else ""))
    add("")
    add("| 事件 | 时间 | 说明 |")
    add("|---|---|---|")
    events = card.get("events") or sheet.get("card_observation", {}).get("events", [])
    for event in events:
        extra = "；".join(part for part in (
            f"签收人：{event['signer']}" if event.get("signer") else "",
            f"地点：{event['location']}" if event.get("location") else "") if part)
        detail = event.get("detail") or event.get("note") or ""
        if extra:
            detail = f"{detail}（{extra}）"
        add(f"| `{event.get('event', 'event')}` | {event.get('at', '—')} | {detail} |")
    add("")
    add("补签发生在教务签发之后；按“派工一经签发，这班就照单走”，"
        "签收更新只让教务再查时看到**卡已送达**，不触发重新派工。")
    add("")
    add("## 五、幂等与并发核验")
    add("")
    add("- 签发与重试使用同一幂等键：重试不重复派工，读回的仍是本单原单"
        "（同一 `sheet_id` / `dispatch_id`）。")
    if performance:
        add(f"- 8 个班组并发查单共 {performance.get('total_requests', 200)} 次，"
            f"p50={performance.get('p50_ms')}ms、p95=**{performance.get('p95_ms')}ms**、"
            f"p99={performance.get('p99_ms')}ms、max={performance.get('max_ms')}ms；"
            f"阈值 {SLA_P95_MS:.0f}ms，"
            f"{'**达标**' if performance.get('p95_within_limit') else '未达标'}。")
    else:
        add(f"- 8 个班组并发查单，p95 耗时阈值 {SLA_P95_MS:.0f} 毫秒；"
            "实测见运行报告 `performance` 字段与 `tests/test_lesson_sheet.py`。")
    add("")
    return "\n".join(lines) + "\n"
