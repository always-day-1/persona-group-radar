import json
import os
import pathlib
import re
import time
import unittest

from helpers import RadarCase, one_topic

from group_radar import defaults, parse
from group_radar.api import heat
from group_radar.wire import RpcError

RID = "req-sample-0001"
SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "group_radar")


def reply(**topic):
    base = {"key": "new-1", "title": "标题", "conclusion": "结论", "messages": ["m1"]}
    return {"request_id": RID, "topics": [{**base, **topic}], "ignored": []}


def refs(*texts):
    return {"m%d" % (i + 1): {"text": t, "person": "", "id": "x%d" % i} for i, t in enumerate(texts)}


class Extract(unittest.TestCase):
    def test_accepts_the_shapes_models_really_produce(self):
        body = json.dumps(reply(title="带 } 括号和 \"引号\""), ensure_ascii=False)
        for text in (body, "```json\n%s\n```" % body, "整理如下：\n%s\n以上。" % body, "集合 {a, b 没闭合\n" + body, body[:-1] + ",}"):
            self.assertEqual(parse.extract(text, RID)["topics"][0]["title"], "带 } 括号和 \"引号\"", text[:30])

    def test_rejects_other_requests_and_partial_text(self):
        body = json.dumps(reply())
        self.assertIsNone(parse.extract(body, "another"))
        self.assertIsNone(parse.extract(body[:-20], RID))
        self.assertIsNone(parse.extract("", RID))

    def test_last_matching_object_wins(self):
        first, last = json.dumps(reply(title="旧")), json.dumps(reply(title="新"))
        self.assertEqual(parse.extract(first + "\n" + last, RID)["topics"][0]["title"], "新")


class Validate(unittest.TestCase):
    def check(self, data, messages=("一",), keys=(), tags=None, people=None, links=()):
        return parse.validate(data, refs(*messages), set(keys), tags or {}, people or {}, links)

    def test_links_must_come_from_messages(self):
        data = reply(links=[{"url": "https://real.example/a", "title": "真"}, {"url": "https://made-up.example"}, "https://old.example/b"])
        out = self.check(data, ["看 https://real.example/a。"], links=["https://old.example/b"])
        self.assertEqual([l["url"] for l in out["topics"][0]["links"]], ["https://real.example/a", "https://old.example/b"])

    def test_structural_problems_raise(self):
        for data in ({"topics": None}, reply(key="T9"), reply(title=" "), reply(conclusion=None), {"topics": ["x"]}):
            with self.assertRaises(parse.ParseError):
                self.check(data)

    def test_messages_belong_to_one_topic_only(self):
        data = reply()
        data["topics"].append({**data["topics"][0], "key": "new-2"})
        out = self.check(data)
        self.assertEqual(len(out["topics"]), 1)

    def test_dropped_messages_are_reported_not_hidden(self):
        with self.assertRaisesRegex(parse.ParseError, "9 条消息"):
            self.check(reply(), ["x"] * 10)
        self.assertEqual(self.check(reply(), ["x"] * 3)["ignored"], ["m2", "m3"])

    def test_lengths_are_bounded(self):
        out = self.check(reply(title="长" * 500, conclusion="长" * 900, points=["点" * 900] * 20))["topics"][0]
        self.assertLessEqual(len(out["title"]), parse.TITLE_MAX)
        self.assertLessEqual(len(out["conclusion"]), parse.CONCLUSION_MAX)
        self.assertEqual(len(out["points"]), parse.POINTS_MAX)

    def test_wrong_types_never_crash(self):
        for junk in (None, 1, "x", [1], {"a": 1}):
            data = reply(points=junk, links=junk, tags=junk, watch=junk)
            data["ignored"] = junk
            self.check(data)


class ApiRules(RadarCase):
    def test_who_handles_it_comes_from_persona(self):
        neon = {"launcher": "agy", "model": "gemini-4-neon-high", "effort": "", "machine_id": ""}
        for empty in ({}, {"launcher": "", "model": None}, {"larkx_db": "x"}):
            self.assertEqual(defaults.who(empty), neon, "什么都没选时用默认")
        self.assertEqual(defaults.who({"launcher": "claude"}), {"launcher": "claude", "model": "", "effort": "", "machine_id": ""}, "只选启动器时不能把 Neon 塞给它")
        self.assertEqual(defaults.who({"model": "gemini-4-neon-low"})["model"], "gemini-4-neon-low")
        self.assertEqual(defaults.who({"launcher": " codex ", "model": "m", "effort": "high", "machine": "mac_2"}), {"launcher": "codex", "model": "m", "effort": "high", "machine_id": "mac_2"})

    def test_the_page_cannot_change_who_handles_it(self):
        self.api.action("save_settings", {"model": "x", "launcher": "y", "machine_id": "z"})
        self.store.save_settings({"model": "x"})  # 旧版本留下的值也不算数
        self.assertEqual({k: self.store.settings()[k] for k in self.store.who}, defaults.who({}))
        self.assertEqual(self.api.query("settings", {})["who"]["model"], "gemini-4-neon-high")

    def test_binding_requires_an_ordinary_session_that_asks_first(self):
        self.watch()
        acp = {"agent": "agy", "launcher": "agy"}
        rows = {"s1": {"assistant": True}, "s2": {"is_subagent": True}, "s3": {"permission_mode": "bypassPermissions"}, "s4": {"permission_mode": "acceptEdits"}, "s5": {"permission_mode": "default"},
                "s6": {}, "s7": {**acp, "pane_id": "w1:p1"}, "s8": {**acp, "permission_mode": "bypassPermissions"}}
        for sid, row in rows.items():
            self.hub.sessions[sid] = {"items": [], "row": {"machine_id": "mac_1", "session_id": sid, "agent": "claude", "model": "m", **row}}
            with self.assertRaises(RpcError):
                self.api.action("bind_session", {"chat": "c1", "machine": "mac_1", "session": sid})
        self.assertIsNone(self.store.session("c1"))
        self.hub.sessions["ok"] = {"items": [], "row": {"machine_id": "mac_1", "session_id": "ok", "agent": "claude", "launcher": "claude", "model": "m", "permission_mode": "plan"}}
        self.api.action("bind_session", {"chat": "c1", "machine": "mac_1", "session": "ok"})
        self.assertEqual([self.store.session("c1")[k] for k in ("launcher", "model", "bound_by")], ["claude", "m", "manual"])

    def test_prompt_edit_and_restore(self):
        for name, limit in defaults.PROMPTS.items():
            self.api.action("save_prompt", {"name": name, "text": "我的提示词"})
            self.assertEqual(self.api.query("settings", {})["prompts"][name], {"text": "我的提示词", "max": limit, "is_default": False})
            self.api.action("reset_prompt", {"name": name})
            self.assertEqual(self.api.query("settings", {})["prompts"][name], {"text": defaults.SETTINGS[name], "max": limit, "is_default": True})
            with self.assertRaises(RpcError):
                self.api.action("save_prompt", {"name": name, "text": "长" * (limit + 1)})
        for bad in ({"text": "x"}, {"name": "model", "text": "x"}, {"name": ["main_prompt"], "text": "x"}):
            with self.assertRaises(RpcError):
                self.api.action("save_prompt", bad)

    def test_numbers_are_range_checked(self):
        for bad in ({"interval_s": 5}, {"roll_turns": "abc"}, {"roll_chars": 10**9}):
            with self.assertRaises(RpcError):
                self.api.action("save_settings", bad)

    def test_tags_can_be_added_edited_and_reordered(self):
        self.api.action("save_tag", {"name": "新标签", "color": "red", "rule": "依据"})
        tag = self.store.tags()[-1]
        self.api.action("save_tag", {"id": tag["id"], "name": "改名", "color": "teal", "rule": "新依据"})
        self.api.action("move_tag", {"id": tag["id"], "step": -1})
        self.assertEqual([t["name"] for t in self.store.tags()].index("改名"), 3)
        with self.assertRaisesRegex(RpcError, "同名"):
            self.api.action("save_tag", {"name": "改名", "color": "red"})

    def test_search_treats_wildcards_as_text(self):
        self.lark.chat("c3", "100%_完成")
        names = [c["name"] for c in self.api.query("search_chats", {"text": "%_"})["chats"]]
        self.assertEqual(names, ["100%_完成"])

    def test_home_does_not_depend_on_the_environment(self):
        import pwd
        from unittest import mock
        from group_radar.source import LarkSource
        with mock.patch.dict(os.environ, {"HOME": "/nowhere"}):
            self.assertEqual(LarkSource("~/a/b.db").path, os.path.join(pwd.getpwuid(os.getuid()).pw_dir, "a/b.db"))

    def test_first_import_is_bounded(self):
        for i in range(150):
            self.lark.say("c1", "甲", "旧 %d" % i, at=time.time() - 60)
        self.watch()
        self.assertEqual(self.source.count_new("c1", self.store.chat("c1")["cursor"]), 80)

    def test_recalled_text_disappears_from_the_source_view(self):
        self.lark.say("c1", "甲", "说错了", id="gone")
        self.watch()
        self.radar.refresh("c1")
        self.lark.write("UPDATE messages SET recalled = 1 WHERE id = 'gone'")
        message = self.api.query("messages", {"topic": self.store.topics("c1")[0]["id"]})["messages"][0]
        self.assertEqual((message["gone"], message["text"]), (True, ""))

    def test_board_reply_fits_the_host_limit(self):
        self.watch()
        now = time.time()
        for i in range(150):
            self.store._run("INSERT INTO topics (id, chat, key, title, conclusion, points, links, tags, created_at, updated_at, first_at, last_at, news_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                "t%d" % i, "c1", "T%d" % i, "题" * 60, "论" * 240, json.dumps(["点" * 220] * 6), json.dumps([{"url": "https://e.com/" + "x" * 200, "title": "链" * 60}] * 20), "[]", now, now, now, now, now + 1))
        for name, params in (("topics", {"chat": "c1"}), ("digest", {})):
            self.assertLess(len(json.dumps(self.api.query(name, params), ensure_ascii=False).encode()), 512 * 1024)

    def test_removing_a_group_removes_its_data(self):
        self.lark.say("c1", "甲", "一")
        self.watch()
        self.radar.refresh("c1")
        self.api.action("remove_group", {"chat": "c1"})
        for table in ("chats", "topics", "items", "sessions", "runs", "topic_news", "watch_notes"):
            self.assertEqual(self.store._one("SELECT COUNT(*) AS n FROM " + table)["n"], 0, table)

    def test_heat_rises_with_activity_and_cools_down(self):
        now = time.time()
        few = [{"at": now, "sender": "a"}] * 2
        many = [{"at": now, "sender": s} for s in "abcdefgh"] * 4
        self.assertLess(heat(few, now), heat(many, now))
        self.assertLess(heat(many, now + 2 * 86400), heat(many, now) / 2)
        self.assertEqual(heat([], now), 0)


class RedLines(unittest.TestCase):
    """红线用静态检查守住：不碰凭据、不起模型进程、不直连模型接口。"""

    def test_source_has_no_forbidden_paths(self):
        text = "\n".join(p.read_text(encoding="utf-8") for p in pathlib.Path(SRC).glob("*.py"))
        for bad in ("subprocess", "os.system", "Popen", "googleapis", "oauth", "hub.json", "lark-cli", "GEMINI_API_KEY", "generateContent", "bypassPermissions"):
            self.assertNotIn(bad.lower(), text.lower(), bad)

    def test_message_database_is_only_opened_read_only(self):
        text = pathlib.Path(SRC, "source.py").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r"sqlite3\.connect", text)), 1)
        self.assertIn("mode=ro", text)
        self.assertIsNone(re.search(r"\b(INSERT|UPDATE|DELETE|CREATE|DROP)\b", text))

    def test_no_real_ids_in_defaults(self):
        text = pathlib.Path(SRC, "defaults.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\b\d{17,20}\b|\boc_|\bou_", text))


if __name__ == "__main__":
    unittest.main()
