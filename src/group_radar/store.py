"""插件自己的状态库。只存话题结果、消息 ID 和运行记录，不复制群消息正文。"""
import contextlib
import json
import os
import sqlite3
import threading
import time
import uuid

from . import defaults

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tags (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, color TEXT NOT NULL, rule TEXT NOT NULL DEFAULT '', pos INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS chats (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, pos INTEGER NOT NULL DEFAULT 0,
  interval_s INTEGER, roll_turns INTEGER, roll_chars INTEGER, prompt_extra TEXT NOT NULL DEFAULT '',
  watch_mode TEXT NOT NULL DEFAULT 'inherit', watch TEXT NOT NULL DEFAULT '[]',
  cursor INTEGER NOT NULL DEFAULT 0, since REAL NOT NULL DEFAULT 0, added_at REAL NOT NULL DEFAULT 0,
  checked_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0, seen_at REAL NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '', fails INTEGER NOT NULL DEFAULT 0, faults INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
  last_ms INTEGER NOT NULL DEFAULT 0, pending TEXT NOT NULL DEFAULT '', next_topic INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT NOT NULL, machine TEXT NOT NULL, session TEXT NOT NULL,
  model TEXT NOT NULL DEFAULT '', bound_by TEXT NOT NULL DEFAULT 'auto', active INTEGER NOT NULL DEFAULT 1,
  turns INTEGER NOT NULL DEFAULT 0, chars INTEGER NOT NULL DEFAULT 0, rules_hash TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL, used_at REAL NOT NULL DEFAULT 0, retired_at REAL, retired_why TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS sessions_active ON sessions (chat) WHERE active = 1;
CREATE TABLE IF NOT EXISTS topics (
  id TEXT PRIMARY KEY, chat TEXT NOT NULL, key TEXT NOT NULL, title TEXT NOT NULL, conclusion TEXT NOT NULL,
  points TEXT NOT NULL DEFAULT '[]', links TEXT NOT NULL DEFAULT '[]', tags TEXT NOT NULL DEFAULT '[]',
  created_at REAL NOT NULL, updated_at REAL NOT NULL, first_at REAL NOT NULL DEFAULT 0, last_at REAL NOT NULL DEFAULT 0,
  UNIQUE (chat, key));
CREATE INDEX IF NOT EXISTS topics_chat ON topics (chat, last_at);
CREATE TABLE IF NOT EXISTS items (
  message TEXT PRIMARY KEY, chat TEXT NOT NULL, topic TEXT, sender TEXT NOT NULL DEFAULT '', name TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL DEFAULT 0, seq INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS items_topic ON items (topic, at);
CREATE INDEX IF NOT EXISTS items_chat_topic ON items (chat, topic, sender);
CREATE TABLE IF NOT EXISTS watch_notes (
  topic TEXT NOT NULL, person TEXT NOT NULL, name TEXT NOT NULL, did TEXT NOT NULL, points TEXT NOT NULL DEFAULT '[]',
  resources TEXT NOT NULL DEFAULT '[]', auto INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL, PRIMARY KEY (topic, person));
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT NOT NULL, at REAL NOT NULL, ms INTEGER NOT NULL DEFAULT 0,
  messages INTEGER NOT NULL DEFAULT 0, topics INTEGER NOT NULL DEFAULT 0, calls INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', session TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS runs_chat ON runs (chat, id);
CREATE TABLE IF NOT EXISTS topic_news (
  id INTEGER PRIMARY KEY AUTOINCREMENT, topic TEXT NOT NULL, at REAL NOT NULL, text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS topic_news_topic ON topic_news (topic, at);
"""
# 0.1.0 的库没有这些列，打开时补上。
ADDED = {
    "topics": (("value", "TEXT NOT NULL DEFAULT 'useful'"), ("matter", "TEXT NOT NULL DEFAULT ''"),
               ("news_at", "REAL NOT NULL DEFAULT 0"), ("seen_at", "REAL NOT NULL DEFAULT 0"), ("emoji", "TEXT NOT NULL DEFAULT ''")),
    "items": (("added_at", "REAL NOT NULL DEFAULT 0"),),
    "sessions": (("launcher", "TEXT NOT NULL DEFAULT 'agy'"), ("effort", "TEXT NOT NULL DEFAULT ''"),
                 ("route", "TEXT NOT NULL DEFAULT 'pane'")),  # 0.4.1 以前只有 agy，而且都开在终端里
}
# 0.5.0 起不再用的表：旧库里的内容不动，方便退回；删群时照样清掉
LEGACY = ("replies", "loops", "briefs")
NEWS_KEPT = 20
CHAT_FIELDS = ("name", "enabled", "pos", "interval_s", "roll_turns", "roll_chars", "prompt_extra", "watch_mode", "watch",
               "cursor", "since", "checked_at", "updated_at", "seen_at", "error", "fails", "faults", "retry_at", "last_ms", "pending")
JSON_FIELDS = {"watch", "points", "links", "tags", "resources"}
RUNS_KEPT = 200


def _row(r):
    d = dict(r)
    for k in JSON_FIELDS & d.keys():
        d[k] = json.loads(d[k] or "[]")
    return d


class Store:
    def __init__(self, path, who=None):
        self.who = who or defaults.who({})  # 谁来处理，来自 Persona 的扩展设置，不存在自己的库里
        os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._lock = threading.RLock()
        self._depth = 0
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.executescript(SCHEMA)
        with self.tx():
            for table, columns in ADDED.items():
                have = {r["name"] for r in self._db.execute("PRAGMA table_info(" + table + ")")}
                for name, kind in columns:
                    if name not in have:
                        self._db.execute("ALTER TABLE " + table + " ADD COLUMN " + name + " " + kind)
                        if name == "news_at":
                            self._db.execute("UPDATE topics SET news_at = updated_at")
            self.retire_session("@editor", "简报已取消")
            if not self._one("SELECT 1 FROM settings WHERE key = 'seeded'"):
                for i, t in enumerate(defaults.TAGS):
                    self._db.execute("INSERT INTO tags VALUES (?,?,?,?,?)", ("tag_%d" % (i + 1), t["name"], t["color"], t["rule"], i))
                self._db.execute("INSERT INTO settings VALUES ('seeded', 'true')")

    def close(self):
        with self._lock:
            self._db.close()

    @contextlib.contextmanager
    def tx(self):
        """事务：要么整体生效，要么看板保持原样。可嵌套。"""
        with self._lock:
            if self._depth == 0:
                self._db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self._db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if self._depth == 0:
                self._db.execute("COMMIT")

    def _all(self, sql, args=()):
        with self._lock:
            return [_row(r) for r in self._db.execute(sql, args).fetchall()]

    def _one(self, sql, args=()):
        rows = self._all(sql, args)
        return rows[0] if rows else None

    def _run(self, sql, args=()):
        with self._lock:
            return self._db.execute(sql, args)

    # 设置
    def settings(self):
        out = {**defaults.SETTINGS}
        for r in self._all("SELECT key, value FROM settings"):
            if r["key"] in out:
                out[r["key"]] = json.loads(r["value"])
        return {**out, **self.who}

    def save_settings(self, values):
        with self.tx():
            for k, v in values.items():
                self._run("INSERT INTO settings VALUES (?,?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (k, json.dumps(v, ensure_ascii=False)))

    def reset_setting(self, key):
        self._run("DELETE FROM settings WHERE key = ?", (key,))

    def state(self, name):
        """程序自己的运行状态，不属于用户设置。"""
        row = self._one("SELECT value FROM settings WHERE key = ?", ("state:" + name,))
        return json.loads(row["value"]) if row else {}

    def save_state(self, name, value):
        self.save_settings({"state:" + name: value})

    # 标签
    def tags(self):
        return self._all("SELECT * FROM tags ORDER BY pos, id")

    def save_tag(self, tag_id, name, color, rule):
        with self.tx():
            if tag_id:
                return self._run("UPDATE tags SET name=?, color=?, rule=? WHERE id=?", (name, color, rule, tag_id)).rowcount > 0
            pos = self._one("SELECT COALESCE(MAX(pos), -1) + 1 AS p FROM tags")["p"]
            self._run("INSERT INTO tags VALUES (?,?,?,?,?)", ("tag_" + uuid.uuid4().hex[:8], name, color, rule, pos))
            return True

    def delete_tag(self, tag_id):
        with self.tx():
            self._run("DELETE FROM tags WHERE id = ?", (tag_id,))
            for t in self._all("SELECT id, tags FROM topics"):
                if tag_id in t["tags"]:
                    self._run("UPDATE topics SET tags = ? WHERE id = ?", (json.dumps([x for x in t["tags"] if x != tag_id]), t["id"]))

    def move_tag(self, tag_id, step):
        with self.tx():
            ids = [t["id"] for t in self.tags()]
            if tag_id not in ids:
                return
            i = ids.index(tag_id)
            j = max(0, min(len(ids) - 1, i + step))
            ids.insert(j, ids.pop(i))
            for pos, t in enumerate(ids):
                self._run("UPDATE tags SET pos = ? WHERE id = ?", (pos, t))

    # 群
    def chats(self):
        return self._all("SELECT * FROM chats ORDER BY pos, added_at")

    def chat(self, chat):
        return self._one("SELECT * FROM chats WHERE id = ?", (chat,))

    def add_chat(self, chat, name, cursor, since):
        with self.tx():
            pos = self._one("SELECT COALESCE(MAX(pos), -1) + 1 AS p FROM chats")["p"]
            now = time.time()
            return self._run("INSERT OR IGNORE INTO chats (id, name, pos, cursor, since, added_at, seen_at) VALUES (?,?,?,?,?,?,?)",
                             (chat, name, pos, cursor, since, now, now)).rowcount > 0

    def update_chat(self, chat, **values):
        unknown = values.keys() - set(CHAT_FIELDS)
        if unknown:
            raise ValueError("unknown chat fields: %s" % sorted(unknown))
        args = [json.dumps(v, ensure_ascii=False) if k in JSON_FIELDS else v for k, v in values.items()]
        self._run("UPDATE chats SET " + ", ".join(k + " = ?" for k in values) + " WHERE id = ?", (*args, chat))

    def remove_chat(self, chat):
        with self.tx():
            for table in ("watch_notes", "topic_news"):
                self._run("DELETE FROM " + table + " WHERE topic IN (SELECT id FROM topics WHERE chat = ?)", (chat,))
            for table in ("topics", "items", "runs", "sessions", *(t for t in LEGACY[:2] if self._has(t))):
                self._run("DELETE FROM " + table + " WHERE chat = ?", (chat,))
            self._run("DELETE FROM chats WHERE id = ?", (chat,))
            if self._has("briefs"):  # 旧简报是几个群合写的，提到这个群的整期删掉
                self._run("DELETE FROM briefs WHERE instr(body, ?) > 0", (chat,))

    def _has(self, table):
        return self._one("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)) is not None

    # 会话绑定
    def session(self, chat):
        return self._one("SELECT * FROM sessions WHERE chat = ? AND active = 1", (chat,))

    def session_history(self, chat, limit=10):
        return self._all("SELECT * FROM sessions WHERE chat = ? ORDER BY id DESC LIMIT ?", (chat, limit))

    def session_owner(self, machine, session):
        row = self._one("SELECT chat FROM sessions WHERE machine = ? AND session = ? AND active = 1", (machine, session))
        return row["chat"] if row else None

    def in_flight(self, key):
        """别的会话里已经发出去、还没收到回复的：(电脑, 会话)。"""
        sent = {c["id"]: json.loads(c["pending"]) for c in self._all("SELECT id, pending FROM chats WHERE pending <> ''")}
        ids = [p["sent_to"] for k, p in sent.items() if p.get("sent_to") and k != key]
        rows = [self._one("SELECT machine, session FROM sessions WHERE session = ? ORDER BY id DESC LIMIT 1", (i,)) for i in ids]
        return [(r["machine"], r["session"]) for r in rows if r]

    def bind_session(self, chat, machine, session, who, bound_by="auto", why="", rules_hash=""):
        """换绑：旧会话退役和新会话生效在同一个事务里，任何时刻每群最多一个活动会话。"""
        with self.tx():
            self.retire_session(chat, why or "换绑")
            self._run("INSERT INTO sessions (chat, machine, session, launcher, model, effort, route, bound_by, rules_hash, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (chat, machine, session, who["launcher"], who["model"], who["effort"], "acp" if who["launcher"] == defaults.ACP else "cli", bound_by, rules_hash, time.time()))

    def retire_session(self, chat, why):
        self._run("UPDATE sessions SET active = 0, retired_at = ?, retired_why = ? WHERE chat = ? AND active = 1", (time.time(), why, chat))

    def count_turn(self, chat, chars, rules_hash=None):
        with self.tx():
            self._run("UPDATE sessions SET turns = turns + 1, chars = chars + ?, used_at = ? WHERE chat = ? AND active = 1", (chars, time.time(), chat))
            if rules_hash is not None:
                self._run("UPDATE sessions SET rules_hash = ? WHERE chat = ? AND active = 1", (rules_hash, chat))

    def count_chars(self, chat, chars):
        self._run("UPDATE sessions SET chars = chars + ? WHERE chat = ? AND active = 1", (chars, chat))

    # 话题
    def topics(self, chat, since=0):
        return self._all("SELECT * FROM topics WHERE chat = ? AND last_at >= ? ORDER BY last_at DESC", (chat, since))

    def topic(self, topic):
        return self._one("SELECT * FROM topics WHERE id = ?", (topic,))

    def notes(self, chat):
        out = {}
        for n in self._all("SELECT n.* FROM watch_notes n JOIN topics t ON t.id = n.topic WHERE t.chat = ? ORDER BY n.updated_at DESC", (chat,)):
            out.setdefault(n["topic"], []).append(n)
        return out

    def news(self, chat):
        """话题 -> 历次进展，旧的在前。"""
        out = {}
        for n in self._all("SELECT n.topic, n.at, n.text FROM topic_news n JOIN topics t ON t.id = n.topic WHERE t.chat = ? ORDER BY n.id", (chat,)):
            out.setdefault(n["topic"], []).append({"at": n["at"], "text": n["text"]})
        return out

    def mark_seen(self, at, chat=None, topic=None):
        """只会往后推，不会把已经看过的变回没看过。"""
        if topic:
            self._run("UPDATE topics SET seen_at = MAX(seen_at, ?) WHERE id = ?", (at, topic))
        elif chat:
            self._run("UPDATE chats SET seen_at = MAX(seen_at, ?) WHERE id = ?", (at, chat))
        else:
            self._run("UPDATE chats SET seen_at = MAX(seen_at, ?)", (at,))

    def items(self, topics):
        """话题 ID -> 归入它的消息。只查给定的话题，历史再长也不会越查越慢。"""
        out, topics = {}, list(topics)
        for i in range(0, len(topics), 200):
            part = topics[i:i + 200]
            for r in self._all("SELECT message, topic, sender, name, at FROM items WHERE topic IN (" + ",".join("?" * len(part)) + ") ORDER BY at", part):
                out.setdefault(r["topic"], []).append(r)
        return out

    def crowded(self, chat, people):
        """至少这么多人发过言的话题。"""
        return {r["topic"] for r in self._all("SELECT topic FROM items WHERE chat = ? AND topic IS NOT NULL GROUP BY topic HAVING COUNT(DISTINCT sender) >= ?", (chat, people))}

    def topic_messages(self, topic, limit, offset=0):
        return self._all("SELECT * FROM items WHERE topic = ? ORDER BY at DESC, seq DESC LIMIT ? OFFSET ?", (topic, limit, offset))

    def topic_size(self, topic):
        return self._one("SELECT COUNT(*) AS n FROM items WHERE topic = ?", (topic,))["n"]

    def known(self, ids):
        """已经处理过的消息 -> 所属话题 ID（可能为空）。"""
        out, ids = {}, list(ids)
        for i in range(0, len(ids), 200):
            part = ids[i:i + 200]
            out.update((r["message"], r["topic"]) for r in self._all("SELECT message, topic FROM items WHERE message IN (" + ",".join("?" * len(part)) + ")", part))
        return out

    def apply(self, chat, result, refs, people, cursor, now=None):
        """把一轮校验过的结果写入看板，并在同一个事务里推进水位。返回变动的话题数。"""
        now = time.time() if now is None else now
        with self.tx():
            next_key = self.chat(chat)["next_topic"]
            by_key = {t["key"]: t for t in self._all("SELECT * FROM topics WHERE chat = ?", (chat,))}
            for t in result["topics"]:
                times = [refs[r]["at"] for r in t["messages"]]
                old = by_key.get(t["key"]) if t["existing"] else None
                if old:
                    topic = old["id"]
                    links = {l["url"]: l for l in old["links"]}
                    for l in t["links"]:
                        if l["title"] or l["url"] not in links:
                            links[l["url"]] = l
                    self._run("UPDATE topics SET emoji=?, title=?, conclusion=?, points=?, links=?, tags=?, updated_at=?, first_at=?, last_at=?, "
                              "value=?, matter=?, news_at=? WHERE id=?",
                              (t["emoji"], t["title"], t["conclusion"], json.dumps(t["points"] or old["points"], ensure_ascii=False),
                               json.dumps(list(links.values())[-20:], ensure_ascii=False), json.dumps(t["tags"]), now,
                               min([old["first_at"], *times]), max([old["last_at"], *times]),
                               t["value"], t["matter"], now if t["news"] else old["news_at"], topic))
                    if t["news"]:
                        self._run("INSERT INTO topic_news (topic, at, text) VALUES (?,?,?)", (topic, now, t["news"]))
                        self._run("DELETE FROM topic_news WHERE topic = ? AND id NOT IN (SELECT id FROM topic_news WHERE topic = ? ORDER BY id DESC LIMIT ?)",
                                  (topic, topic, NEWS_KEPT))
                else:
                    topic = "top_" + uuid.uuid4().hex[:12]
                    self._run("INSERT INTO topics (id, chat, key, title, conclusion, points, links, tags, created_at, updated_at, first_at, last_at, "
                              "value, matter, news_at, emoji) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (topic, chat, "T%d" % next_key, t["title"], t["conclusion"], json.dumps(t["points"], ensure_ascii=False),
                               json.dumps(t["links"], ensure_ascii=False), json.dumps(t["tags"]), now, now, min(times), max(times),
                               t["value"], t["matter"], now, t["emoji"]))
                    next_key += 1
                for r in t["messages"]:
                    self._item(chat, refs[r], topic, now)
                for person, note in t["watch"].items():
                    self._run("INSERT INTO watch_notes VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (topic, person) DO UPDATE SET name=excluded.name, "
                              "did=excluded.did, points=excluded.points, resources=excluded.resources, auto=excluded.auto, updated_at=excluded.updated_at",
                              (topic, people[person]["key"], people[person]["name"], note["did"], json.dumps(note["points"], ensure_ascii=False),
                               json.dumps(note["resources"], ensure_ascii=False), int(note.get("auto", False)), now))
            for r in result["ignored"]:
                self._item(chat, refs[r], None, now)
            self._run("UPDATE chats SET cursor = MAX(cursor, ?), next_topic = ?, updated_at = ?, checked_at = ?, error = '', fails = 0, faults = 0, retry_at = 0, pending = '' WHERE id = ?",
                      (cursor, next_key, now, now, chat))
            return len(result["topics"])

    def _item(self, chat, m, topic, now):
        self._run("INSERT OR IGNORE INTO items (message, chat, topic, sender, name, at, seq, added_at) VALUES (?,?,?,?,?,?,?,?)", (m["id"], chat, topic, m["sender"], m["name"], m["at"], m["seq"], now))

    # 运行记录
    def add_run(self, chat, at, ms, messages, topics, calls, status, note="", session=""):
        with self.tx():
            self._run("INSERT INTO runs (chat, at, ms, messages, topics, calls, status, note, session) VALUES (?,?,?,?,?,?,?,?,?)",
                      (chat, at, ms, messages, topics, calls, status, note[:300], session))
            self._run("DELETE FROM runs WHERE chat = ? AND id <= (SELECT MAX(id) FROM runs WHERE chat = ?) - ?", (chat, chat, RUNS_KEPT))

    def runs(self, chat, limit=20):
        return self._all("SELECT * FROM runs WHERE chat = ? ORDER BY id DESC LIMIT ?", (chat, limit))
