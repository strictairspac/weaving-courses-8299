"""师傅派工决定入口别名，规则实现见 :mod:`app.lesson_sheet`。

核心结论：签发时签收栏空且联系不上机旁，喷气机存在“无卡即无法开练”
的硬约束，师傅派往喷气机组；派错去剑杆会耽误喷气机 15 分钟基础练开班。
"""

from app.lesson_sheet import (  # noqa: F401
    CANONICAL_DISPATCH_ID,
    CANONICAL_MASTER_ID,
    MACHINE_AIRJET,
    MACHINE_RAPIER,
    build_sheet,
    canonical_spec,
    decide_dispatch,
    persist_issued,
)
