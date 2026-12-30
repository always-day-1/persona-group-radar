"""右侧栏和手机原生页：每一页都要符合宿主的组件规范，能一路点到底。"""
import json
import unittest
from unittest import mock

from helpers import RadarCase, parse_request, validate_view

from group_radar.lite import LINE_MAX, REST_SHOWN, Lite
from group_radar.main import Plugin


class Pages(RadarCase):
    def setUp(self):
        super().setUp()
        self.watch("c1", "c2")
        self.lite = Lite(self.api)

    def page(self, state="home", version=18, lite=None):
        view = (lite or self.lite).render({"state": state, "ui_version": version})
        self.assertEqual((view["state"], view["no_cache"]), (state, True))
        validate_view(view)
        return view

    def press(self, action, state="home", **values):
        out = self.lite.action({"action": action, "state": state, "ui_version": 18, "values": values})
        if "view" in out:
            validate_view(out["view"])
        return out

    @staticmethod
    def items(view, kind="row"):
        return [i for s in view["sections"] for i in s["items"] if i["type"] == kind]

    def fill(self, chat="c1", topics=({},), **shared):
        """每个话题一条消息。topics 里写和默认不一样的字段。"""
        for i in range(len(topics)):
            self.lark.say(chat, "甲", "%s 的第 %d 条 https://a.example.com/x http://b.example.com/y" % (chat, i))
        self.hub.model = lambda t: json.dumps({"request_id": parse_request(t)[0], "topics": [
            {"key": "new-%d" % (i + 1), "emoji": "🐛", "title": "%s 话题 %d" % (chat, i + 1), "conclusion": "结论", "points": ["要点"], "messages": ["m%d" % (i + 1)], **shared, **x}
            for i, x in enumerate(topics)]}, ensure_ascii=False)
        self.assertEqual(self.radar.refresh(chat), "ok")

    def test_empty_states(self):
        self.assertEqual(self.items(self.page(), "empty")[0]["title"], "没有新的要看")
        for chat in ("c1", "c2"):
            self.assertEqual(len(self.page("group:" + chat)["sections"]), 2)
            self.api.action("remove_group", {"chat": chat})
        for state in ("home", "groups"):
            self.assertEqual(self.items(self.page(state), "empty")[0]["title"], "还没有监控的群")
        for state in ("topic:nope", "group:nope", "brief:old", "context:loop:old", "???"):
            self.page(state)

    def test_overview_says_only_what_matters(self):
        """重要的：表情加标题、来自哪个群、一句话、是不是必看。其余：跟着群走，只有一行标题。"""
        self.fill("c1", [{"value": "must", "conclusion": "很长的结论" * 20}] + [{}] * 7)
        self.fill("c2", [{}])
        view = self.page()
        self.assertEqual([s.get("title", "") for s in view["sections"]], ["🔥 重要", "测试一群", "测试二群", ""])
        top = view["sections"][0]["items"]
        self.assertEqual((top[0]["title"], top[0]["badge"]), ("🐛 c1 话题 1", {"text": "必看", "tone": "danger"}))
        self.assertTrue(top[0]["subtitle"].startswith("测试一群 · 很长的结论"))
        self.assertLessEqual(len(top[0]["subtitle"]), len("测试一群 · ") + LINE_MAX)
        self.assertEqual(len(top), 3)
        rest = view["sections"][1]["items"]
        self.assertEqual(len(rest), REST_SHOWN + 1 if len(rest) > REST_SHOWN else len(rest))
        self.assertTrue(all("subtitle" not in r for r in rest))
        flat = json.dumps(view, ensure_ascii=False)
        for gone in ("推荐回复", "简报", "待跟进", "要点", "条新消息"):
            self.assertNotIn(gone, flat)

    def test_long_groups_are_cut_with_a_way_in(self):
        self.fill("c1", [{}] * (REST_SHOWN + 5))
        rows = self.page()["sections"][1]["items"]
        self.assertEqual((len(rows), rows[-1]["title"], rows[-1]["action"]["push"]["state"]), (REST_SHOWN + 1, "还有 2 个", "group:c1"))

    def test_old_topics_show_their_news(self):
        self.fill("c1", [{"conclusion": "旧结论"}])
        self.press("seen_all")
        self.lark.say("c1", "甲", "定了")
        self.hub.model = lambda t: json.dumps({"request_id": parse_request(t)[0], "topics": [{"key": "T1", "emoji": "✅", "title": "c1 话题 1", "conclusion": "新结论", "news": "定在周五", "messages": ["m1"]}]})
        self.radar.refresh("c1")
        self.assertEqual(self.items(self.page())[0]["subtitle"], "测试一群 · 定在周五")

    def test_every_row_leads_somewhere_real(self):
        self.api.action("save_watch", {"watch": [{"name": "甲"}]})
        self.fill("c1", [{"value": "must", "matter": "影响你", "links": [{"url": "https://a.example.com/x", "title": ""}, {"url": "http://b.example.com/y", "title": "老站"}],
                          "watch": [{"person": "p1", "did": "提了问题", "points": ["观点"], "resources": []}]}])
        for lite, ui in ((self.lite, "group-radar-lite"), (Lite(self.api, "group-radar-panel"), "group-radar-panel")):
            seen, todo = set(), ["home", "groups"]
            while todo:
                state = todo.pop()
                if state not in seen:
                    seen.add(state)
                    pushes = [i["action"]["push"] for i in self.items(self.page(state, lite=lite)) if "push" in i.get("action", {})]
                    self.assertEqual({p["ui"] for p in pushes} - {ui}, set(), "必须写明在自己这一页里翻，否则会把左边的对话顶掉")
                    todo += [p["state"] for p in pushes]
            self.assertEqual({s.split(":")[0] for s in seen}, {"home", "groups", "group", "topic"})

    def test_delete_a_group_asks_first(self):
        self.fill()
        button = next(b for b in self.items(self.page("group:c1"), "button") if b["title"] == "删除这个群")
        self.assertIn("测试一群", button["action"]["confirm"])
        self.assertIn("不能恢复", button["action"]["confirm"])
        with mock.patch.object(self.radar, "running", return_value=True):
            busy = self.press(button["action"]["id"], "group:c1")
        self.assertIn("稍后再删", busy["toast"])
        self.assertNotIn("pop", busy, "没删成就留在这一页")
        self.assertTrue(self.press(button["action"]["id"], "group:c1")["pop"])
        self.assertEqual([c["id"] for c in self.store.chats()], ["c2"])

    def test_tabs_title_and_marks(self):
        self.fill()
        for state in ("home", "groups"):
            view = self.page(state)
            self.assertEqual((view["title"], [t["title"] for t in view["tabs"]["items"]]), ("认知空间 · 亲自水群，亲自回复", ["速览", "群聊"]))
        self.assertEqual(self.press("tab", tab="groups")["view"]["tabs"]["value"], "groups")
        self.assertEqual(self.press("tab", tab="../x")["view"]["tabs"]["value"], "home")
        self.assertEqual(self.page("topic:" + self.store.topics("c1")[0]["id"])["title"], "c1 话题 1", "详情页保留自己的标题")
        self.assertEqual(self.items(self.press("seen_all")["view"], "empty")[0]["title"], "没有新的要看")
        self.assertIn("view", self.press("whatever"))

    def test_the_main_page_knows_when_the_side_panel_is_open(self):
        """右侧栏开着时主页面收起大按钮：第一次画就通知页面，之后每分钟重画不再打扰。"""
        plugin, told = Plugin({}), []
        plugin.api, self.radar.changed = self.api, lambda: told.append(1)
        self.assertFalse(self.api.query("overview", {})["panel"])
        plugin.render("group-radar-lite")
        plugin.render("group-radar-card")
        self.assertFalse(self.api.query("overview", {})["panel"], "手机页和首页卡片不算")
        for _ in range(3):
            plugin.render("group-radar-panel")
        self.assertEqual((self.api.query("overview", {})["panel"], len(told)), (True, 1))
        with mock.patch("group_radar.api.time.monotonic", return_value=1e9):
            self.assertFalse(self.api.query("overview", {})["panel"], "关掉以后过一阵就恢复大按钮")


if __name__ == "__main__":
    unittest.main()
