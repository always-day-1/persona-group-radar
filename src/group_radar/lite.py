"""用宿主组件画的窄栏，内容和主页面一致，出现在两个地方：桌面右侧栏（开着它看别的对话），以及手机 App 画不了网页时。

状态是一个短字符串：home、groups、group:<id>、topic:<id>。
能看、能标看过、能删群；加群、改提示词这些设置仍在网页版里。
"""
import datetime
import time

from .defaults import BRAND, NAME
from .wire import RpcError

PAGE = "group-radar-lite"  # 手机 App
PANEL = "group-radar-panel"  # 桌面右侧栏
COPY_SINCE = 18  # 从这一版界面协议起，按钮才能把文字放进手机剪贴板
TABS = (("home", "速览"), ("groups", "群聊"))
LINE_MAX = 42  # 速览里一句话最多这么长
REST_SHOWN = 4  # 每个群先列几个，其余点进去看


def ago(at, now):
    s = now - at
    if not at:
        return "还没更新"
    if s < 60:
        return "刚刚"
    if s < 3600:
        return "%d 分钟前" % (s // 60)
    return "%d 小时前" % (s // 3600) if s < 86400 else clock(at)


def clock(at):
    d = datetime.datetime.fromtimestamp(at)
    return "%d月%d日 %02d:%02d" % (d.month, d.day, d.hour, d.minute)


def text(value, style="body"):
    return {"type": "text", "text": value, "style": style}


def section(title, items, footer=""):
    return {k: v for k, v in (("title", title), ("items", items), ("footer", footer)) if v}


def one_line(t):
    """这条现在怎样，一句话。老话题说新进展，新话题说结论。"""
    line = t["news"][-1]["text"] if t["news"] and not t["is_new"] else t["conclusion"]
    return line if len(line) <= LINE_MAX else line[:LINE_MAX - 1].rstrip("，。、；： ") + "…"


def named(t):
    return "%s %s" % (t["emoji"], t["title"])


def push(state, title):
    """打开下一页。在哪个页面里翻，由 render 统一写上。"""
    return {"id": "open", "push": {"state": state, "title": title}}


def said(messages, now):
    """原消息。手机上一行的标题会被截断，所以正文单独成段。"""
    out = []
    for m in messages:
        out += [text(" · ".join(x for x in (m["name"], ago(m["at"], now)) if x), "secondary"),
                text("消息已撤回或不在本机" if m["gone"] else m["text"][:600] or "（空）")]
    return out


def who_line(who):
    return " · ".join(x for x in (who["launcher"], who["model"] or "启动器默认模型", who["effort"]) if x)


def button(title, action, role=""):
    return {"type": "button", "title": title, "action": {"id": action}, **({"role": role} if role else {})}


class Lite:
    def __init__(self, api, page=PAGE):
        self.api = api
        self.page = page

    def render(self, params):
        name, _, arg = str(params.get("state") or "home").partition(":")
        draw = {"home": self.home, "groups": self.groups, "group": self.group, "topic": self.topic}.get(name, self.home)
        version, now = int(params.get("ui_version") or 1), time.time()
        try:
            view = draw(arg, version, now)
        except RpcError as e:
            view = {"sections": [section("", [{"type": "empty", "title": "看不了", "detail": e.message}])]}
        if name in dict(TABS) and not arg:
            view["tabs"] = {"name": "tab", "value": name, "items": [{"value": k, "title": v} for k, v in TABS], "action": {"id": "tab"}}
            view["refresh_after"] = 60
            view["title"] = BRAND
        view["state"] = str(params.get("state") or "home")
        view["no_cache"] = True  # 群聊内容不让客户端存到本地
        for s in view["sections"]:
            for item in s["items"]:
                if "push" in item.get("action", {}):
                    # 必须写明在自己这一页里翻：不写的话 App 会按入口页重开网页版；写成别的页，面板会把左边的对话顶掉
                    item["action"]["push"]["ui"] = self.page
        return view

    def action(self, params):
        name, _, arg = str(params.get("action") or "").partition(":")
        if name == "who":
            return {"open_url": "persona://settings/extensions/group-radar"}
        if name == "tab":
            wanted = str((params.get("values") or {}).get("tab") or "home")
            return {"view": self.render({**params, "state": wanted if wanted in dict(TABS) else "home"})}
        call = {"seen": ("mark_seen", {"topic": arg}), "seen_all": ("mark_seen", {}), "refresh": ("refresh", {"chat": arg}), "remove": ("remove_group", {"chat": arg})}.get(name)
        out, failed = {}, False
        if call:
            try:
                toast = self.api.action(*call).get("toast", "")
            except RpcError as e:
                toast, failed = e.message, True
            if toast:
                out["toast"] = toast
        if name in ("seen", "remove") and not failed:
            return {**out, "pop": True}
        return {**out, "view": self.render(params)}

    # 速览
    def home(self, _, version, now):
        d = self.api.query("digest", {})
        overview = self.api.query("overview", {})
        if not overview["groups"]:
            return {"sections": [section("", [{"type": "empty", "title": "还没有监控的群", "detail": "打开%s的主页面，从设置里添加。" % NAME, "icon": "chat"}])]}
        if not d["changes"]:
            latest = max(g["updated_at"] for g in overview["groups"])
            return {"sections": [section("", [{"type": "empty", "title": "没有新的要看", "detail": "上次整理是%s，有新的会自动出现。" % ago(latest, now) if latest else "第一次整理完就会出现，通常要一两分钟。", "icon": "check"}])]}
        rest = {}
        for t in d["changes"]:
            if not t["top"]:
                rest.setdefault(t["chat"], []).append(t)
        out = [section("🔥 重要", [self.row(t, t["chat_name"]) for t in d["changes"] if t["top"]])]
        for chat, ts in rest.items():
            more = len(ts) - REST_SHOWN
            out.append(section(ts[0]["chat_name"], [self.row(t, None) for t in ts[:REST_SHOWN]] + ([
                {"type": "row", "key": "more:" + chat, "title": "还有 %d 个" % more, "action": push("group:" + chat, ts[0]["chat_name"])}] if more > 0 else [])))
        out.append(section("", [button("都看完了", "seen_all")], "另有 %d 个闲聊，收在各群最下面" % d["folded"] if d["folded"] else ""))
        return {"sections": out}

    @staticmethod
    def row(t, where=""):
        """一行一个话题。where 是群名；给 None 就只留标题，连那句话也省掉。"""
        out = {"type": "row", "key": t["id"], "title": named(t), "action": push("topic:" + t["id"], t["title"])}
        if where is not None:
            out["subtitle"] = " · ".join(x for x in (where, one_line(t)) if x)
        if t["level"] == "must":
            out["badge"] = {"text": "必看", "tone": "danger"}
        elif t["hot"]:
            out["badge"] = {"text": "🔥 %d 人" % t["people_total"]}
        return out

    @staticmethod
    def link(url, title, version):
        if url.startswith("https://"):
            return {"type": "link", "title": title or url, "url": url}
        copy = {"action": {"id": "copy", "copy": {"text": url[:4096], "toast": "链接已复制"}}} if version >= COPY_SINCE else {}
        return {"type": "row", "title": title or url, "subtitle": url, "icon": "link", **copy}

    # 群和话题
    def groups(self, _, version, now):
        groups = self.api.query("overview", {})["groups"]
        rows = []
        for g in groups:
            state = "正在整理" if g["health"] == "running" else "排队中" if g["health"] == "queued" else "已暂停" if not g["enabled"] else "上次没成功" if g["error"] else ago(g["updated_at"], now)
            rows.append({"type": "row", "key": g["id"], "title": g["name"], "subtitle": "%d 个话题 · %s" % (g["topics"], state), "icon": "chat",
                         "action": push("group:" + g["id"], g["name"]), **({"badge": {"text": "%d 个新变化" % g["fresh"]}} if g["fresh"] else {})})
        return {"sections": [section("", rows or [{"type": "empty", "title": "还没有监控的群", "detail": "打开%s的主页面，从设置里添加。" % NAME, "icon": "chat"}]),
                             section("", [{"type": "row", "key": "who", "title": "谁来处理", "subtitle": who_line(self.api.store.who), "icon": "settings", "action": {"id": "who"}, **self.route_badge()}])]}

    def route_badge(self):
        who = self.api.query("settings", {})["who"]
        return {} if who["acp"] or who["confirmed"] else {"badge": {"text": "等你确认", "tone": "danger"}}

    def group(self, chat, version, now):
        d = self.api.query("topics", {"chat": chat})
        g = next(x for x in self.api.query("overview", {})["groups"] if x["id"] == chat)
        useful, noise = [t for t in d["topics"] if t["level"] != "noise"], [t for t in d["topics"] if t["level"] == "noise"]
        useful.sort(key=lambda t: (not t["unseen"], t["level"] != "must", -t["last_at"]))
        out = [section("", [text("上次刷新没成功。" + g["error"], "secondary")])] if g["error"] else []
        fresh, old = [t for t in useful if t["unseen"]], [t for t in useful if not t["unseen"]]
        if fresh:
            out.append(section("新的", [self.row(t) for t in fresh[:40]]))
        if old or not fresh:
            out.append(section("看过的" if fresh else "话题", [self.row(t) for t in old[:40]] or [{"type": "empty", "title": "最近没有值得看的话题"}]))
        if noise:
            out.append(section("闲聊", [self.row(t) for t in noise[:10]]))
        remove = button("删除这个群", "remove:" + chat, "destructive")
        remove["action"]["confirm"] = "删除「%s」？它的话题记录会清掉，不能恢复。飞书里的群不受影响。" % g["name"]
        return {"title": g["name"], "sections": out + [section("", [button("立即刷新", "refresh:" + chat), remove])]}

    def topic(self, topic, version, now):
        t = self.api.card(topic)
        facts = [{"value": t["chat_name"]}, {"value": "%d 条消息" % t["messages"]}, {"value": ago(t["last_at"], now)}]
        head = {"type": "header", "title": named(t), "facts": facts, **({"badges": [{"text": "必看", "tone": "danger"}]} if t["level"] == "must" else {})}
        out = [section("", [head, text(t["conclusion"] or "还没有结论"), *([text(t["matter"], "secondary")] if t["matter"] else [])])]
        if t["news"] and not t["is_new"]:
            out.append(section("新进展", [text(n["text"]) for n in reversed(t["news"][-5:])]))
        if t["points"]:
            out.append(section("要点", [text("· " + p) for p in t["points"]]))
        for w in t["watch"]:
            out.append(section("关注人 " + w["name"], [text(w["did"])] + [text("· " + p, "secondary") for p in w["points"] + w["resources"]]))
        if t["links"]:
            out.append(section("链接", [self.link(l["url"], l["title"], version) for l in t["links"]]))
        out.append(section("原消息", said(self.api.query("messages", {"topic": topic})["messages"][:20], now)))
        return {"title": t["title"], "sections": out + ([section("", [button("看过了", "seen:" + topic)])] if t["unseen"] else [])}
