# 验课单：开班派工与纸课卡签收

开班前，教务用验课单决定要不要给喷气机组派带课师傅。本目录的
`app/lesson_sheet.py` 实现这条业务线，并用 SQLite 表
`lesson_sheets / lesson_sheet_checks / lesson_dispatches / lesson_card_receipts`
持久化；幂等签发复用 `journal.once` 的 `requests` 回执表。

## 业务口径

| 机型 | 代码 | 当班验的练习 | 标准夹具中的验课次数 | 草案解析结果 |
|---|---|---|---:|---|
| 剑杆机 | `rapier` | 10 分钟短练 `short_10`（`LS-RAPIER-SHORT-10`） | 99（同一项重复验） | 99 条全部命中同一在役课程 |
| 喷气机 | `airjet` | 15 分钟基础练 `basic_15`（期望 `LS-AIRJET-BASIC-15`） | 1（`CHK-0100`） | 草案无在役课程，`resolved_course_id=null` 照实留空 |

- 验课语料**连同 1500 门已停课练习一起索引**（`LS-SUSP-00001..`，其中
  `LS-SUSP-AIRJET-BASIC-15-OLD` 是与喷气基础练同名同时长的停课旧课）。
  解析键为 `(machine, minutes, drill)`，只认 `state=="open"` 的在役课程；
  停课课进索引、可作为 `suspended_lookalikes` 证据，但不得顶替当班课。
- **单头按“机型 × 课种”归并**：99 次重复只算剑杆 1 个课种。正确单头为
  剑杆机过 `1/1` 种（机型过）、喷气机过 `0/1` 种（机型不过），全单合计
  过 `1/2` 种；原始 100 条验次仍逐条留在台账。旧单头“100 项过 99 项”
  作为 `legacy_header` 原样留档对照。
- **通过规则**：同一课种内全部验课 `expectation_met=true` 该种才算过；
  同一机型的课种全部通过，该机型才算过。

## 派工决定

标准夹具在签发时点的已知信息是：送卡人已进车间、签收栏空、机旁联系不上；
纸课卡可能已到喷气机旁（收卡人下课才补签），也可能仍在送卡人手里。

规则 `hard_startup_dependency_first/v1` 的结论：

```json
{ "decision": "dispatch_master_to_airjet", "target_machine": "airjet",
  "master_id": "MASTER-01", "dispatch_id": "DP-20261210-AIRJET-01" }
```

理由是硬约束优先：**喷气机组手里若没有卡，只有师傅到场才能带他们开练**，
而卡是否在机组手里在签发时不可证实；同时验课单显示喷气基础练在草案中
查无在役课程。两组又要同时开课，师傅必须覆盖喷气机唯一可能整组断档的
风险。剑杆短练已核验通过、机组可自行开练。

单据同时写明：

- **派错会耽误的事**：若师傅改派剑杆机，而卡仍在送卡人手里，喷气组既无
  纸课卡又无师傅，15 分钟基础练无法开练——耽误喷气机整组本班开班。
- **接受的取舍**：师傅去喷气后，剑杆组错过本班唯一一次现场考评（短练
  仍可自行完成，考评顺延）。
- **签发锁定**：`lock_after_issue=true`。派工一经签发这班就照单走；
  其后喷气机旁补签只更新卡签收结果，不重派、不改目标。

## 生命周期与幂等

1. `verify-sheet` / `POST /v1/verification`：纯计算返回完整单据
   （汇总 + 100 条台账 + 决定 + 签发观察），不落库。
2. `issue-sheet <spec.json> --key <key>` /
   `POST /v1/verification/issue`（带 `Idempotency-Key`）：
   在一个写事务内建单、写 100 条台账、写唯一派工单、写卡回执初始行，
   并追加一条 `issue_lesson_sheet` 审计事件；随后由 `journal.once`
   把响应存入 `requests`。
   - 同 actor + 同键 + 同内容重试：直接读回首次响应，
     `sheet_id/dispatch_id` 与首次完全一致，派工表仍只有 1 行、审计 1 条。
   - 同键换内容：`409 conflict`（幂等键属于不同内容）。
   - 同单号换键：`409 conflict`（验课单已由其他键签发）。
   - 并发相同重试由 SQLite 写事务 + `requests` 主键保证只落一次。
3. `sign-card` / `POST /v1/verification/card-sign`：登记签收事件。
   标准流程在签发后补一条 `CARD-SIGN-AIRJET-LATE-01`（地点“喷气机旁”，
   `kind=late_supplement`），回执变为 `receipt_status=signed`、
   `delivery_label="卡已送达"`。相同 `event_id` 重复提交只生效一次。
4. `get-sheet <sheet_id>` / `GET /v1/verification/sheets/<id>`：
   返回单据 payload 合并实时派工与卡回执（含完整事件轨迹与
   `ledger={records:100, resolved:99, empty_records:1}`）。
   因此教务在补签后再查，能看到**卡已送达**；而重试签发读回的仍是
   签发当时那张原单（其中卡状态为未签收快照）。

## 性能

语料 1506 门（6 在役 + 1500 停课）建索引后，100 次解析约 1–2 ms。
读路径走 SQLite 持久化单据（单事务、按主键取 payload + 100 行台账计数）。
`sheet-demo` 与 `tests/test_lesson_sheet.py` 用 8 个线程各查 25 次
（共 200 次）测量，本机典型结果 p95 ≈ 10–15 ms，远低于
**95% 验单耗时 ≤ 200 ms** 的阈值；测试以 `p95_ms <= 200` 为硬断言。

## 本地演示

```sh
# 一键跑完整班场景并输出 JSON 报告（含 markdown 单据与性能分位）
python3 -m app --db /tmp/yanke.sqlite3 --actor jiaowu --role publisher sheet-demo

# 只看标准夹具的验课单（可省略输入，默认标准班）
python3 -m app verify-sheet

# 用样例规格签发（幂等键决定重试语义）
python3 -m app --db /tmp/yanke.sqlite3 issue-sheet examples/verification-spec.json --key shift-20261210-am

# 喷气机旁补签
python3 -m app --db /tmp/yanke.sqlite3 sign-card examples/verification-card-sign.json

# 教务再查：可见“卡已送达”
python3 -m app --db /tmp/yanke.sqlite3 get-sheet YS-20261210-AM-01
```

仓库内已生成两份交付物：

- [`../验课单.md`](../验课单.md)：可归档/打印的中文单据（含 100 行台账）。
- [`verification-sheet.json`](verification-sheet.json)：补签后最终单据的
  机器可读视图；[`verification-spec.json`](verification-spec.json) 为签发规格；
  [`verification-card-sign.json`](verification-card-sign.json) 为补签请求。

测试：`python3 -m pytest tests/test_lesson_sheet.py -q`
（全量 `python3 -m unittest` 共 67 个用例）。
