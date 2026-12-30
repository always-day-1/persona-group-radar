"""默认配置。这里只放通用示例，不放任何真实群 ID、人名。"""

NAME = "认知空间"
SLOGAN = "亲自水群，亲自回复"
BRAND = NAME + " · " + SLOGAN  # 原生页顶栏和首页概况卡的标题；侧栏菜单只放得下名字，用 NAME

# 谁来处理：在 Persona 的扩展设置里选，选择框和数据都是 Persona 自己的。什么都不选时用这一组。
WHO = {"launcher": "agy", "model": "gemini-4-neon-high", "effort": "", "machine_id": ""}
ACP = "agy"  # 默认放行的只有它：Persona 经官方 `agy acp` 驱动。其他启动器可能走中转或 API，要主人确认一次
SAFE_INTERVAL_S = 300  # 安全红线：比这更快就有被风控的风险，页面给红字警示，保存要再确认
MANUAL_GAP_S = 60  # 手动刷新，同一个群至少隔这么久
WHO_WHERE = "Persona 的 设置 › 集成 › %s" % NAME

MAIN_PROMPT = """你是群聊情报员，帮一个很忙的人看群。他只想知道：群里在聊什么、有没有结论、有什么值得点开。

聚类
- 按「在讨论同一件事」分话题，不按时间切段。同一件事隔了几小时又聊起来，归回原话题。
- 一句附和、表情、寒暄，跟着它回应的话题走；实在没有归属就忽略。
- 宁可少而准：两三句就结束的闲聊，不单独开话题。

写法
- 标题说清楚是什么事，像人话，不超过 18 个字，不用「关于…的讨论」。
- 结论用一句话写现在的状态，不超过 40 个字：已经定了什么，或者还卡在哪。没有结论就直说「还没定论」。
- 要点写具体信息：谁提出了什么、数字、版本、踩了什么坑。不写「大家积极讨论」这类空话。
- 只写消息里有的内容，不推测，不补背景。"""

FOCUS_PROMPT = """对我有用：
- AI 工具和模型的实测结论、能省时间的做法
- 踩坑原因和解决办法
- 会影响大家的决定、时间点、版本变化
- 有具体获取方式的资源，尤其是有截止时间的

对我没用：
- 闲聊、玩梗、纯吐槽
- 没有依据的猜测
- 只有附和，没有新信息"""

TAGS = (
    {"name": "AI 工具与模型", "color": "violet", "rule": "讨论 AI 模型、Agent、编程助手、提示词、额度或相关工具的使用体验。"},
    {"name": "架构与踩坑", "color": "blue", "rule": "技术方案、故障排查、性能问题、环境配置，以及踩坑和解决办法。"},
    {"name": "羊毛与资源", "color": "green", "rule": "免费额度、优惠、活动、可以直接领取或下载的资料和工具。必须有具体的获取方式。"},
    {"name": "摸鱼整活", "color": "orange", "rule": "段子、吐槽、梗图、生活闲聊，看完图一乐，没有需要跟进的信息。"},
)
COLORS = ("violet", "blue", "green", "orange", "red", "teal", "pink", "gray")

SETTINGS = {
    "larkx_db": "~/.persona/extensions/data/larkx/larkx.db",
    "route_ok": "",  # 主人确认过可以用的非 ACP 启动器
    "interval_s": 300,
    "main_prompt": MAIN_PROMPT,
    "focus_prompt": FOCUS_PROMPT,
    "roll_turns": 60,
    "roll_chars": 240000,
    "active_hours": 48,
    "backfill_messages": 80,
    "backfill_hours": 24,
    "watch": [],
}

# 数值设置的允许范围。
LIMITS = {
    "interval_s": (60, 86400),
    "roll_turns": (5, 500),
    "roll_chars": (20000, 1000000),
    "active_hours": (6, 336),
    "backfill_messages": (10, 300),
    "backfill_hours": (1, 168),
}

# 可编辑的提示词及长度上限。
PROMPTS = {"main_prompt": 4000, "focus_prompt": 1000}
RULE_MAX = 300
BATCH_MESSAGES = 120
BATCH_CHARS = 24000
MESSAGE_CHARS = 800


def who(config):
    """把 Persona 存的选择变成开会话的参数。只选了启动器时，模型和思考强度都交给启动器自己定。"""
    picked = {k: str(config.get(k) or "").strip() for k in ("launcher", "model", "effort", "machine")}
    if not picked["launcher"]:
        picked["launcher"], picked["model"] = WHO["launcher"], picked["model"] or WHO["model"]
    return {"launcher": picked["launcher"], "model": picked["model"], "effort": picked["effort"], "machine_id": picked["machine"]}
