"""页面用的查询和动作。查询只读；所有修改都走动作，并在这里校验输入。"""
import json
import math
import time

from . import defaults, parse, prompt
from .hub import EngineError
from .radar import watch_list
from .source import SourceError
from .wire import RpcError

TOPICS_MAX = 150
REPLY_BYTES = 440 * 1024  # 宿主限制单次查询 512 KiB
HEAT_HALF_LIFE = 6 * 3600
TOP_MIN, TOP_MAX = 3, 5  # 速览最上面放几条重要的
HOT = 80  # 热度到这个数就标 🔥
CROWD = 20  # 这么多人参与过的，哪怕只是闲聊也不折叠
PANEL_GONE_S = 150  # 右侧栏开着时每分钟会重画一次，这么久没画就当它关了


def _bad(message):
    return RpcError(message, "invalid_params")


def _str(params, name, limit, required=True):
    value = params.get(name)
    value = prompt.clean(value).strip() if isinstance(value, str) else ""
    if required and not value:
        raise _bad("缺少 %s" % name)
    if len(value) > limit:
        raise _bad("内容太长，最多 %d 个字" % limit)
    return value


def _risk(values, params):
    """间隔低于安全红线：页面给过红字警示、主人点了「知道风险」才收。"""
    if (values.get("interval_s") or defaults.SAFE_INTERVAL_S) < defaults.SAFE_INTERVAL_S and params.get("risk_ok") is not True:
        raise _bad("刷新间隔低于 %d 分钟，可能导致账号被风控甚至封号。确认要这样再保存" % (defaults.SAFE_INTERVAL_S // 60))


def _int(params, name, optional=False):
    value = params.get(name)
    if optional and value in (None, ""):
        return None
    try:
        value = int(value)
    except (TypeError, ValueError):
        raise _bad("请填写数字") from None
    low, high = defaults.LIMITS[name]
    if not low <= value <= high:
        if name == "interval_s":  # 页面上按分钟填
            raise _bad("刷新间隔请填 %d 到 %d 分钟" % (low // 60, high // 60))
        raise _bad("请填写 %d 到 %d 之间的数字" % (low, high))
    return value


def _people(value):
    if not isinstance(value, list) or len(value) > 50:
        raise _bad("关注人最多 50 个")
    out, seen = [], set()
    for p in value:
        if not isinstance(p, dict):
            raise _bad("关注人格式不对")
        name, person = _str(p, "name", 60), _str(p, "id", 64, False)
        aliases = [a for a in (_str({"a": x}, "a", 60, False) for x in (p.get("aliases") or [])[:5]) if a]
        if (person or name) not in seen:
            seen.add(person or name)
            out.append({"id": person, "name": name, "aliases": aliases})
    return out


def heat(items, now):
    """热度 0-100：近期消息按 6 小时半衰期累加，参与人越多越热。只用本地数据算，不听模型的。"""
    weight = sum(0.5 ** (max(0, now - i["at"]) / HEAT_HALF_LIFE) for i in items)
    people = len({i["sender"] for i in items if now - i["at"] < 4 * HEAT_HALF_LIFE})
    return round(100 * (1 - math.exp(-(weight + 0.8 * people * min(1, weight)) / 14)))


def _unseen(chat, topic):
    return topic["news_at"] > max(chat["seen_at"], topic["seen_at"])


def level(topic, notes, crowded=()):
    """关注人出现过的、很多人参与的话题不折叠，哪怕模型觉得是闲聊。"""
    return "useful" if topic["value"] == "noise" and (topic["id"] in notes or topic["id"] in crowded) else topic["value"]


def _rank(changes):
    """速览的顺序。返回 (排好的, 前几条算重要)：必看的在前，其次是关注人参与的，再按热度；没那么多重要的，也至少放 3 条。"""
    ranked = sorted(changes, key=lambda c: (c["level"] != "must", not c["watch"], -c["heat"], -c["people_total"]))
    sure = sum(c["level"] == "must" or bool(c["watch"]) or c["hot"] for c in ranked)
    return ranked, min(TOP_MAX, max(TOP_MIN, sure))


def _fit(cards):
    """按宿主的单次返回上限截断。"""
    out, size = [], 0
    for card in cards:
        size += len(json.dumps(card, ensure_ascii=False).encode())
        if size > REPLY_BYTES:
            break
        out.append(card)
    return out


class Api:
    def __init__(self, store, source, radar):
        self.store = store
        self.source = source
        self.radar = radar
        self.queries = {n: getattr(self, "q_" + n) for n in (
            "overview", "digest", "topics", "messages", "settings", "search_chats", "search_people", "group", "machines")}
        self.actions = {n: getattr(self, "a_" + n) for n in (
            "refresh", "mark_seen", "toggle_group", "add_group", "remove_group", "save_group", "reset_session",
            "bind_session", "save_settings", "save_prompt", "reset_prompt", "save_watch", "save_tag", "delete_tag", "move_tag", "confirm_route")}
        self._panel = -PANEL_GONE_S

    def panel_drawn(self):
        """右侧栏画了一次。刚打开时告诉主页面，让它把大按钮收起来。"""
        opened = not self.panel_open()
        self._panel = time.monotonic()
        if opened:
            self.radar.changed()

    def panel_open(self):
        return time.monotonic() - self._panel < PANEL_GONE_S

    def query(self, name, params):
        if name not in self.queries:
            raise RpcError("unknown query", "unknown_method")
        return self._guard(self.queries[name], params)

    def action(self, name, params):
        if name not in self.actions:
            raise RpcError("unknown action", "unknown_method")
        out = self._guard(self.actions[name], params)
        self.radar.changed()
        return out

    @staticmethod
    def _guard(fn, params):
        try:
            return fn(params if isinstance(params, dict) else {})
        except (SourceError, EngineError) as e:
            raise RpcError(str(e), "unavailable") from None

    def _chat(self, params):
        chat = self.store.chat(_str(params, "chat", 64))
        if chat is None:
            raise RpcError("这个群不在监控列表里", "not_found")
        return chat

    def _since(self, settings):
        return time.time() - settings["active_hours"] * 3600

    # 查询
    def q_overview(self, _):
        settings = self.store.settings()
        since, now, groups = self._since(settings), time.time(), []
        for c in self.store.chats():
            topics = self.store.topics(c["id"], since)
            notes, crowded = self.store.notes(c["id"]), self.store.crowded(c["id"], CROWD)
            active = {t["id"] for t in topics}
            session = self.store.session(c["id"])
            groups.append({
                "id": c["id"], "name": c["name"], "enabled": bool(c["enabled"]), "topics": len(topics),
                "fresh": sum(_unseen(c, t) and level(t, notes, crowded) != "noise" for t in topics),
                "hits": sum(t in active for t in notes), "seen_at": c["seen_at"], "updated_at": c["updated_at"], "checked_at": c["checked_at"],
                "next_at": self.radar.due_at(c, settings), "error": c["error"], "last_ms": c["last_ms"],
                "health": self._health(c, session), "session": self._session(c, session, settings)})
        return {"now": now, "groups": groups, "tags": [{k: t[k] for k in ("id", "name", "color")} for t in self.store.tags()],
                "active_hours": settings["active_hours"], "fast": sum((c["interval_s"] or settings["interval_s"]) < defaults.SAFE_INTERVAL_S for c in self.store.chats() if c["enabled"]), "ready": self.radar.engine is not None, "panel": self.panel_open()}

    def _health(self, chat, session):
        if self.radar.running(chat["id"]):
            return "queued" if self.radar.queued(chat["id"]) else "running"
        if not chat["enabled"]:
            return "paused"
        if chat["error"]:
            return "error" if chat["fails"] >= 2 else "warn"
        return "ok" if session else "idle"

    @staticmethod
    def _session(chat, s, settings):
        if s is None:
            return None
        return {"id": s["session"], "machine": s["machine"], "model": s["model"], "launcher": s["launcher"], "effort": s["effort"], "bound_by": s["bound_by"], "turns": s["turns"],
                "chars": s["chars"], "roll_turns": chat["roll_turns"] or settings["roll_turns"],
                "roll_chars": chat["roll_chars"] or settings["roll_chars"], "created_at": s["created_at"], "used_at": s["used_at"]}

    def _cards(self, chat, topics, now):
        """话题卡片。news 只带上次看过之后的进展，看过的不再重复。"""
        topics = topics[:TOPICS_MAX]
        notes, items, news = self.store.notes(chat["id"]), self.store.items(t["id"] for t in topics), self.store.news(chat["id"])
        crowded = self.store.crowded(chat["id"], CROWD)
        for t in topics:
            mine, seen, people = items.get(t["id"], []), max(chat["seen_at"], t["seen_at"]), {}
            for i in mine:
                people.setdefault(i["sender"], [i["name"] or "未知", 0])[1] += 1
            warmth = heat(mine, now)
            yield {
                "id": t["id"], "key": t["key"], "emoji": t["emoji"] or parse.NO_EMOJI, "title": t["title"], "conclusion": t["conclusion"], "points": t["points"],
                "links": t["links"], "tags": t["tags"], "messages": len(mine), "heat": warmth, "hot": warmth >= HOT,
                "people": [{"name": n, "count": k} for n, k in sorted(people.values(), key=lambda p: -p[1])[:12]], "people_total": len(people),
                "first_at": t["first_at"], "last_at": t["last_at"], "news_at": t["news_at"],
                "level": level(t, notes, crowded), "matter": t["matter"], "unseen": _unseen(chat, t), "is_new": t["created_at"] > seen,
                "news": [n for n in news.get(t["id"], ()) if n["at"] > seen],
                "watch": [{"name": n["name"], "did": n["did"], "points": n["points"], "resources": n["resources"], "auto": bool(n["auto"])}
                          for n in notes.get(t["id"], ())]}

    def card(self, topic):
        """一个话题的完整卡片，带群名。"""
        row = self.store.topic(topic)
        if row is None:
            raise RpcError("话题不存在", "not_found")
        chat = self.store.chat(row["chat"])
        return {**next(self._cards(chat, [row], time.time())), "chat": chat["id"], "chat_name": chat["name"]}

    def q_topics(self, params):
        chat, settings, now = self._chat(params), self.store.settings(), time.time()
        if isinstance(params.get("since"), (int, float)):
            # 点开群的同时就标了已看；页面带上点开之前的时间，这次仍能看出哪些是新的。
            chat = {**chat, "seen_at": min(chat["seen_at"], params["since"])}
        return {"chat": chat["id"], "topics": _fit(self._cards(chat, self.store.topics(chat["id"], self._since(settings)), now)), "now": now}

    def q_digest(self, _):
        """速览：上次看过之后真正有新信息的话题。top 的是重要的，各群混排放最上面；其余跟着各自的群走。闲聊不列，只报个数。"""
        settings, now, changes, folded = self.store.settings(), time.time(), [], 0
        chats = self.store.chats()
        for chat in chats:
            for card in self._cards(chat, [t for t in self.store.topics(chat["id"], self._since(settings)) if _unseen(chat, t)], now):
                if card["level"] == "noise":
                    folded += 1
                else:
                    changes.append({**card, "chat": chat["id"], "chat_name": chat["name"]})
        ranked, n = _rank(changes)
        order = {c["id"]: i for i, c in enumerate(chats)}
        rest = sorted(ranked[n:], key=lambda c: order[c["chat"]])  # 群的先后和群列表一致，群里仍按重要程度
        return {"now": now, "changes": _fit({**c, "top": i < n} for i, c in enumerate(ranked[:n] + rest)), "folded": folded}

    def q_messages(self, params):
        """话题的原始消息。正文每次现读 larkx.db，已撤回的不再显示。"""
        topic = self.store.topic(_str(params, "topic", 64))
        if topic is None:
            raise RpcError("话题不存在", "not_found")
        try:
            offset = max(0, int(params.get("offset") or 0))
        except (TypeError, ValueError):
            offset = 0
        items = self.store.topic_messages(topic["id"], 30, offset)
        found = self.source.by_ids(i["message"] for i in items)
        out = []
        for i in items:
            m = found.get(i["message"])
            gone = m is None or m["hidden"]
            out.append({"id": i["message"], "name": i["name"] or "未知", "at": i["at"], "gone": gone, "text": "" if gone else m["text"][:2000]})
        return {"messages": out, "total": self.store.topic_size(topic["id"]), "offset": offset}

    def q_settings(self, _):
        s = self.store.settings()
        return {"settings": {k: s[k] for k in ("interval_s", "roll_turns", "roll_chars", "active_hours", "watch")},
                "prompts": {k: {"text": s[k], "max": limit, "is_default": s[k] == defaults.SETTINGS[k]} for k, limit in defaults.PROMPTS.items()},
                "who": {**self.store.who, "is_default": self.store.who == defaults.who({}), "acp": self.store.who["launcher"] == defaults.ACP, "confirmed": s["route_ok"] == self.store.who["launcher"], "where": defaults.WHO_WHERE}, "colors": list(defaults.COLORS),
                "limits": defaults.LIMITS, "safe_interval_s": defaults.SAFE_INTERVAL_S, "rule_max": defaults.RULE_MAX, "tags": self.store.tags(),
                "groups": [{"id": c["id"], "name": c["name"], "prompt_extra": c["prompt_extra"]} for c in self.store.chats()]}

    def q_group(self, params):
        chat = self._chat(params)
        settings = self.store.settings()
        return {"id": chat["id"], "name": chat["name"], "interval_s": chat["interval_s"], "safe_interval_s": defaults.SAFE_INTERVAL_S, "roll_turns": chat["roll_turns"], "roll_chars": chat["roll_chars"],
                "prompt_extra": chat["prompt_extra"], "watch_mode": chat["watch_mode"], "watch": chat["watch"],
                "effective_watch": [p["name"] for p in watch_list(settings, chat).values()],
                "session": self._session(chat, self.store.session(chat["id"]), settings),
                "history": [{k: s[k] for k in ("session", "model", "bound_by", "active", "turns", "chars", "created_at", "retired_at", "retired_why")}
                            for s in self.store.session_history(chat["id"])],
                "runs": [{k: r[k] for k in ("at", "ms", "messages", "topics", "calls", "status", "note")} for r in self.store.runs(chat["id"])]}

    def q_search_chats(self, params):
        have = {c["id"] for c in self.store.chats()}
        return {"chats": [{**c, "added": c["id"] in have} for c in self.source.search_chats(_str(params, "text", 80, False))]}

    def q_search_people(self, params):
        text, chat = _str(params, "text", 60, False), _str(params, "chat", 64, False)
        people = [p for p in self.source.speakers(chat) if text.lower() in p["name"].lower()][:20] if chat else []
        if text and len(people) < 8:
            have = {p["id"] for p in people}
            people += [p for p in self.source.search_people(text) if p["id"] not in have]
        return {"people": people[:20]}

    def q_machines(self, _):
        return {"machines": self.radar.engine.machines() if self.radar.engine else []}

    # 动作
    def a_refresh(self, params):
        chat = self._chat(params)
        if self.radar.running(chat["id"]):
            return {"toast": "已经在排队或整理了，稍等"}
        wait = self.radar.too_soon(chat["id"])
        if wait:
            return {"toast": "刚整理过，%d 秒后可以再刷新" % wait}
        self.store.update_chat(chat["id"], retry_at=0)
        return {"toast": "已开始刷新" if self.radar.submit(chat["id"]) else "正在刷新，稍等"}

    def a_mark_seen(self, params):
        """标为看过：一个话题、一个群，或全部。before 是页面取数的时间，避免把刚到、还没显示的也算看过。"""
        try:
            at = min(time.time(), float(params.get("before") or time.time()))
        except (TypeError, ValueError):
            raise _bad("时间格式不对") from None
        if params.get("topic"):
            self.store.mark_seen(at, topic=_str(params, "topic", 64))
        elif params.get("chat"):
            self.store.mark_seen(at, chat=self._chat(params)["id"])
        else:
            self.store.mark_seen(at)
        return {}

    def a_toggle_group(self, params):
        chat = self._chat(params)
        self.store.update_chat(chat["id"], enabled=0 if chat["enabled"] else 1)
        return {"toast": "已暂停监控" if chat["enabled"] else "已恢复监控"}

    def a_add_group(self, params):
        chat = self.source.chat(_str(params, "chat", 64))
        if chat is None or chat["kind"] != "group":
            raise RpcError("飞书消息库里没有这个群", "not_found")
        s = self.store.settings()
        since = time.time() - s["backfill_hours"] * 3600
        cursor = self.source.initial_cursor(chat["id"], s["backfill_messages"], since)
        added = self.store.add_chat(chat["id"], prompt.clean(chat["name"]) or "未命名群", cursor, since)
        return {"toast": "已添加，马上开始第一次整理" if added else "这个群已经在列表里"}

    def a_remove_group(self, params):
        chat = self._chat(params)
        if self.radar.running(chat["id"]):
            raise _bad("这个群正在刷新，稍后再删")
        self.store.remove_chat(chat["id"])
        return {"toast": "已删除，话题记录也清掉了"}

    def a_save_group(self, params):
        chat, values = self._chat(params), {}
        for name in ("interval_s", "roll_turns", "roll_chars"):
            if name in params:
                values[name] = _int(params, name, True)
        _risk(values, params)
        if "prompt_extra" in params:
            values["prompt_extra"] = _str(params, "prompt_extra", 1000, False)
        if "watch_mode" in params:
            if params["watch_mode"] not in ("inherit", "extend", "override"):
                raise _bad("关注人范围不对")
            values["watch_mode"] = params["watch_mode"]
        if "watch" in params:
            values["watch"] = _people(params["watch"])
        if values:
            self.store.update_chat(chat["id"], **values)
        return {"toast": "已保存，下次刷新生效"}

    def a_reset_session(self, params):
        chat = self._chat(params)
        if self.radar.running(chat["id"]):
            raise _bad("这个群正在刷新，稍后再重置")
        with self.store.tx():
            self.store.retire_session(chat["id"], "手动重置")
            self.store.update_chat(chat["id"], pending="", error="", fails=0, faults=0, retry_at=0)
        return {"toast": "已重置。有新消息时会新建会话，并带上现有话题"}

    def a_bind_session(self, params):
        chat, machine, session = self._chat(params), _str(params, "machine", 128), _str(params, "session", 128)
        if self.radar.running(chat["id"]):
            raise _bad("这个群正在刷新，稍后再换绑")
        if self.radar.engine is None:
            raise _bad("还没有拿到 Persona 的会话权限")
        owner = self.store.session_owner(machine, session)
        if owner and owner != chat["id"]:
            raise _bad("这个会话已经绑给另一个群，一个会话只能服务一个群")
        info = self.radar.engine.inspect(machine, session)
        with self.store.tx():
            self.store.bind_session(chat["id"], machine, session, info, "manual", "手动换绑")
            self.store.update_chat(chat["id"], pending="", error="", fails=0, faults=0, retry_at=0)
        return {"toast": "已绑定，下次刷新会把规则和现有话题发给它"}

    def a_save_settings(self, params):
        values = {n: _int(params, n) for n in ("interval_s", "roll_turns", "roll_chars", "active_hours") if n in params}
        _risk(values, params)
        self.store.save_settings(values)
        return {"toast": "已保存，下次刷新生效"}

    def a_confirm_route(self, params):
        """主人确认：现在选的这个启动器走的是公司允许的渠道。换成别的启动器要重新确认。"""
        launcher = _str(params, "launcher", 64)
        if launcher != self.store.who["launcher"]:
            raise _bad("启动器已经换了，请刷新后再确认")
        self.store.save_settings({"route_ok": launcher})
        for c in self.store.chats():
            if c["error"]:
                self.store.update_chat(c["id"], error="", fails=0, retry_at=0)
        return {"toast": "已确认，下次有新消息时开始用"}

    @staticmethod
    def _prompt_name(params):
        if params.get("name") not in list(defaults.PROMPTS):
            raise _bad("没有这个提示词")
        return params["name"]

    def a_save_prompt(self, params):
        name = self._prompt_name(params)
        self.store.save_settings({name: _str(params, "text", defaults.PROMPTS[name])})
        return {"toast": "已保存，下次刷新生效"}

    def a_reset_prompt(self, params):
        self.store.reset_setting(self._prompt_name(params))
        return {"toast": "已恢复默认"}

    def a_save_watch(self, params):
        self.store.save_settings({"watch": _people(params.get("watch"))})
        return {"toast": "关注人已保存，下次刷新生效"}

    def a_save_tag(self, params):
        color = params.get("color")
        if color not in defaults.COLORS:
            raise _bad("颜色不在可选范围里")
        tag, name = _str(params, "id", 64, False), _str(params, "name", 20)
        tags = self.store.tags()
        if any(t["name"] == name and t["id"] != tag for t in tags):
            raise _bad("已经有同名标签")
        if not tag and len(tags) >= 20:
            raise _bad("标签最多 20 个")
        if not self.store.save_tag(tag, name, color, _str(params, "rule", defaults.RULE_MAX, False)):
            raise RpcError("标签不存在", "not_found")
        return {"toast": "标签已保存，下次刷新生效"}

    def a_delete_tag(self, params):
        self.store.delete_tag(_str(params, "id", 64))
        return {"toast": "标签已删除"}

    def a_move_tag(self, params):
        self.store.move_tag(_str(params, "id", 64), -1 if params.get("step") in (-1, "-1") else 1)
        return {}
