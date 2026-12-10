"""验课单公开入口（模块别名）。

主实现位于 :mod:`app.lesson_sheet`；本模块以业务词汇 ``verification``
重新导出同一套规则与持久化函数，便于按“验课/核验”语义直接引用：

    from app.verification import build_verification_sheet, decide_dispatch
"""

from app.lesson_sheet import (  # noqa: F401
    CARD_SIGNED,
    CARD_UNSIGNED,
    CANONICAL_CARD_EVENT_ID,
    CANONICAL_DISPATCH_ID,
    CANONICAL_MASTER_ID,
    CANONICAL_SHEET_ID,
    CANONICAL_SHIFT_ID,
    CONCURRENT_GROUPS,
    DRILL_BASIC,
    DRILL_SHORT,
    DRILL_SPECS,
    LEGACY_HEADER,
    MACHINE_AIRJET,
    MACHINE_LABELS,
    MACHINE_ORDER,
    MACHINE_RAPIER,
    SLA_P95_MS,
    SUSPENDED_COURSE_COUNT,
    TOTAL_CHECKS,
    CourseIndex,
    aggregate,
    build_courses,
    build_sheet,
    build_verification_sheet,
    canonical_card_observation,
    canonical_check_specs,
    canonical_spec,
    concurrent_read_probe,
    decide_dispatch,
    dispatch_counts,
    latency_stats,
    load_stored,
    normalize_check_specs,
    normalize_spec,
    persist_issued,
    record_card_signature,
    render_markdown,
    resolve_check,
    run_verification,
    verify_sheet,
)
