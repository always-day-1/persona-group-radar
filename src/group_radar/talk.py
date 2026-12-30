"""和一个持久会话问答一次：选会话、投喂、等回复、最多修正一次。

所有模型调用都从这里过，全局一次只跑一个，两次之间留空档。额度用完或被限流时，所有群一起停。
"""
import hashlib
import os
import threading
import time
import uuid

from . import defaults, parse, prompt
from .hub import EngineError

ROLL_AFTER_FAULTS = 2
PAUSE_SECONDS = 10  # 上一个会话跑完到下一个开始，至少隔这么久
BACKOFF = (300, 600, 1200, 2400, 3600)
KEEP_PENDING = ("offline", "busy", "timeout")
# 会话本身有问题才计入换新；Hub 离线、忙、额度用完都不是会话的错。
FAULTS = ("timeout", "blocked", "bad_turn", "bad_reply")


def after_failure(state, e, now):
    """失败后要记下的状态。间隔逐次拉长；额度用完直接等一小时。"""
    fails = state["fails"] + 1
    delay = BACKOFF[-1] if e.kind == "quota" else BACKOFF[min(fails, len(BACKOFF)) - 1]
    return {"error": e.message, "fails": fails, "retry_at": e.until or now + delay, "faults": state["faults"] + (e.kind in FAULTS)}


class Talk:
    def __init__(self, store, engine, data_dir, now=time.time):
        self.store = store
        self.engine = engine
        self.data_dir = data_dir
        self.now = now
        self.pause = PAUSE_SECONDS
        self._turn = threading.Lock()  # 全局唯一的位子
        self._ended = None

    def _enter(self, key, launcher, settings):
        """占到位子之后、真正调用之前的最后几道检查。任何一道没过都是零调用。"""
        if launcher != defaults.ACP and settings["route_ok"] != launcher:
            raise EngineError("config", "「%s」不是默认的官方 ACP 通道，可能走中转或 API。请到 设置 › 运行 里确认能不能用，确认前不会发送任何群消息。" % launcher)
        hold = self.store.state("hold")
        if hold.get("launcher") == launcher and self.now() < hold["until"]:
            raise EngineError("quota", "模型额度用完或被限流，所有群一起停到 %s，这期间不发请求。" % time.strftime("%H:%M", time.localtime(hold["until"])), hold["until"])
        if any(self.engine.working(*s) for s in self.store.in_flight(key)):
            raise EngineError("busy", "上一个会话还没跑完，等它结束再继续。")
        rest = self.pause - (time.monotonic() - self._ended) if self._ended is not None else 0
        if rest > 0 and self.engine.stopping.wait(rest):
            raise EngineError("offline", "插件正在停止，重启后继续。")

    def cwd(self, key):
        """每个会话一个空目录，会话在里面看不到任何项目文件。"""
        path = os.path.join(self.data_dir, "sessions", hashlib.sha256(key.encode()).hexdigest()[:12])
        os.makedirs(path, mode=0o700, exist_ok=True)
        return path

    def usable(self, key, faults, sent_to, limits, who):
        """当前会话还能不能继续用。返回 (会话或 None, 换新原因)。"""
        s = self.store.session(key)
        if s is None:
            return None, ""
        if faults >= ROLL_AFTER_FAULTS:
            return None, "连续 %d 次没给出可用结果，自动换新" % faults
        if sent_to == s["session"]:
            return s, ""
        if s["launcher"] == defaults.ACP and s["route"] != "acp":
            return None, "改走官方 ACP 通道"
        turns, chars = limits
        if s["turns"] >= turns:
            return None, "达到 %d 轮，自动换新" % s["turns"]
        if s["chars"] >= chars:
            return None, "累计 %d 字，自动换新" % s["chars"]
        if s["bound_by"] == "auto" and any(s[k] != who[k] for k in ("launcher", "model", "effort")):
            return None, "换了模型"
        return s, ""

    def ask(self, key, title, settings, limits, faults, pending, rule_text, compose, check, save, calls, gaps=lambda result: ""):
        """返回 check 认可的结果。

        pending 带 request_id 和 sent_to，由 save 落库，中断后能接着等同一条回复；
        compose(opening, resend) 给出要发的文本；gaps(结果) 说出结果还缺什么，缺了会要求补一次。
        """
        if self.engine is None:
            raise EngineError("config", "还没有拿到 Persona 的会话权限。")
        with self._turn:
            session, why = self.usable(key, faults, pending.get("sent_to"), limits, settings)
            launcher = session["launcher"] if session else settings["launcher"]
            self._enter(key, launcher, settings)
            try:
                return self._ask(key, title, settings, session, why, pending, rule_text, compose, check, save, calls, gaps)
            except EngineError as e:
                if e.kind == "quota":
                    e.until = self.now() + BACKOFF[-1]
                    self.store.save_state("hold", {"launcher": launcher, "until": e.until})
                raise
            finally:
                self._ended = time.monotonic()

    def _ask(self, key, title, settings, session, why, pending, rule_text, compose, check, save, calls, gaps):
        request_id, digest = pending["request_id"], prompt.rules_hash(rule_text)
        save(pending=pending)
        opening = session is None or session["turns"] == 0
        text = compose(opening, opening or session["rules_hash"] != digest)
        if session is not None and pending.get("sent_to") == session["session"]:
            machine, sid = session["machine"], session["session"]  # 上次已送达，只是没等到回复：继续等，不重发
        else:
            calls[0] += 1
            if session is None:
                machine, sid = self.engine.create(settings, self.cwd(key), title, text, request_id)
                self.store.bind_session(key, machine, sid, settings, why=why)
                save(faults=0)
            else:
                machine, sid = session["machine"], session["session"]
                self.engine.send(machine, sid, text, str(uuid.uuid5(uuid.UUID(request_id), sid)))
            with self.store.tx():
                self.store.count_turn(key, len(text), digest)
                save(pending={**pending, "sent_to": sid})

        def read(after_seq):
            data, seq, size = self.engine.wait(machine, sid, lambda t: parse.extract(t, request_id), after_seq)
            self.store.count_chars(key, size)
            return data, seq

        result, seq, problem = None, 0, ""
        try:
            data, seq = read(0)
            result = check(data)
            problem = gaps(result)
        except parse.ParseError as e:
            problem = str(e)
        except EngineError as e:
            if e.kind != "bad_reply":
                raise
            problem = e.message
        if problem:
            result = self._repair(key, machine, sid, request_id, problem, read, seq, calls, check) or result
        if result is None:
            raise EngineError("bad_reply", "回复格式不对，修正一次后仍不可用。已有内容保持原样。")
        return result

    def _repair(self, key, machine, sid, request_id, problem, read, seq, calls, check):
        """每批最多修正一次，避免在坏回复上反复消耗额度。"""
        text = prompt.repair(request_id, problem)
        calls[0] += 1
        self.engine.send(machine, sid, text, str(uuid.uuid5(uuid.UUID(request_id), "repair")))
        self.store.count_turn(key, len(text))
        try:
            data, _ = read(seq)
            return check(data)
        except parse.ParseError:
            return None
        except EngineError as e:
            if e.kind in ("bad_reply", "timeout"):
                return None
            raise
