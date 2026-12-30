"""测试用的假消息库和假 Hub。全部是虚构数据。"""
import functools
import json
import os
import pathlib
import re
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from group_radar.api import Api  # noqa: E402
from group_radar.hub import HostEngine, HubClient  # noqa: E402
from group_radar.radar import Radar  # noqa: E402
from group_radar.source import LarkSource  # noqa: E402
from group_radar.store import Store  # noqa: E402

# 与 larkx 0.13.0 的线上表结构一致（只取本插件会读的三张表）。
LARKX_SCHEMA = """
CREATE TABLE chats (
  id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'group', last_at REAL NOT NULL DEFAULT 0, mute TEXT NOT NULL DEFAULT 'unknown', checked_at REAL NOT NULL DEFAULT 0, bot INTEGER NOT NULL DEFAULT 0, topic INTEGER NOT NULL DEFAULT 0, collapsed INTEGER NOT NULL DEFAULT 0, done INTEGER NOT NULL DEFAULT 0, unread INTEGER NOT NULL DEFAULT 0, read_position INTEGER NOT NULL DEFAULT 0, last_position INTEGER NOT NULL DEFAULT 0, estimate INTEGER NOT NULL DEFAULT 0);
CREATE TABLE messages (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, chat TEXT NOT NULL, position INTEGER NOT NULL DEFAULT 0,
  sender TEXT NOT NULL DEFAULT '', sender_name TEXT NOT NULL DEFAULT '', mine INTEGER NOT NULL DEFAULT 0,
  type TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', at REAL NOT NULL DEFAULT 0,
  root TEXT NOT NULL DEFAULT '', parent TEXT NOT NULL DEFAULT '', at_me INTEGER NOT NULL DEFAULT 0,
  media TEXT NOT NULL DEFAULT '[]', mentions TEXT NOT NULL DEFAULT '[]', markdown TEXT NOT NULL DEFAULT '', in_topic INTEGER NOT NULL DEFAULT 0, history_only INTEGER NOT NULL DEFAULT 0, at_all INTEGER NOT NULL DEFAULT 0, sender_type TEXT NOT NULL DEFAULT '', recalled INTEGER NOT NULL DEFAULT 0, deleted INTEGER NOT NULL DEFAULT 0);
CREATE TABLE names (id TEXT PRIMARY KEY, name TEXT NOT NULL);
CREATE INDEX messages_chat ON messages (chat, position);
CREATE INDEX messages_topic ON messages (chat, root) WHERE root NOT IN ('', '0');
"""


class FakeLark:
    def __init__(self, path):
        self.path = path
        self.count = 0
        db = sqlite3.connect(path)
        db.executescript(LARKX_SCHEMA)
        db.close()

    def write(self, sql, args=()):
        db = sqlite3.connect(self.path)
        with db:
            db.execute(sql, args)
        db.close()

    def chat(self, chat, name, kind="group"):
        self.write("INSERT INTO chats (id, name, kind, last_at) VALUES (?,?,?,?)", (chat, name, kind, time.time()))

    def say(self, chat, sender, text, at=None, position=None, type="TEXT", root="", parent="", id=None, name=None, recalled=0, mine=0, at_me=0):
        self.count += 1
        id = id or "msg%06d" % self.count
        self.write("INSERT INTO messages (id, chat, position, sender, sender_name, type, text, at, root, parent, recalled, mine, at_me) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (id, chat, self.count if position is None else position, "u_" + sender, sender if name is None else name, type, text,
                    time.time() if at is None else at, root, parent, recalled, mine, at_me))
        return id


def parse_request(text):
    """从发给会话的文本里还原 request_id 和消息行，供假模型作答。"""
    ids = re.findall(r"request_id: ([0-9a-f-]{36})", text)
    messages = []
    for line in text.splitlines():
        if line.startswith('{"id": "m') or line.startswith('{"id":"m'):
            messages.append(json.loads(line))
    return ids[-1] if ids else "", messages


def one_topic(text, key="new-1", **extra):
    """假模型的默认行为：所有消息归入一个话题。"""
    rid, messages = parse_request(text)
    topic = {"key": key, "title": "测试话题", "conclusion": "还没定论", "points": ["要点"], "links": [], "tags": [],
             "messages": [m["id"] for m in messages], "watch": []}
    topic.update(extra)
    return json.dumps({"request_id": rid, "topics": [topic], "ignored": []}, ensure_ascii=False)


SCHEMAS = os.environ.get("PERSONA_SCHEMA_DIR")


@functools.lru_cache(None)
def _validator(name, definition):
    import jsonschema
    import referencing
    docs = {p.name: json.loads(p.read_text(encoding="utf-8")) for p in pathlib.Path(SCHEMAS).glob("*.schema.json")}
    registry = referencing.Registry().with_resources(
        [(uri, referencing.Resource(contents=d, specification=referencing.jsonschema.DRAFT202012)) for n, d in docs.items() for uri in {n, d.get("$id", n)}])
    return jsonschema.Draft202012Validator({"$ref": "%s#/$defs/%s" % (docs[name].get("$id", name), definition)}, registry=registry)


def validate(name, definition, value):
    """用宿主官方的 JSON Schema 校验。"""
    _validator(name, definition).validate(value)


def validate_view(view):
    """简版页的每个视图。没有设置 PERSONA_SCHEMA_DIR 时跳过。"""
    if SCHEMAS:
        validate("view.schema.json", "View", view)


class FakeHub:
    """按 docs/protocol/protocol.md 的契约实现插件用到的那几条路由。"""

    def __init__(self):
        self.calls = []        # (method, path)
        self.starts = []       # 创建会话的请求体
        self.sends = []        # (session, text)
        self.sessions = {}     # sid -> {"items": [...], "row": {...}}
        self.receipts = {}
        self.interactions = []
        self.resolved = []
        self.model = one_topic
        self.fail = None       # (状态码, code)，对所有写请求生效
        self.muted = False     # True：收下消息但一直不回复
        self.acp = True        # False：不理会 host=agy，照样开在终端里
        self.stubborn = False  # True：中断了也不停
        self.interrupts = []
        self.pages = {}        # sid -> (版本号, 页)，见 page()
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _go(self):
                if self.headers.get("User-Agent") == "persona-ports":
                    # 本机 personad 会自动探测新开的端口，不是插件发的；其余意外请求仍会记录并让用例失败。
                    return self.send_error(404)
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                with outer.lock:
                    status, out = outer.route(self.command, self.path, body, self.headers)
                raw = json.dumps(out, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = _go

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def writes(self):
        return [c for c in self.calls if c[0] == "POST"]

    def route(self, method, raw_path, body, headers):
        url = urllib.parse.urlsplit(raw_path)
        path = url.path.removeprefix("/api/v1/")
        self.calls.append((method, path))
        if headers.get("Authorization") != "Bearer pext_test":
            return 401, {"error": "no", "code": "unauthorized"}
        if method == "POST":
            if self.fail:
                return self.fail[0], {"error": "", "code": self.fail[1]}
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", "".join(_strings(body))):
                return 403, {"code": "terminal_control_refused"}
            op = headers.get("X-Persona-Op-Id")
            if op:
                digest = json.dumps([path, body], sort_keys=True)
                if op in self.receipts:
                    old, answer = self.receipts[op]
                    return answer if old == digest else (409, {"code": "op_id_reused"})
                answer = self.write(path, body)
                self.receipts[op] = (digest, answer)
                return answer
            return self.write(path, body)
        parts = [urllib.parse.unquote(p) for p in path.split("/")]
        if path == "machines":
            return 200, {"machines": [{"id": "mac_1", "name": "dev", "hostname": socket.gethostname(), "online": True}]}
        if path == "sessions":
            return 200, {"sessions": [s["row"] for s in self.sessions.values()]}
        if path == "interactions":
            return 200, {"interactions": self.interactions}
        if parts[0] == "sessions" and parts[2] in self.sessions:
            items = self.sessions[parts[2]]["items"]
            if parts[-1] == "full":
                return 200, {"item": next(i for i in items if i["id"] == parts[-2])}
            return 200, self.page(parts[2], items, urllib.parse.parse_qs(url.query))
        return 404, {"code": "not_found"}

    def page(self, sid, items, query):
        """真 Hub 会缓存最后一页，版本号就是最后一条的序号；ACP 会话的思考和正文序号相同，所以思考那一刻存下的页之后不会更新。"""
        page, rev = {"items": [_clip(i) for i in items[-6:]], "has_more": False}, items[-1]["seq"] if items else 0
        if query.get("include_before_clear") == ["1"]:
            return page
        if self.pages.get(sid, (None,))[0] != rev:
            self.pages[sid] = (rev, page)
        return self.pages[sid][1]

    def write(self, path, body):
        parts = path.split("/")
        if path == "sessions":
            pane = "" if self.acp and body.get("host") == "agy" else "w%d:p1" % (len(self.sessions) + 1)
            sid = "%s-%04d" % ("agyc" if not pane else body["launcher"] + "-w", len(self.sessions) + 1)
            self.starts.append(body)
            self.sessions[sid] = {"items": [], "row": {"machine_id": body["machine_id"], "session_id": sid, "agent": body["launcher"], "launcher": body["launcher"], "model": body.get("model", ""), "status": "idle",
                                                         "pane_id": pane, "permission_mode": body["permission_mode"]}}
            self.deliver(sid, body["prompt"])
            return 200, {"session": {"machine_id": body["machine_id"], "session_id": sid, "pane_id": pane}}
        if parts[0] == "interactions":
            self.resolved.append((parts[1], body))
            self.interactions = [i for i in self.interactions if i["id"] != parts[1]]
            return 200, {"ok": True}
        if parts[0] == "sessions" and parts[-1] == "interrupt":
            self.interrupts.append(parts[2])
            if parts[2] in self.sessions and not self.stubborn:
                self.sessions[parts[2]]["row"]["status"] = "idle"
            return 200, {"ok": True}
        if parts[0] == "sessions" and parts[-1] == "messages":
            if parts[2] not in self.sessions:
                return 404, {"code": "not_found"}
            self.sends.append((parts[2], body["text"]))
            self.deliver(parts[2], body["text"])
            return 200, {"ok": True}
        return 404, {"code": "not_found"}

    def deliver(self, sid, text):
        items = self.sessions[sid]["items"]
        self.add(items, "user", text)
        if not self.muted:
            reply = self.model(text)
            if reply is not None:
                self.add(items, "assistant", reply)

    @staticmethod
    def add(items, role, text):
        items.append({"id": "it#%d" % (len(items) + 1), "seq": len(items) + 1, "role": role, "kind": "text", "text": text})


def _clip(item):
    raw = item["text"].encode()
    if len(raw) <= 24 * 1024:
        return item
    return {**item, "text": raw[:24 * 1024].decode(errors="ignore"), "full_size": len(raw)}


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


class RadarCase(unittest.TestCase):
    """每个用例一套全新的消息库、状态库、假 Hub。时间可控，等待不真的睡。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lark = FakeLark(os.path.join(self.tmp.name, "larkx.db"))
        self.lark.chat("c1", "测试一群")
        self.lark.chat("c2", "测试二群")
        self.hub = FakeHub()
        self.addCleanup(self.hub.close)
        self.ticks = [0.0]
        self.engine = HostEngine(HubClient(self.hub.url, "pext_test"), sleep=self._sleep, clock=lambda: self.ticks[0])
        self.store = Store(os.path.join(self.tmp.name, "data", "group-radar.db"))
        self.addCleanup(self.store.close)
        self.source = LarkSource(self.lark.path)
        self.shift = 0.0
        self.radar = Radar(self.store, self.source, self.engine, os.path.join(self.tmp.name, "data"), now=lambda: time.time() + self.shift)
        self.addCleanup(self.radar.close)
        self.radar.talk.pause = 0  # 两次调用之间的空档另有用例，这里不真的等
        self.api = Api(self.store, self.source, self.radar)
        refresh = self.radar.refresh

        def traced(chat, head=None):
            """记下每次刷新的结果和原因，断言失败时能直接看到为什么。"""
            out = refresh(chat, head)
            row = self.store.chat(chat)
            self.trace.append("%s %s %s 请求 %s" % (chat, out, row["error"] if row else "", self.hub.calls[-6:]))
            return out
        self.trace = []
        self.radar.refresh = traced

    def _formatMessage(self, msg, standardMsg):
        text = super()._formatMessage(msg, standardMsg)
        return text + "\n最近刷新：\n" + "\n".join(self.trace[-4:]) if getattr(self, "trace", None) else text

    def _sleep(self, seconds):
        self.ticks[0] += seconds

    def watch(self, *chats):
        for c in chats or ("c1",):
            self.api.action("add_group", {"chat": c})

    def titles(self, chat="c1"):
        return [t["title"] for t in self.store.topics(chat)]
