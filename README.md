# 清梭学工·值班织机练习建议

清梭织机厂内培训组按机型资质和工位推荐 15–40 分钟的合规练习。两种教务数据版次以不同口径记实操分钟，缺失或过期时只展示基础练。

交接结果为含特征换算证据、机型权限与有效报名回执的下一班实训建议。

## 本地运行

使用 Python 3.11.2。应用只依赖标准库，SQLite 以 WAL 模式保存状态。
在新数据文件上运行演示。命令接受 JSON 文件，也可使用 `-` 从标准输入读取。

```sh
export CATALOG_DB=data/example.sqlite3
python3 -m app seed
python3 -m app demo
python3 -m app --actor demo-viewer --role viewer search examples/query.json
python3 -m app --actor demo-viewer --role viewer search examples/dirty-query.json
python3 -m app operate examples/operation.json --key sample-operation
python3 -m app --actor demo-viewer --role viewer search examples/after-query.json
python3 -m app deltas --limit 4
python3 -m unittest
```

正常样例首条结果为 `W-EYE`。异常样例命令报告结构化输入错误。
可在已配置 pytest 的测试环境中运行 `pytest -q`。

## 开班验课单（剑杆短练 / 喷气基础练与师傅派工）

`app/lesson_sheet.py` 实现开班前的验课单：剑杆机验 10 分钟短练（99 次同项重复），喷气机验 15 分钟基础练（1 次，草案查不到则照实留空）。单头按“机型×课种”报清两种机型各过几种，同机型全部符合预期才算过；100 条验课逐条持久化查到的课程。标准夹具结论为**带课师傅派往喷气机组**——签发时纸课卡签收栏空且联系不上机旁，喷气机“无卡只有师傅到场才能开练”，派错去剑杆会耽误喷气机基础练整组开班（剑杆则错过本班唯一现场考评，短练仍可自行开练）。

```sh
python3 -m app sheet-demo                      # 一键跑通：验课→签发→同键重试→喷气机旁补签→再查卡已送达→8并发p95
python3 -m app verify-sheet                    # 只生成标准班验课单（也可传 JSON 规格或 -）
python3 -m app issue-sheet examples/verification-spec.json --key shift-20261210-am
python3 -m app sign-card examples/verification-card-sign.json
python3 -m app get-sheet YS-20261210-AM-01
python3 -m pytest tests/test_lesson_sheet.py -q
```

HTTP 新增 `POST /v1/verification`、`POST /v1/verification/issue`（带 `Idempotency-Key`）、`GET /v1/verification/sheets/{id}`、`POST /v1/verification/card-sign`，字段与口径见 [HTTP 字段](docs/http.md) 和 [验课单说明](docs/verification.md)；交付单据见仓库根目录 [`验课单.md`](验课单.md) 与 [`examples/verification-sheet.json`](examples/verification-sheet.json)。1500 门已停课练习连同在验，8 班组并发查单 p95 硬阈值 200ms（实测约 10ms）。

## 业务流程

- 08:00 教务发出 v1 带历史分钟的资质清单。
- 08:30 对接 v2 出勤练习片段秒数。
- 09:00 依据工位、时长和上机权限筛课。
- 09:15 对没有有效证据的织工推荐基础练。
- 09:20 班长同步证件过期或资质提升。
- 09:30 学员确认推荐中的课次，收取报名凭证。

## HTTP 服务

通过环境变量传入三枚不同、长度至少 24 位的 ASCII 令牌。
`viewer` 可查询和反馈，`editor` 可导入和预演，`publisher` 可发布、回滚和审计。
`CATALOG_DB` 指定本地 SQLite 文件。`CATALOG_PORT` 可覆盖 Compose 的宿主机端口。

```sh
export CATALOG_VIEWER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_EDITOR_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
export CATALOG_PUBLISHER_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
docker compose up --build -d
```

默认 Compose 端口为 19834，健康检查为 `/healthz`。本地可运行 `python3 -m app serve --seed`。
可用接口见 [HTTP 字段](docs/http.md)，上线与回滚规则见 [变更发布](docs/releases.md)。

## 目录结构

```text
app/                  Python 应用入口、命令和 HTTP 服务
  access.py           三角色授权与请求身份
  cli*.py             JSON 子命令、输入解析和错误退出
  http_api.py         ThreadingHTTPServer 与请求并发上限
  protocol.py         版本化 HTTP 路由及 JSON 请求边界
  db.py / schema.py   SQLite WAL 初始化、事务和表约束
  inventory.py        有序输入、软撤回与草稿快照
  postings.py         版本化倒排词项及增量更新
  releases.py         发布代次、校验与回滚
  release_checks.py   样例预演及校验签名
  search.py           请求读取固定代次并分发给领域引擎
  mutations.py        在同一事务内执行领域操作和重新发布
  feedback.py        曝光与反馈登记
  journal.py         幂等回执和审计事件
  lesson_sheet.py    验课单：100次验课归并、机型过种统计、师傅派工决定、卡签收与并发性能
  verification.py     验课单业务词汇别名入口（同一实现）
  domain/            本业务查询、写入规则与演示数据
    contracts.py    项目约定、演示数据和可用操作
    engine.py       在线检索、推荐或答案选择
    workflow.py     业务变更校验及生成记录变更
    snapshot.py      查询和写入共用的业务规则
tests/               unittest 业务规则、并发、发布与端到端测试
  test_lesson_sheet.py 验课单归并/派工/幂等/补签/8并发p95/HTTP/CLI
examples/            正常查询、异常查询、上线操作与验课单规格/单据/补签 JSON
  verification-sheet.json 补签后标准班最终验课单（机器可读，含100条台账）
验课单.md            标准班已签发验课单（中文单据，含100行台账与派工决定）
docs/                HTTP 合约、发布运行说明与验课单说明 verification.md
Dockerfile           固定到 Python 3.11.2 的基础镜像
compose.yaml         API 服务和 SQLite 命名卷
requirements.txt     空依赖清单
pyproject.toml       工程元数据和可选 pytest 发现配置
```
