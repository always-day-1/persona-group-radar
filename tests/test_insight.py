"""速览：只看变化、重要的在前、表情，以及“绝不代发”的红线。"""
import ast
import json
import os
import pathlib
import re
import sqlite3
import time
import unittest

from helpers import RadarCase, one_topic, parse_request

from group_radar import defaults, parse
from group_radar.api import CROWD, HOT, _rank
from group_radar.source import SourceError
from group_radar.store import Store
from group_radar.wire import RpcError

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "group_radar"
def answer(text, topic=None, **top):
    """在默认回答上改话题字段和顶层字段。"""
    data = json.loads(one_topic(text, **(topic or {})))
    return json.dumps({**data, **top}, ensure_ascii=False)


class InsightCase(RadarCase):
    def setUp(self):
        super().setUp()
        self.watch("c1")

    def round(self, text="新消息", topic=None, who="甲", at=None, say=None, **top):
        """来一条消息、跑一轮。已有话题时默认归回 T1。"""
        said = self.lark.say("c1", who, text, at=at, **(say or {}))
        key = {"key": "T1"} if self.store.topics("c1") else {}
        self.hub.model = lambda t: answer(t, {**key, **(topic or {})}, **top)
        self.assertEqual(self.radar.refresh("c1"), "ok")
        return said

    def digest(self):
        return self.api.query("digest", {})

    def last_sent(self):
        return self.hub.sends[-1][1] if self.hub.sends else self.hub.starts[-1]["prompt"]


class Asked(InsightCase):
    """发给会话的规则。"""

    def test_custom_prompts_take_effect_next_round_and_can_be_reset(self):
        self.round("一")
        self.api.action("save_prompt", {"name": "focus_prompt", "text": "只看线上事故"})
        self.round("二")
        self.assertIn("只看线上事故", self.last_sent())
        self.round("三")
        self.assertNotIn("只看线上事故", self.last_sent())
        self.api.action("reset_prompt", {"name": "focus_prompt"})
        self.round("四")
        self.assertIn(defaults.FOCUS_PROMPT[:20], self.last_sent())
        self.assertEqual(len(self.hub.starts), 1)

    def test_dropped_features_are_not_asked_for(self):
        """推荐回复、待跟进、简报都取消了：不再要，也不再把主人平时说的话发出去。"""
        self.lark.say("c1", "我", "先别升，等两天", at=time.time() - 40 * 3600, mine=1)
        self.round("开始")
        for old in ("推荐回复", "reply_settled", "loops", "待跟进", "先别升，等两天", "我平时怎么说话"):
            self.assertNotIn(old, self.last_sent())
        self.assertEqual(set(defaults.PROMPTS), {"main_prompt", "focus_prompt"})
        for gone in ("make_brief", "close_reply", "drop_loop"):
            with self.assertRaises(RpcError):
                self.api.action(gone, {})

    def test_extra_fields_from_an_old_session_are_ignored(self):
        """接着用的旧会话可能还会顺手写出来，不能因此报错。"""
        self.round("一", reply={"message": "m1", "draft": "x"}, loops=[{"id": "new", "kind": "ask"}], reply_settled=True)
        self.assertEqual(len(self.digest()["changes"]), 1)

    def test_owner_and_mentions_are_marked_for_the_session(self):
        self.lark.say("c1", "我", "我说的", mine=1)
        self.round("@我 看下", say={"at_me": 1})
        _, messages = parse_request(self.last_sent())
        self.assertEqual([(m.get("me"), m.get("at_me")) for m in messages], [(True, None), (None, True)])

    def test_original_text_is_not_stored(self):
        self.round("这句原文不能落库")
        self.assertNotIn("这句原文不能落库", "\n".join(self.store._db.iterdump()))


class Emoji(InsightCase):
    def test_one_plain_emoji_or_the_default(self):
        good = {"🐛": "🐛", " 🎁 福利": "🎁", "✅": "✅", "⚠️": "⚠️", "🚀🚀": "🚀", "❓": "❓"}
        for raw, want in good.items():
            self.assertEqual(parse.emoji(raw), want)
        for raw in ("", "bug", "🔥", None, 3, ["🐛"], "<b>", "①", "🇨🇳"):
            self.assertEqual(parse.emoji(raw), parse.NO_EMOJI, repr(raw))

    def test_it_follows_the_topic(self):
        self.round("一", {"emoji": "🐛"})
        self.assertEqual(self.digest()["changes"][0]["emoji"], "🐛")
        self.round("二", {"emoji": "✅", "news": "修好了"})
        self.assertEqual(self.digest()["changes"][0]["emoji"], "✅")
        self.store._run("UPDATE topics SET emoji = ''")
        self.assertEqual(self.digest()["changes"][0]["emoji"], parse.NO_EMOJI, "升级前的老话题没有表情，先给个普通的")


class Changes(InsightCase):
    def test_only_real_news_brings_a_topic_back(self):
        self.round("起头")
        change = self.digest()["changes"][0]
        self.assertTrue(change["is_new"])
        self.api.action("mark_seen", {})
        self.assertEqual(self.digest()["changes"], [])
        self.round("+1", {"news": ""})
        self.assertEqual((self.digest()["changes"], self.api.query("overview", {})["groups"][0]["fresh"]), ([], 0))
        self.round("定了周五上线", {"news": "定在周五上线"})
        change = self.digest()["changes"][0]
        self.assertEqual((change["is_new"], [n["text"] for n in change["news"]]), (False, ["定在周五上线"]))
        self.round("改到周六", {"news": "改到周六"})
        self.assertEqual([n["text"] for n in self.digest()["changes"][0]["news"]], ["定在周五上线", "改到周六"])
        self.api.action("mark_seen", {"topic": change["id"]})
        self.assertEqual(self.digest()["changes"], [])

    def test_chatter_is_counted_not_listed(self):
        self.round("哈哈", {"value": "noise"})
        digest = self.digest()
        self.assertEqual((digest["changes"], digest["folded"]), ([], 1))
        self.assertEqual(self.api.query("overview", {})["groups"][0]["fresh"], 0)
        self.assertEqual(self.api.query("topics", {"chat": "c1"})["topics"][0]["level"], "noise")

    def test_watched_people_are_never_folded(self):
        self.api.action("save_watch", {"watch": [{"name": "王关注"}]})
        self.round("哈哈", {"value": "noise", "watch": [{"person": "p1", "did": "讲了个笑话"}]}, who="王关注")
        self.assertEqual([c["level"] for c in self.digest()["changes"]], ["useful"])

    def test_must_read_comes_first_and_explains_itself(self):
        self.lark.say("c1", "甲", "一")
        self.lark.say("c1", "甲", "二")
        self.hub.model = lambda t: json.dumps({"request_id": parse_request(t)[0], "topics": [
            {"key": "new-1", "title": "普通", "conclusion": "x", "messages": ["m1"], "value": "useful", "matter": "不该留下"},
            {"key": "new-2", "title": "重要", "conclusion": "x", "messages": ["m2"], "value": "must", "matter": "今晚截止"}]})
        self.radar.refresh("c1")
        self.assertEqual([(c["title"], c["matter"]) for c in self.digest()["changes"]], [("重要", "今晚截止"), ("普通", "")])

    def test_crowded_chatter_is_not_folded(self):
        """最热闹的话题常被判成闲聊，但很多人在聊本身就值得看一眼。"""
        for i in range(CROWD):
            self.lark.say("c1", "人%d" % i, "哈哈 %d" % i)
        self.round("还在笑", {"value": "noise", "emoji": "😂"})
        change = self.digest()["changes"][0]
        self.assertEqual((change["level"], change["top"], change["hot"], change["people_total"]), ("useful", True, True, CROWD + 1))
        self.assertGreaterEqual(change["heat"], HOT)
        self.assertEqual(self.api.query("overview", {})["groups"][0]["fresh"], 1, "群列表上的数字和速览一致")

    def test_what_counts_as_important(self):
        card = lambda i, level="useful", heat=0, watch=(), people=1: {"id": i, "level": level, "heat": heat, "hot": heat >= HOT, "watch": watch, "people_total": people}

        def pick(*cards):
            ranked, n = _rank(list(cards))
            return [c["id"] for c in ranked[:n]]
        self.assertEqual(pick(*[card(i, "must") for i in range(7)], card(9, heat=100)), [0, 1, 2, 3, 4], "最多 5 条，必看的优先")
        rest = [card("凉", heat=1), card("最热", heat=100, people=59), card("也热", heat=100, people=28), card("关注", watch=["甲"]), card("温", heat=60)]
        self.assertEqual(pick(card("必看", "must"), *rest), ["必看", "关注", "最热", "也热"], "热度封顶后比人数；不够热的不硬凑")
        self.assertEqual(pick(*[card(i, heat=i) for i in range(6)]), [5, 4, 3], "都不热也放 3 条")
        self.assertEqual(pick(card("只有一个")), ["只有一个"])
        self.assertEqual(pick(), [])

    def test_the_rest_follows_the_group_list(self):
        """重要的混排在前，其余跟着各自的群，群的先后和群列表一致。"""
        self.watch("c2")
        for chat in ("c2", "c1"):
            for i in range(1, 5):
                self.lark.say(chat, "甲", "第 %d 条" % i)
            self.hub.model = lambda t: json.dumps({"request_id": parse_request(t)[0], "topics": [
                {"key": "new-%d" % i, "title": "话题 %d" % i, "conclusion": "x", "messages": ["m%d" % i], "value": "must" if i == 4 else "useful"} for i in range(1, 5)]})
            self.assertEqual(self.radar.refresh(chat), "ok")
        changes = self.digest()["changes"]
        self.assertEqual([c["top"] for c in changes], [True] * 3 + [False] * 5)
        self.assertEqual({(c["chat"], c["title"]) for c in changes[:2]}, {("c1", "话题 4"), ("c2", "话题 4")})
        rest = [c["chat"] for c in changes[3:]]
        self.assertEqual(rest, sorted(rest), "同一个群的挨在一起")

    def test_marking_seen_does_not_swallow_what_arrived_later(self):
        self.round("一")
        shown = self.digest()["now"]
        self.round("二", {"news": "刚到的进展"})
        self.api.action("mark_seen", {"before": shown})
        self.assertEqual([n["text"] for n in self.digest()["changes"][0]["news"]], ["刚到的进展"])
        self.api.action("mark_seen", {"before": time.time() + 9999})
        self.round("三", {"news": "更晚的进展"})
        self.assertEqual(len(self.digest()["changes"]), 1, "before 不能把以后的也算看过")
        with self.assertRaises(RpcError):
            self.api.action("mark_seen", {"before": "昨天"})

    def test_opening_a_group_still_shows_what_was_new(self):
        self.round("一")
        self.api.action("mark_seen", {})
        since = self.api.query("overview", {})["groups"][0]["seen_at"]
        self.round("二", {"news": "新进展"})
        self.api.action("mark_seen", {"chat": "c1"})
        self.assertEqual(self.api.query("topics", {"chat": "c1"})["topics"][0]["news"], [])
        self.assertEqual(self.api.query("topics", {"chat": "c1", "since": since})["topics"][0]["news"][0]["text"], "新进展")

    def test_unknown_value_falls_back_to_useful(self):
        for value in ("urgent", None, 3, ["must"], {"a": 1}):
            self.round("消息", {"value": value, "news": 5})
            self.assertEqual(self.store.topics("c1")[0]["value"], "useful")


class Resilience(InsightCase):
    def test_database_hiccup_keeps_the_batch(self):
        self.lark.say("c1", "", "没有名字的人说的", name="")
        real = self.source.names

        def broken(ids):
            raise SourceError("飞书消息库正忙，稍后会自动重试。")
        self.source.names = broken
        self.assertEqual(self.radar.refresh("c1"), "error")
        self.assertEqual((self.hub.calls, self.store.chat("c1")["faults"]), ([], 0))
        self.source.names = real
        self.assertEqual(self.radar.refresh("c1"), "ok")

    def test_a_board_from_0_1_0_opens_and_keeps_its_topics(self):
        path = os.path.join(self.tmp.name, "old.db")
        db = sqlite3.connect(path)
        db.executescript("""
            CREATE TABLE chats (id TEXT PRIMARY KEY, name TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, pos INTEGER NOT NULL DEFAULT 0,
              interval_s INTEGER, roll_turns INTEGER, roll_chars INTEGER, prompt_extra TEXT NOT NULL DEFAULT '',
              watch_mode TEXT NOT NULL DEFAULT 'inherit', watch TEXT NOT NULL DEFAULT '[]',
              cursor INTEGER NOT NULL DEFAULT 0, since REAL NOT NULL DEFAULT 0, added_at REAL NOT NULL DEFAULT 0,
              checked_at REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL DEFAULT 0, seen_at REAL NOT NULL DEFAULT 0,
              error TEXT NOT NULL DEFAULT '', fails INTEGER NOT NULL DEFAULT 0, faults INTEGER NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0,
              last_ms INTEGER NOT NULL DEFAULT 0, pending TEXT NOT NULL DEFAULT '', next_topic INTEGER NOT NULL DEFAULT 1);
            CREATE TABLE topics (id TEXT PRIMARY KEY, chat TEXT NOT NULL, key TEXT NOT NULL, title TEXT NOT NULL, conclusion TEXT NOT NULL,
              points TEXT NOT NULL DEFAULT '[]', links TEXT NOT NULL DEFAULT '[]', tags TEXT NOT NULL DEFAULT '[]',
              created_at REAL NOT NULL, updated_at REAL NOT NULL, first_at REAL NOT NULL DEFAULT 0, last_at REAL NOT NULL DEFAULT 0, UNIQUE (chat, key));
            INSERT INTO chats (id, name, next_topic) VALUES ('c1', '旧群', 2);
            INSERT INTO topics (id, chat, key, title, conclusion, created_at, updated_at) VALUES ('t1', 'c1', 'T1', '旧话题', '旧结论', 5, 7);""")
        db.commit()
        db.close()
        for _ in range(2):  # 第二次打开不能重复升级
            store = Store(path)
            self.assertEqual([(t["title"], t["value"], t["news_at"]) for t in store.topics("c1")], [("旧话题", "useful", 7)])
            self.assertEqual(store.topics("c1")[0]["emoji"], "")
            store.close()

    def test_a_board_from_0_4_2_opens_and_can_go_back(self):
        """0.5.0 不再用的三张表原样留着，好退回；总编的会话停用；删群时旧内容也清掉。"""
        path = os.path.join(self.tmp.name, "old", "group-radar.db")
        os.makedirs(os.path.dirname(path))
        self.watch("c2")
        self.round("消息")
        old = sqlite3.connect(path)
        self.store._db.backup(old)
        old.executescript("""
            ALTER TABLE topics DROP COLUMN emoji;
            ALTER TABLE chats ADD COLUMN reply_mode TEXT NOT NULL DEFAULT 'inherit';
            ALTER TABLE chats ADD COLUMN next_loop INTEGER NOT NULL DEFAULT 1;
            CREATE TABLE replies (id TEXT PRIMARY KEY, chat TEXT NOT NULL, draft TEXT NOT NULL);
            CREATE TABLE loops (id TEXT PRIMARY KEY, chat TEXT NOT NULL, text TEXT NOT NULL);
            CREATE TABLE briefs (id TEXT PRIMARY KEY, body TEXT NOT NULL);
            INSERT INTO replies VALUES ('r1', 'c1', '草稿'), ('r2', 'c2', '草稿');
            INSERT INTO loops VALUES ('l1', 'c1', '等结果'), ('l2', 'c2', '等结果');
            INSERT INTO briefs VALUES ('b1', '{"chats": {"c1": "测试一群"}}'), ('b2', '{"chats": {"c2": "测试二群"}}');
            INSERT INTO settings VALUES ('brief_on', 'true'), ('reply_prompt', '"旧的"'), ('state:brief', '{"slot": 1}');
            INSERT INTO sessions (chat, machine, session, created_at) VALUES ('@editor', 'mac_1', 'agy-w9-p1', 1);""")
        old.commit()
        old.close()
        store = Store(path)
        self.addCleanup(store.close)
        self.assertEqual([t["title"] for t in store.topics("c1")], ["测试话题"])
        self.assertIsNotNone(store.session("c1"), "群会话接着用")
        self.assertIsNone(store.session("@editor"))
        self.assertNotIn("reply_prompt", store.settings())
        rows = lambda table: [r["id"] for r in store._all("SELECT id FROM " + table + " ORDER BY id")]
        self.assertEqual([rows(t) for t in ("replies", "loops", "briefs")], [["r1", "r2"], ["l1", "l2"], ["b1", "b2"]])
        store.remove_chat("c1")
        self.assertEqual([rows(t) for t in ("replies", "loops", "briefs")], [["r2"], ["l2"], ["b2"]])


class NeverSends(InsightCase):
    """红线：只读，绝不代发，不标已读。"""

    def test_a_full_day_only_talks_to_its_own_session(self):
        said = self.round("问题？")
        self.api.query("messages", {"topic": self.digest()["changes"][0]["id"]})
        self.api.action("mark_seen", {})
        self.round("再来")
        session = self.store.session("c1")["session"]
        self.assertEqual({p for m, p in self.hub.calls if m == "POST"}, {"sessions", "sessions/mac_1/%s/messages" % session})
        for _, path in self.hub.calls:
            self.assertNotIn(said, path)
        row = sqlite3.connect(self.lark.path)
        self.assertEqual(row.execute("SELECT unread, read_position FROM chats WHERE id = 'c1'").fetchone(), (0, 0))
        row.close()

    def test_only_the_session_client_can_reach_the_network(self):
        network = {"urllib", "http", "socket", "ssl", "requests", "httpx", "aiohttp", "smtplib", "websocket", "websockets", "subprocess", "ctypes", "multiprocessing"}
        for path in SRC.glob("*.py"):
            found = set()
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    found |= {a.name.split(".")[0] for a in node.names}
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    found.add(node.module.split(".")[0])
            self.assertEqual(found & network, {"urllib", "socket"} if path.name == "hub.py" else set(), path.name)

    def test_the_client_knows_only_session_routes(self):
        tree = ast.parse((SRC / "hub.py").read_text(encoding="utf-8"))
        routes = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_call":
                first = node.args[1]
                while isinstance(first, ast.BinOp):
                    first = first.left
                routes.add((node.args[0].value, first.value if isinstance(first, ast.Constant) else first.id))
        self.assertEqual(routes, {("GET", "machines"), ("POST", "sessions"), ("POST", "sessions/"), ("GET", "sessions?"), ("GET", "base"),
                                  ("GET", "interactions"), ("POST", "interactions/")})

    def test_no_feishu_write_words_anywhere(self):
        text = "\n".join(p.read_text(encoding="utf-8") for p in [*SRC.glob("*.py"), *(ROOT / "web").rglob("*.js"), *(ROOT / "bin").iterdir()])
        for bad in ("larkx_send", "larkx_reply", "im/v1", "open.feishu", "open-apis", "outbound", "sent.record", "mark_read", "read_position", "put_read",
                    "as_me", "webhook", "extensions/larkx", "messaging.", "channel.", "notify"):
            hits = [line for line in text.splitlines() if bad in line and "larkx/larkx.db" not in line]
            self.assertEqual(hits, [], bad)

    def test_the_manifest_offers_no_way_to_send(self):
        manifest = json.loads((ROOT / "persona-extension.json").read_text(encoding="utf-8"))
        self.assertEqual(set(manifest["contributes"]), {"ui", "events"})
        self.assertEqual(set(manifest["permissions"]), {"hub"})
        actions = next(u for u in manifest["contributes"]["ui"] if "web_bundle" in u)["web_bundle"]["allowed_actions"]
        self.assertEqual([a for a in actions if re.search(r"send|post|publish|message|read", a)], [])


if __name__ == "__main__":
    unittest.main()
