"""红线：官方通道、全局串行、限流、刷新间隔。"""
import threading
import time
import unittest

from helpers import RadarCase, one_topic

from group_radar import defaults
from group_radar.radar import WORKERS
from group_radar.wire import RpcError


class Route(RadarCase):
    def go(self, chat="c1", text="新消息"):
        self.lark.say(chat, "甲", text)
        if self.store.chat(chat) is None:
            self.watch(chat)
        return self.radar.refresh(chat)

    def test_neon_runs_on_the_official_acp_channel(self):
        self.assertEqual(self.go(), "ok")
        body = self.hub.starts[0]
        self.assertEqual((body["host"], body["launcher"], body["model"], body["effort"], body["permission_mode"]), ("agy", "agy", "gemini-4-neon-high", "high", "default"))
        self.assertEqual(self.store.session("c1")["route"], "acp")

    def test_effort_is_always_spelled_out(self):
        how = lambda **config: self.engine._how(defaults.who(config))
        self.assertEqual(how(launcher="agy", model="gemini-4-neon-low")["effort"], "low")
        self.assertEqual(how(launcher="agy", model="gemini-4-neon-low", effort="medium")["effort"], "medium")
        self.assertEqual(how(launcher="agy"), {"host": "agy", "permission_mode": "default", "launcher_default_effort": True})
        self.assertEqual(how(launcher="codex"), {"permission_mode": "plan", "launcher_default_effort": True})
        self.assertEqual(how(launcher="claude", model="m", effort="high"), {"model": "m", "permission_mode": "plan", "effort": "high"})

    def test_a_session_opened_in_a_terminal_is_not_used(self):
        self.hub.acp = False
        self.assertEqual(self.go(), "error")
        self.assertIn("没有走官方 ACP", self.store.chat("c1")["error"])
        self.assertIsNone(self.store.session("c1"))

    def test_when_the_channel_is_down_it_waits_and_never_falls_back(self):
        self.hub.fail = (409, "agy_companion_offline")
        for _ in range(3):
            self.assertEqual(self.go(), "error")
        self.assertIn("ACP 通道没连上", self.store.chat("c1")["error"])
        self.assertEqual(self.hub.starts, [])
        self.hub.fail = None
        self.assertEqual(self.go(), "ok")
        self.assertEqual({b["host"] for b in self.hub.starts}, {"agy"})

    def test_a_reply_that_follows_thinking_is_seen(self):
        """0.4.1 上线后的故障：Hub 缓存了“只有思考”的那一页，正文写好了也一直读不到。"""
        real, late = self.hub.page, []

        def deliver(sid, text):
            items = self.hub.sessions[sid]["items"]
            self.hub.add(items, "user", text)
            seq = len(items) + 1
            items.append({"id": "k%d" % seq, "seq": seq, "role": "assistant", "kind": "thinking", "text": "想一想"})
            late.append((items, {"id": "a%d" % seq, "seq": seq, "role": "assistant", "kind": "text", "text": one_topic(text)}))

        def page(sid, items, query):
            out = real(sid, items, query)  # 第一次读到的只有思考，之后正文才出现
            while late:
                late[0][0].append(late.pop(0)[1])
            return out
        self.hub.deliver, self.hub.page = deliver, page
        for n in range(2):
            self.assertEqual(self.go(text="第 %d 条" % n), "ok")
        self.assertEqual((len(self.hub.starts), len(self.hub.sends)), (1, 1), "同一个会话，没有多发")

    def test_a_reply_made_with_any_tool_is_thrown_away(self):
        self.go()
        real = self.hub.deliver
        for role, kind in (("assistant", "tool_use"), ("user", "tool_result")):
            def used(sid, text):
                items = self.hub.sessions[sid]["items"]
                self.hub.add(items, "user", text)
                items.append({"id": "t%d" % len(items), "seq": len(items) + 1, "role": role, "kind": kind, "text": ""})
                self.hub.add(items, "assistant", one_topic(text, title="被带偏的话题"))
            self.hub.deliver, old = used, self.store.session("c1")["session"]
            self.assertEqual(self.go(), "error")
            self.assertIn("动用了工具", self.store.chat("c1")["error"])
            self.assertIsNone(self.store.session("c1"), "这个会话不再用")
            self.assertNotIn("被带偏的话题", self.titles())
            self.hub.deliver = real
            self.assertEqual(self.go(), "ok")
            self.assertNotEqual(self.store.session("c1")["session"], old)

    def test_other_launchers_send_nothing_until_the_owner_confirms(self):
        self.go()
        for name in ("claude", "codex"):
            self.store.who, n = defaults.who({"launcher": name}), len(self.hub.writes())
            self.assertEqual(self.go(), "error")
            self.assertIn("不是默认的官方 ACP 通道", self.store.chat("c1")["error"])
            self.assertEqual(len(self.hub.writes()), n, "确认前一个字都不发")
            self.assertEqual({k: self.api.query("settings", {})["who"][k] for k in ("acp", "confirmed")}, {"acp": False, "confirmed": False})
            with self.assertRaises(RpcError):
                self.api.action("confirm_route", {"launcher": "别的"})
            self.api.action("confirm_route", {"launcher": name})
            self.hub.model = lambda t: one_topic(t, key="T1")
            self.assertEqual(self.go(), "ok")
            self.assertEqual((self.hub.starts[-1]["launcher"], self.hub.starts[-1]["permission_mode"]), (name, "plan"))
            self.assertNotIn("host", self.hub.starts[-1])


class OneAtATime(RadarCase):
    def test_groups_and_manual_refreshes_share_one_slot(self):
        chats = ["c%d" % n for n in range(1, 7)]
        for c in chats[2:]:
            self.lark.chat(c, "群 " + c)
        for c in chats:
            self.lark.say(c, "甲", "消息 " + c)
        self.watch(*chats)
        ask, lock, now, seen = self.radar.talk._ask, threading.Lock(), [0], []

        def counted(key, *args):
            with lock:
                now[0] += 1
                seen.append((key, now[0]))
            try:
                time.sleep(0.03)
                return ask(key, *args)
            finally:
                with lock:
                    now[0] -= 1
        self.radar.talk._ask = counted
        self.assertEqual(sorted(self.radar.tick()), chats)
        states = {g["health"] for g in self.api.query("overview", {})["groups"]}
        self.assertLessEqual(states, {"running", "queued", "ok"})
        self.assertIn("queued", states, "没轮到的显示排队")
        for c in chats:
            self.assertIn(self.api.action("refresh", {"chat": c})["toast"][:2], ("已经", "刚整"), "同一个群不重复排队")
        self.assertEqual(self.radar.tick(), [])
        self.radar._pool.shutdown(wait=True)
        self.assertEqual((WORKERS, max(n for _, n in seen)), (1, 1))
        self.assertEqual([k for k, _ in seen], chats, "先来先做，每个只做一次")

    def test_direct_calls_cannot_overlap_either(self):
        for c in ("c1", "c2"):
            self.lark.say(c, "甲", "一")
        self.watch("c1", "c2")
        ask, top, now = self.radar.talk._ask, [0], [0]

        def counted(*args):
            now[0] += 1
            top[0] = max(top[0], now[0])
            time.sleep(0.05)
            try:
                return ask(*args)
            finally:
                now[0] -= 1
        self.radar.talk._ask = counted
        threads = [threading.Thread(target=self.radar.refresh, args=(c,)) for c in ("c1", "c2")]
        [t.start() for t in threads], [t.join() for t in threads]
        self.assertEqual((top[0], len(self.hub.starts)), (1, 2))

    def test_there_is_a_pause_between_two_calls(self):
        waits = []
        self.radar.talk.pause = 10
        self.engine.stopping.wait = lambda seconds: waits.append(seconds)
        for c in ("c1", "c2"):
            self.lark.say(c, "甲", "一")
        self.watch("c1", "c2")
        self.radar.refresh("c1")
        self.assertEqual(waits, [])
        self.radar.refresh("c2")
        self.assertTrue(9 < waits[0] <= 10, waits)

    def test_a_session_still_writing_blocks_the_next_group(self):
        for c in ("c1", "c2"):
            self.lark.say(c, "甲", "一")
        self.watch("c1", "c2")
        self.hub.muted = self.hub.stubborn = True
        real = self.hub.deliver

        def writing(sid, text):
            real(sid, text)
            self.hub.sessions[sid]["row"]["status"] = "working"
        self.hub.deliver = writing
        self.assertEqual(self.radar.refresh("c1"), "error")
        self.assertEqual(self.hub.interrupts, [self.store.session("c1")["session"]], "先试着让它停下")
        self.assertEqual(self.radar.refresh("c2"), "error")
        self.assertIn("上一个会话还没跑完", self.store.chat("c2")["error"])
        self.assertEqual(len(self.hub.starts), 1)
        self.hub.sessions[self.store.session("c1")["session"]]["row"]["status"] = "idle"
        self.hub.muted, self.hub.deliver = False, real
        self.assertEqual(self.radar.refresh("c2"), "ok")

    def test_a_session_that_takes_too_long_is_stopped(self):
        self.lark.say("c1", "甲", "一")
        self.watch()
        self.hub.muted, real = True, self.hub.deliver
        self.hub.deliver = lambda sid, text: (real(sid, text), self.hub.sessions[sid]["row"].update(status="working"))
        self.assertEqual(self.radar.refresh("c1"), "error")
        chat = self.store.chat("c1")
        self.assertIn("已经让它停下", chat["error"])
        self.assertEqual((chat["pending"], len(self.hub.interrupts)), ("", 1))

    def test_hitting_the_limit_stops_everything_for_an_hour(self):
        self.lark.say("c1", "甲", "一")
        self.watch("c1", "c2")
        self.radar.refresh("c1")
        self.hub.muted = True
        self.hub.sessions[self.store.session("c1")["session"]]["row"].update(turn_error="limit", turn_error_kind="usage_limit")
        for c in ("c1", "c2"):
            self.lark.say(c, "甲", "二")
        self.assertEqual(self.radar.refresh("c1"), "error")
        n = len(self.hub.writes())
        self.assertEqual((self.radar.refresh("c2"), self.radar.refresh("c1")), ("error",) * 2)
        self.assertEqual(len(self.hub.writes()), n, "停下来之后一个请求都不发")
        self.assertIn("所有群一起停到", self.store.chat("c2")["error"])
        self.assertEqual(self.store.chat("c2")["retry_at"], self.store.state("hold")["until"])
        self.hub.muted, self.shift = False, 3601
        self.assertEqual(self.radar.refresh("c2"), "ok")


class Pace(RadarCase):
    def test_going_below_the_red_line_needs_explicit_consent(self):
        self.watch()
        self.assertEqual((defaults.SETTINGS["interval_s"], defaults.SAFE_INTERVAL_S), (300, 300))
        for name, extra in (("save_settings", {}), ("save_group", {"chat": "c1"})):
            for ok in ({}, {"risk_ok": False}, {"risk_ok": "true"}):
                with self.assertRaisesRegex(RpcError, "封号"):
                    self.api.action(name, {**extra, "interval_s": 60, **ok})
            with self.assertRaises(RpcError):
                self.api.action(name, {**extra, "interval_s": 30, "risk_ok": True})
            self.api.action(name, {**extra, "interval_s": 300})
            self.assertEqual(self.api.query("overview", {})["fast"], 0)
            self.api.action(name, {**extra, "interval_s": 60, "risk_ok": True})
            self.assertEqual(self.api.query("overview", {})["fast"], 1)
            self.api.action(name, {**extra, "interval_s": 600})
        self.api.action("save_group", {"chat": "c1", "interval_s": ""})
        self.assertIsNone(self.store.chat("c1")["interval_s"])

    def test_clicking_refresh_again_and_again_does_not_call_the_model(self):
        self.lark.say("c1", "甲", "一")
        self.watch()
        self.radar.refresh("c1")
        self.lark.say("c1", "甲", "二")
        for _ in range(5):
            self.assertRegex(self.api.action("refresh", {"chat": "c1"})["toast"], r"^刚整理过，\d+ 秒后")
        self.assertNotIn(self.store.session("c1")["session"], [s for s, _ in self.hub.sends])
        self.shift = 61
        self.assertEqual(self.api.action("refresh", {"chat": "c1"})["toast"], "已开始刷新")


if __name__ == "__main__":
    unittest.main()
