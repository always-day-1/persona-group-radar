"""只读读取 larkx.db。

larkx.db 用的是 rollback journal（journal_mode=delete）：读事务持有 SHARED 锁期间 larkx 无法提交写入。
所以这里每次查询都是「打开 mode=ro -> 一条走索引的语句 -> fetchall -> 立刻关闭」，不保留连接、不开长事务。
"""
import json
import os
import pathlib
import pwd
import sqlite3
import time

# 按主键区间扫描的最大跨度；超过后改走 chat 索引。
ROWID_SCAN_SPAN = 50000
OPTIONAL_COLUMNS = ("recalled", "deleted", "mentions", "sender_type", "at_me")


class SourceError(Exception):
    """larkx.db 读不到；message 可以直接给用户看。"""


class LarkSource:
    def __init__(self, path, timeout=1.0, retries=3):
        # 宿主启动扩展时 HOME 可能指向扩展自己的数据目录，所以按系统账户找真实主目录。
        self.path = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, path[2:]) if path.startswith("~/") else path
        self.timeout = timeout
        self.retries = retries
        self._columns = None

    def _read(self, sql, args=()):
        if not os.path.isfile(self.path):
            raise SourceError("读不到飞书消息库。请确认已安装 larkx，并已关闭本插件的沙箱。")
        uri = pathlib.Path(os.path.abspath(self.path)).as_uri() + "?mode=ro"
        for attempt in range(self.retries):
            db = None
            try:
                db = sqlite3.connect(uri, uri=True, timeout=self.timeout, isolation_level=None)
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA query_only = ON")
                return db.execute(sql, args).fetchall()
            except sqlite3.OperationalError as e:
                text = str(e)
                if ("locked" in text or "busy" in text) and attempt + 1 < self.retries:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                raise SourceError("飞书消息库暂时读不到：%s" % text) from e
            finally:
                if db is not None:
                    db.close()
        raise SourceError("飞书消息库正忙，稍后会自动重试。")

    def _select(self):
        if self._columns is None:
            self._columns = {r["name"] for r in self._read("PRAGMA table_info(messages)")}
        extra = ", ".join(c if c in self._columns else "'' AS " + c for c in OPTIONAL_COLUMNS)
        return "SELECT seq, id, chat, position, sender, sender_name, mine, type, text, at, root, parent, " + extra + " FROM messages "

    def head(self):
        """当前最大 seq。主键查询，用来判断全库有没有新消息。"""
        row = self._read("SELECT MAX(seq) AS head FROM messages")
        return int(row[0]["head"] or 0) if row else 0

    def new_messages(self, chat, cursor, limit, head=None):
        """seq 大于 cursor 的消息，按写入顺序返回。

        用 seq 而不用 position 做水位：position 会乱序到达，按它推进会漏掉迟到的消息。
        """
        head = self.head() if head is None else head
        if head <= cursor:
            return []
        # 一元加号让 SQLite 放弃 chat 索引、改走主键区间，跨度小时快得多。
        column = "+chat" if head - cursor <= ROWID_SCAN_SPAN else "chat"
        rows = self._read(self._select() + "WHERE seq > ? AND " + column + " = ? ORDER BY seq LIMIT ?", (cursor, chat, limit))
        return [self._message(r) for r in rows]

    def count_new(self, chat, cursor, head=None):
        head = self.head() if head is None else head
        if head <= cursor:
            return 0
        column = "+chat" if head - cursor <= ROWID_SCAN_SPAN else "chat"
        return int(self._read("SELECT COUNT(*) AS n FROM messages WHERE seq > ? AND " + column + " = ?", (cursor, chat))[0]["n"])

    def initial_cursor(self, chat, count, since):
        """首次加群时的水位：最近 count 条、且不早于 since 的消息之前。"""
        rows = self._read("SELECT seq, at FROM messages WHERE chat = ? ORDER BY position DESC LIMIT ?", (chat, count))
        seqs = [int(r["seq"]) for r in rows if float(r["at"] or 0) >= since]
        return min(seqs) - 1 if seqs else self.head()

    def by_ids(self, ids):
        out = {}
        ids = list(dict.fromkeys(ids))
        for i in range(0, len(ids), 200):
            part = ids[i:i + 200]
            rows = self._read(self._select() + "WHERE id IN (" + ",".join("?" * len(part)) + ")", part)
            out.update((r["id"], self._message(r)) for r in rows)
        return out

    def search_chats(self, text, limit=30):
        rows = self._read(
            "SELECT id, name, last_at FROM chats WHERE kind = 'group' AND name != '' AND name LIKE ? ESCAPE '\\' "
            "ORDER BY last_at DESC LIMIT ?", (_like(text), limit))
        return [{"id": r["id"], "name": r["name"], "last_at": float(r["last_at"] or 0)} for r in rows]

    def chat(self, chat):
        rows = self._read("SELECT id, name, kind FROM chats WHERE id = ?", (chat,))
        return dict(rows[0]) if rows else None

    def speakers(self, chat, recent=2000):
        """某群最近发过言的人，按发言数排序。"""
        rows = self._read("SELECT sender, sender_name, type FROM messages WHERE chat = ? ORDER BY position DESC LIMIT ?", (chat, recent))
        people = {}
        for r in rows:
            if r["sender"] and r["sender_name"] and r["type"] != "SYSTEM":
                person = people.setdefault(r["sender"], {"id": r["sender"], "name": r["sender_name"], "count": 0})
                person["count"] += 1
        return sorted(people.values(), key=lambda p: -p["count"])

    def search_people(self, text, limit=20):
        rows = self._read("SELECT id, name FROM names WHERE name LIKE ? ESCAPE '\\' ORDER BY length(name), name LIMIT ?", (_like(text), limit))
        return [{"id": r["id"], "name": r["name"], "count": 0} for r in rows]

    def names(self, ids):
        out = {}
        ids = [i for i in dict.fromkeys(ids) if i]
        for i in range(0, len(ids), 200):
            part = ids[i:i + 200]
            out.update((r["id"], r["name"]) for r in self._read("SELECT id, name FROM names WHERE id IN (" + ",".join("?" * len(part)) + ")", part))
        return out

    @staticmethod
    def _message(r):
        try:
            mentions = json.loads(r["mentions"] or "[]")
        except ValueError:
            mentions = []
        return {
            "seq": int(r["seq"]), "id": r["id"], "chat": r["chat"], "position": int(r["position"] or 0),
            "sender": r["sender"], "name": r["sender_name"], "mine": bool(r["mine"]), "type": r["type"],
            "text": r["text"] or "", "at": float(r["at"] or 0),
            "root": r["root"] if r["root"] not in ("", "0") else "",
            "parent": r["parent"] if r["parent"] not in ("", "0") else "",
            "mentions": mentions if isinstance(mentions, list) else [],
            "hidden": bool(r["recalled"] or 0) or bool(r["deleted"] or 0), "at_me": bool(r["at_me"] or 0),
        }


def _like(text):
    text = str(text or "").strip()[:80]
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
