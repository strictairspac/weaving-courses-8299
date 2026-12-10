PROFILE={"title":"清梭学工·值班织机练习建议","summary":"清梭织机厂内培训组按机型资质和工位推荐 15–40 分钟的合规练习。两种教务数据版次以不同口径记实操分钟，缺失或过期时只展示基础练。","direction":"在线特征契约与缺口兜底","object":"织机轮班新人资格快照、实操分钟和练习课次","outcome":"含特征换算证据、机型权限与有效报名回执的下一班实训建议","workflow":["08:00 教务发出 v1 带历史分钟的资质清单。","08:30 对接 v2 出勤练习片段秒数。","09:00 依据工位、时长和上机权限筛课。","09:15 对没有有效证据的织工推荐基础练。","09:20 班长同步证件过期或资质提升。","09:30 学员确认推荐中的课次，收取报名凭证。"]}
RECORDS=[
{"id":"W-EYE","kind":"course","machine":"rapier","minutes":20,"skill":"thread","level":2,"min_practice":35,"seats":2,"state":"open"},
{"id":"W-INTRO","kind":"course","machine":"rapier","minutes":15,"skill":"setup","level":0,"min_practice":0,"seats":6,"state":"open"},
{"id":"W-HOLD","kind":"course","machine":"rapier","minutes":30,"skill":"tension","level":3,"min_practice":60,"seats":2,"state":"open"},
{"id":"W-JET","kind":"course","machine":"airjet","minutes":15,"skill":"setup","level":0,"min_practice":0,"seats":3,"state":"open"},
{"id":"F-SAMPLE","kind":"features","actor":"demo-viewer","version":1,"serial":4,"observed":100,"minutes":40,"level_by_machine":{"rapier":2},"focus":{"thread":7}},
]
POLICY={"fresh_days":21,"machines":["rapier","airjet"],"warmup_score":2,"tiers":[2,4,7,9]}
OTHER_POLICY={**POLICY,"fresh_days":14}
Q={"machine":"rapier","day":105,"available_minutes":25}
DEMOS=[(Q,"W-EYE"),({**Q,"day":130},"W-INTRO"),({**Q,"available_minutes":15},"W-INTRO"),({**Q,"machine":"airjet"},"W-JET")]
COMMANDS={"ingest_skill_features":"按教务流水接收新版特征，缺项时切换课程兜底。","enroll_practice":"学员基于当前特征与剩余名额确认一门练习。"}
VIEWER_COMMANDS=("enroll_practice",)
