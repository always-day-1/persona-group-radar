"""调度与单群处理流程。

硬约束：先在本地只读比对水位，群里没有可分析的新消息时，一次会话接口都不调用。
"""
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import defaults, parse, prompt
from .hub import EngineError
from .source import SourceError
from .talk import KEEP_PENDING, ROLL_AFTER_FAULTS, Talk, after_failure

FETCH_LIMIT = 400
FETCH_PAGES = 20
TICK_SECONDS = 5
WORKERS = 1  # 安全红线：各群和手动刷新排一条队，一次只跑一个，不提供调高的选项


def watch_list(settings, chat):
    """某群生效的关注人：inherit 用全局，extend 在全局上追加，override 只用本群的。"""
    own = chat["watch"]
    people = own if chat["watch_mode"] == "override" else settings["watch"] + (own if chat["watch_mode"] == "extend" else [])
    out, seen = {}, set()
    for p in people:
        key = p.get("id") or p["name"]
        if key not in seen:
            seen.add(key)
            out["p%d" % (len(out) + 1)] = {**p, "key": key}
    return out


def match_person(people, message):
    for ref, p in people.items():
        if p.get("id"):
            if p["id"] == message["sender"]:
                return ref
        elif message["name"] in (p["name"], *p.get("aliases", ())):
            return ref
    return ""


class Radar:
    def __init__(self, store, source, engine, data_dir, log=lambda line: None, changed=lambda: None, now=time.time):
        self.store = store
        self.source = source
        self.engine = engine
        self.log = log
        self.changed = changed
        self.now = now
        self._pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="radar")
        self.talk = Talk(store, engine, data_dir, now)
        self._lock = threading.Lock()
        self._running = {}  # 排队中的也在里面，所以每个群最多排一个
        self._active = None
        self._stop = threading.Event()
        self._thread = None

    # 调度
    def start(self):
        self._thread = threading.Thread(target=self._loop, name="radar-tick", daemon=True)
        self._thread.start()

    def _loop(self):
        while not self._stop.wait(TICK_SECONDS):
            try:
                self.tick()
            except Exception as e:
                self.log("tick failed: %s" % type(e).__name__)

    def close(self):
        self._stop.set()
        if self.engine is not None:
            self.engine.stop()
        self._pool.shutdown(wait=True, cancel_futures=True)

    def running(self, chat):
        with self._lock:
            return chat in self._running

    def queued(self, chat):
        with self._lock:
            return chat in self._running and self._active != chat

    def too_soon(self, key):
        """离上次真正调用模型结束还不到最短间隔，还差几秒。"""
        run = next(iter(self.store.runs(key, 1)), None)
        return max(0, int(run["at"] + run["ms"] / 1000 + defaults.MANUAL_GAP_S - self.now())) if run and run["calls"] else 0

    def due_at(self, chat, settings):
        return max(chat["checked_at"] + (chat["interval_s"] or settings["interval_s"]), chat["retry_at"])

    def tick(self):
        """返回这次真正交给会话处理的群。"""
        settings, now = self.store.settings(), self.now()
        due = [c for c in self.store.chats() if c["enabled"] and now >= self.due_at(c, settings) and not self.running(c["id"])]
        if not due:
            return []
        try:
            head = self.source.head()
        except SourceError as e:
            for c in due:
                self.store.update_chat(c["id"], checked_at=now, error=str(e))
            return []
        started = []
        for c in due:
            if not c["pending"] and head <= c["cursor"]:
                self.store.update_chat(c["id"], checked_at=now)
            elif self.submit(c["id"], head):
                started.append(c["id"])
        return started

    def submit(self, chat, head=None):
        with self._lock:
            if chat in self._running or self._stop.is_set():
                return False
            self._running[chat] = self.now()
        try:
            self._pool.submit(self._guarded, chat, head)
        except RuntimeError:
            with self._lock:
                self._running.pop(chat, None)
            return False
        return True

    def _guarded(self, chat, head):
        with self._lock:
            self._active = chat
        try:
            self.refresh(chat, head)
        except Exception as e:  # 单群出错不影响其他群，也不改动已有看板
            self.log("refresh failed: %s" % type(e).__name__)
            self._failed(chat, EngineError("bad_turn", "处理时出错（%s），会自动重试。" % type(e).__name__), self.now(), 0, 0)
        finally:
            with self._lock:
                self._running.pop(chat, None)
                self._active = None
            self.changed()

    # 单群处理
    def refresh(self, chat_id, head=None):
        """处理一批新消息。返回 'idle'（零调用）、'ok' 或 'error'。"""
        chat, settings, started = self.store.chat(chat_id), self.store.settings(), self.now()
        if chat is None:
            return "idle"
        clock, calls = time.monotonic(), [0]
        try:
            batch = self._batch(chat, settings, head)
        except SourceError as e:
            self.store.update_chat(chat_id, checked_at=started, error=str(e))
            return "error"
        if not batch["messages"]:
            self.store.update_chat(chat_id, checked_at=started, cursor=max(chat["cursor"], batch["cursor"]), pending="", error="", fails=0, faults=0, retry_at=0)
            return "idle"
        self.changed()
        try:
            count = self._analyse(chat, settings, batch, calls)
        except EngineError as e:
            self._failed(chat_id, e, started, len(batch["messages"]), calls[0], clock)
            return "error"
        except SourceError as e:  # 消息库一时读不到，不是会话的错，这批留着下次继续
            self._failed(chat_id, EngineError("offline", str(e)), started, len(batch["messages"]), calls[0], clock)
            return "error"
        ms = int((time.monotonic() - clock) * 1000)
        self.store.update_chat(chat_id, last_ms=ms)
        session = self.store.session(chat_id)
        self.store.add_run(chat_id, started, ms, len(batch["messages"]), count, calls[0], "ok", batch["note"], session["session"] if session else "")
        return "ok"

    def _batch(self, chat, settings, head):
        """取出下一批可分析的消息。上次没收尾的批次优先，保证请求 ID 不变、不重复投喂。"""
        if chat["pending"]:
            pending = json.loads(chat["pending"])
            if chat["faults"] >= ROLL_AFTER_FAULTS:  # 旧会话已判定不可用：同一批消息换新 ID，交给新会话
                pending = {**pending, "request_id": str(uuid.uuid4()), "sent_to": ""}
            found = self.source.by_ids(pending["ids"])
            messages = [found[i] for i in pending["ids"] if i in found and self._usable(found[i], 0)]
            return {**pending, "messages": messages, "resumed": True}
        head = self.source.head() if head is None else head
        # 历史导入也会产生新的 seq；早于活跃窗口的旧消息只推进水位，不拿去分析。
        floor = max(chat["since"], self.now() - settings["active_hours"] * 3600)
        messages, chars, cursor, note, full = [], 0, chat["cursor"], "", False
        for _ in range(FETCH_PAGES):
            raw = self.source.new_messages(chat["id"], cursor, FETCH_LIMIT, head)
            known = self.store.known(m["id"] for m in raw)
            for m in raw:
                if self._usable(m, floor) and m["id"] not in known:
                    size = min(len(m["text"]), defaults.MESSAGE_CHARS)
                    if messages and (len(messages) >= defaults.BATCH_MESSAGES or chars + size > defaults.BATCH_CHARS):
                        note, full = "消息较多，剩余的下一轮继续", True
                        break
                    messages.append(m)
                    chars += size
                cursor = m["seq"]
            if len(raw) < FETCH_LIMIT and not full:
                cursor = max(cursor, head)  # 本群已读到库头，水位跟上，下次扫描区间就不会越拉越大
                break
            if messages:
                break
        messages.sort(key=lambda m: (m["at"], m["position"]))
        return {"request_id": str(uuid.uuid4()), "ids": [m["id"] for m in messages], "cursor": cursor, "note": note,
                "messages": messages, "resumed": False}

    @staticmethod
    def _usable(m, floor):
        return not m["hidden"] and m["type"] != "SYSTEM" and bool(m["text"].strip()) and m["at"] >= floor

    def _analyse(self, chat, settings, batch, calls):
        chat_id, request_id = chat["id"], batch["request_id"]
        people, tags = watch_list(settings, chat), self.store.tags()
        blank = [m["sender"] for m in batch["messages"] if not m["name"]]
        names = self.source.names(blank) if blank else {}
        refs = {}
        for i, m in enumerate(batch["messages"]):
            m = {**m, "name": m["name"] or names.get(m["sender"], "")}
            refs["m%d" % (i + 1)] = {**m, "person": match_person(people, m)}
        now = self.now()
        topics = self.store.topics(chat_id, now - settings["active_hours"] * 3600)
        state = {"topics": topics, "notes": self.store.notes(chat_id), "now": now}
        hints = self._hints(refs, topics)
        rule_text = prompt.rules(settings, chat, tags, people)
        keys = {t["key"] for t in topics}
        known_links = {l["url"] for t in topics for l in t["links"]}
        tag_ids = {ref: t["id"] for ref, t in prompt.tag_refs(tags).items()}

        def compose(opening, resend):
            if opening:
                return prompt.opening(rule_text, chat["name"], state, request_id, refs, hints)
            return prompt.delta(rule_text if resend else "", state, request_id, refs, hints)

        def save(**values):
            if "pending" in values:
                values["pending"] = json.dumps(values["pending"])
            self.store.update_chat(chat_id, **values)

        def gaps(result):
            missing = "、".join("%s 在话题 %s" % (p, k) for k, p in result["missing_watch"])
            return "关注人发了言但没有写 watch：" + missing if missing else ""

        result = self.talk.ask(
            chat_id, defaults.NAME + " · " + prompt.clean(chat["name"])[:20], settings,
            (chat["roll_turns"] or settings["roll_turns"], chat["roll_chars"] or settings["roll_chars"]), chat["faults"],
            {**{k: batch[k] for k in ("request_id", "ids", "cursor", "note")}, "sent_to": batch.get("sent_to", "")}, rule_text, compose,
            lambda data: parse.validate(data, refs, keys, tag_ids, people, known_links), save, calls, gaps)
        self._fill_missing(result, refs)
        return self.store.apply(chat_id, result, refs, people, batch["cursor"], self.now())

    @staticmethod
    def _fill_missing(result, refs):
        """会话两次都没写关注人动态时，用发言条数兜底并标明不是 AI 总结，不让关注人漏掉。"""
        by_key = {t["key"]: t for t in result["topics"]}
        for key, person in result["missing_watch"]:
            t = by_key[key]
            said = [refs[r] for r in t["messages"] if refs[r].get("person") == person]
            links = list(dict.fromkeys(u for m in said for u in parse.urls(m["text"])))
            t["watch"].setdefault(person, {"did": "本轮发言 %d 条，AI 没给出总结，可展开原消息查看。" % len(said), "points": [], "resources": links[:4], "auto": True})

    def _hints(self, refs, topics):
        """把飞书的回复关系翻译成批内编号或已有话题编号，帮会话归对话题。"""
        by_id = {m["id"]: ref for ref, m in refs.items()}
        parents = {p for m in refs.values() for p in (m["parent"], m["root"]) if p and p not in by_id}
        known, keys = self.store.known(parents), {t["id"]: t["key"] for t in topics}
        out = {}
        for ref, m in refs.items():
            for p in (m["parent"], m["root"]):
                hint = by_id.get(p) or keys.get(known.get(p))
                if hint and hint != ref:
                    out[ref] = hint
                    break
        return out

    def _failed(self, chat_id, e, started, messages, calls, clock=None):
        chat = self.store.chat(chat_id)
        if chat is None:
            return
        values = {"checked_at": started, **after_failure(chat, e, self.now())}
        if e.kind not in KEEP_PENDING:
            values["pending"] = ""
        with self.store.tx():
            if e.kind in ("gone", "blocked"):
                self.store.retire_session(chat_id, "会话已不存在" if e.kind == "gone" else "想用工具，已停用")
            self.store.update_chat(chat_id, **values)
            session = self.store.session(chat_id)
            ms = int((time.monotonic() - clock) * 1000) if clock else 0
            self.store.add_run(chat_id, started, ms, messages, 0, calls, "error", e.message, session["session"] if session else "")
        self.log("refresh error kind=%s fails=%d" % (e.kind, values["fails"]))
