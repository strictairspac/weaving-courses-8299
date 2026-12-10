# HTTP 字段

启动前设置 CATALOG_VIEWER_TOKEN、CATALOG_EDITOR_TOKEN 和 CATALOG_PUBLISHER_TOKEN，三个值须各不相同且至少 24 字符。
通过 Authorization: Bearer … 传递凭据。服务监听回环地址时，可直接从同机调用。各角色可用 CATALOG_<ROLE>_ACTOR 绑定稳定业务账号。

| 方法 | 路径 | 输入或作用 |
|---|---|---|
| GET | /healthz | 运行时版本、SQLite 日志模式和当前发布 |
| GET | /v1/profile | 项目场景、查询样例和操作名称 |
| POST | /v1/search | query 对象和可选 observe 布尔值，记录曝光后返回 impression_id |
| POST | /v1/feedback | impression_id、item_id、event |
| GET | /v1/deltas | after、ceiling、limit，游标页只含变更元数据 |
| GET | /v1/releases | 版本、策略摘要和草稿状态 |
| POST | /v1/preview | revision、可选 examples 数组 |
| POST | /v1/ingest | 一个或多个具备 id 和单调 sequence 的 events |
| POST | /v1/stage | policy 对象 |
| POST | /v1/publish | revision、expected_generation、可选校验字段 |
| POST | /v1/rollback | expected_generation、target_generation |
| POST | /v1/operate | command、payload、expected_generation |
| GET | /v1/audit | after |
| GET | /v1/measurements | generation |
| POST | /v1/verification | 验课单规格（可空 `{}` 用标准班夹具）：跑 100 次验课归并与派工决定，不落库 |
| POST | /v1/verification/issue | 验课单规格；须带 `Idempotency-Key`，签发派工；同键同内容重试读回原单 |
| GET | /v1/verification/sheets/{sheet_id} | 读取已签发验课单（100 条台账、单头汇总、派工与实时纸课卡签收状态） |
| POST | /v1/verification/card-sign | `sheet_id`、可选 `event_id/signer/location/kind/note`，登记纸课卡签收或喷气机旁补签 |

验课单口径：剑杆机验 10 分钟短练、喷气机验 15 分钟基础练；单头按“机型×课种”报各机型过了几种，同机型验课全部符合预期才算过；100 条验课逐条保留查到的课程，查不到的一条 `resolved_course_id` 为 `null`。标准夹具的派工决定为 `decision.target_machine="airjet"`（师傅派往喷气机组）。签发后补签只更新 `card.delivery_label="卡已送达"`，不改变派工。

变更请求需指定 Idempotency-Key。同账号使用相同键重放内容会读回原结果。换内容须换键。
输入错误、未授权、版本冲突分别返回 400、401/403、409。错误响应带 error 和 message。

验课单也提供终端命令：`python3 -m app verify-sheet [spec.json|-]`、`issue-sheet <spec.json> --key <key>`、`get-sheet <sheet_id>`、`sign-card <sign.json>`、以及一键跑通整班场景（含 8 并发 p95 测量）的 `python3 -m app sheet-demo`。详见 [验课单说明](verification.md)。
