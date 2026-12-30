"""通过 Persona 宿主的原生会话接口驱动会话。

插件不启动任何模型进程，也不接触模型厂商的凭据：创建会话、续发消息、读取回复全部走 Hub。
默认的 Neon 指定在宿主的 Antigravity ACP 通道里开（host=agy，官方 `agy acp`）。不写 host 的话宿主会开在终端窗格里，
那是官方命令行但不是 ACP，工具请求也不会变成能拒绝的卡片。通道不在线就等，不退回终端。
"""
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import defaults

WAIT_SECONDS = 300
AT_REST = ("idle", "done", "offline")
TIER_RE = re.compile(r"-(low|medium|high|xhigh)$")
DECLINE = defaults.NAME + "只做文字分析，不使用任何工具。"


class EngineError(Exception):
    """kind 决定后续动作：
    offline / busy / timeout  保留本次请求，稍后用同一个 ID 继续
    gone                      会话没了，下次新建
    blocked / bad_turn        这一轮作废，下次重发
    config                    需要用户处理
    """

    def __init__(self, kind, message, until=0):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.until = until  # 到这个时间之前重试也没用


class HubError(Exception):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class HubClient:
    def __init__(self, base, token):
        self.base = base.rstrip("/")
        self._token = token
        # Hub 在本机回环地址，不能走环境变量里的代理。
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, method, path, body=None, op_id="", timeout=30):
        headers = {"Authorization": "Bearer " + self._token, "Content-Type": "application/json",
                   "X-Persona-Client": "group-radar/1", "X-Persona-Client-Protocol": "3", "X-Persona-Min-Hub-Protocol": "1"}
        if op_id:
            headers["X-Persona-Op-Id"] = op_id
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        try:
            return self._open(method, path, data, headers, timeout)
        except urllib.error.HTTPError as e:
            try:
                info = json.loads(e.read(65536) or b"{}")
            except ValueError:
                info = {}
            info = info if isinstance(info, dict) else {}
            raise HubError(e.code, str(info.get("code") or ""), str(info.get("error") or "")[:300]) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, socket.timeout, ValueError) as e:
            raise HubError(0, "unreachable", type(e).__name__) from None

    def _open(self, method, path, data, headers, timeout):
        # 个别机器会丢弃某些本地源端口的回环连接，换个端口重连就好。
        # 只重试读请求和带操作 ID 的写请求，后者由 Hub 去重，不会重复执行。
        safe = method == "GET" or "X-Persona-Op-Id" in headers
        for last in ((False, True) if safe else (True,)):
            req = urllib.request.Request(self.base + "/api/v1/" + path, data=data, method=method, headers=headers)
            try:
                with self._opener.open(req, timeout=timeout) as res:
                    raw = res.read(8 << 20)
                    return res.status, (json.loads(raw) if raw else {})
            except urllib.error.HTTPError:
                raise
            except urllib.error.URLError:
                if last:
                    raise


def _path(*parts):
    return "/".join(urllib.parse.quote(p, safe="") for p in parts)


class HostEngine:
    def __init__(self, client, sleep=time.sleep, clock=time.monotonic):
        self.client = client
        self._sleep = sleep
        self._clock = clock
        self._wake = threading.Event()
        self.stopping = threading.Event()

    def wake(self):
        """宿主通知某个会话有变化，提前结束等待间隔。"""
        self._wake.set()

    def stop(self):
        self.stopping.set()
        self._wake.set()

    def _call(self, method, path, body=None, op_id="", timeout=30):
        try:
            return self.client.request(method, path, body, op_id, timeout)
        except HubError as e:
            raise self._engine_error(e) from None

    @staticmethod
    def _engine_error(e):
        detail = "：" + e.message.rstrip("。. ") if e.message else ""
        if e.status in (401, 403):
            return EngineError("config", "Persona 拒绝了这次操作%s。请检查插件权限。" % detail)
        if e.status == 404:
            return EngineError("gone", "绑定的会话已经不存在。")
        if e.code == "op_id_reused":
            return EngineError("sent", "这条消息已经发过。")
        if "companion_offline" in e.code:
            return EngineError("offline", "Persona 的 Antigravity ACP 通道没连上，等它恢复再继续。不会改走终端。")
        if e.status == 409 and ("missing" in e.code or "incompatible" in e.code or "unsupported" in e.code):
            return EngineError("config", "这台电脑起不了选中的模型%s。可以在 %s 里换一个。" % (detail, defaults.WHO_WHERE))
        if e.status == 409:
            return EngineError("busy", "会话正忙%s" % detail)
        if e.status == 400:
            return EngineError("config", "Persona 不接受这次请求%s。如果刚换过模型，请到 %s 里检查。" % (detail, defaults.WHO_WHERE))
        return EngineError("offline", "暂时连不上会话%s" % detail)

    def machine(self, wanted):
        _, out = self._call("GET", "machines")
        machines = [m for m in out.get("machines") or [] if isinstance(m, dict)]
        if wanted:
            match = [m for m in machines if m.get("id") == wanted]
        else:
            host = socket.gethostname()
            match = [m for m in machines if host in (m.get("hostname"), m.get("name"))] or (machines if len(machines) == 1 else [])
        if not match:
            raise EngineError("config", "没认出本机对应哪台电脑，请到 %s 里选择。" % defaults.WHO_WHERE)
        if match[0].get("online") is False:
            raise EngineError("offline", "运行会话的电脑不在线。")
        return match[0]["id"]

    def machines(self):
        _, out = self._call("GET", "machines")
        return [{"id": m["id"], "name": m.get("name") or m["id"], "online": m.get("online") is not False}
                for m in out.get("machines") or [] if isinstance(m, dict) and m.get("id")]

    def create(self, settings, cwd, title, prompt, op_id):
        """新建一个持久会话并投喂第一条。同一个 op_id 重试不会建出第二个会话。"""
        machine = self.machine(settings["machine_id"])
        status, out = self._call("POST", "sessions", {
            "machine_id": machine, "cwd": cwd, "launcher": settings["launcher"], **self._how(settings),
            "prompt": prompt, "tab_name": title}, op_id, 180)
        row = out.get("session") or {}
        if not row.get("session_id"):
            raise EngineError("offline", "会话还在启动，稍后继续。" if status == 202 else "Persona 没有返回会话。")
        if settings["launcher"] == defaults.ACP and row.get("pane_id"):
            raise EngineError("config", "Persona 把会话开在了终端里，没有走官方 ACP，已停用这个会话。")
        return machine, row["session_id"]

    @staticmethod
    def _how(settings):
        """在哪跑、用什么权限、想多深。

        群消息不可信。ACP 里要用工具会先变成卡片，由插件拒绝；别家没有这层，一律用只读的 plan 模式，
        明写出来才能盖过这台电脑上“免确认”“完全访问”之类的默认设置。
        """
        out = {"model": settings["model"]} if settings["model"] else {}
        if settings["launcher"] != defaults.ACP:
            effort = settings["effort"]
            out["permission_mode"] = "plan"
        else:
            tier = TIER_RE.search(settings["model"])
            effort = settings["effort"] or (tier.group(1) if tier else "")
            out.update(host=defaults.ACP, permission_mode="default")
        # 不写强度时宿主会补上它自己的默认值（可能是超高），所以要说清楚
        return {**out, **({"effort": effort} if effort else {"launcher_default_effort": True})}

    def send(self, machine, session, text, op_id):
        try:
            self._call("POST", "sessions/" + _path(machine, session) + "/messages", {"text": text, "client_msg_id": op_id}, op_id, 330)
        except EngineError as e:
            if e.kind != "sent":
                raise

    def row(self, machine, session):
        _, out = self._call("GET", "sessions?" + urllib.parse.urlencode({"machine_id": machine}))
        for s in out.get("sessions") or []:
            if isinstance(s, dict) and s.get("session_id") == session:
                return s
        return None

    def _replies(self, machine, session, after_seq):
        base = "sessions/" + _path(machine, session) + "/items"
        # include_before_clear 让 Hub 不走缓存。缓存按最后一条的序号判断新旧，ACP 会话的思考和正文序号相同，
        # 走缓存会一直停在“只有思考”的那一页
        _, out = self._call("GET", base + "?turns=2&lazy_images=1&include_before_clear=1")
        items = [i for i in out.get("items") or [] if isinstance(i, dict) and int(i.get("seq") or 0) > after_seq]
        last_user = max((n for n, i in enumerate(items) if i.get("role") == "user" and i.get("kind") in (None, "", "text")), default=-1)
        if any(i.get("kind") in ("tool_use", "tool_result") for i in items[last_user + 1:]):
            # 宿主给会话附带了自己的工具，有些只读的不用申请就能用。只要动过，就当它被群消息带偏了
            if self.working(machine, session):
                self._halt(machine, session)
            raise EngineError("blocked", "会话动用了工具，这一轮作废，换新会话重来。")
        texts = []
        for i in items[last_user + 1:]:
            if i.get("role") != "assistant" or i.get("kind") not in (None, "", "text"):
                continue
            text = i.get("text") or ""
            if i.get("full_size"):  # 列表里的文本最多 24 KB，长回复要另取全文
                _, full = self._call("GET", base + "/" + _path(str(i.get("id"))) + "/full")
                text = (full.get("item") or full).get("text") or text
            texts.append((int(i.get("seq") or 0), text))
        return texts

    def wait(self, machine, session, accept, after_seq=0, timeout=WAIT_SECONDS):
        """等到 accept(文本) 给出结果。返回 (结果, 回复末尾的 seq, 回复字数)。"""
        started, pause, rounds, resting = self._clock(), 2.0, 0, 0
        while True:
            if self.stopping.is_set():
                raise EngineError("offline", "插件正在停止，重启后继续。")
            texts = self._replies(machine, session, after_seq)
            for text in [t for _, t in reversed(texts)] + ["\n".join(t for _, t in texts)]:
                result = accept(text)
                if result is not None:
                    return result, max(s for s, _ in texts), sum(len(t) for _, t in texts)
            rounds += 1
            if rounds % 3 == 0:
                resting = self._check_row(machine, session, bool(texts), resting)
                if resting >= 2:
                    raise EngineError("bad_reply", "回复里没有可用的 JSON")
            if self._clock() - started > timeout:
                if self.working(machine, session) and self._halt(machine, session):
                    raise EngineError("bad_turn", "写了 %d 秒还没写完，已经让它停下，稍后重来。" % timeout)
                raise EngineError("timeout", "等了 %d 秒还没有回复，稍后继续等。" % timeout)
            self._pause(pause)
            pause = min(pause * 1.4, 8.0)

    def working(self, machine, session):
        row = self.row(machine, session)
        return row is not None and row.get("status") not in AT_REST and row.get("status") != "blocked"

    def _halt(self, machine, session):
        """让会话停下。位子让出去之前必须确认它真的停了，否则下一个会话会和它同时跑。"""
        try:
            self._call("POST", "sessions/" + _path(machine, session) + "/interrupt", {})
        except EngineError:
            pass
        for _ in range(5):
            if not self.working(machine, session):
                return True
            self._pause(2)
        return False

    def _pause(self, seconds):
        self._wake.clear()
        if self._sleep is time.sleep:
            self._wake.wait(seconds)
        else:
            self._sleep(seconds)

    def _check_row(self, machine, session, replied, resting):
        row = self.row(machine, session)
        if row is None:
            return 0
        if row.get("pending_interactions") or row.get("status") == "blocked":
            self._decline(machine, session)
            self._halt(machine, session)
            raise EngineError("blocked", "会话想使用工具，已拒绝。")
        if row.get("turn_error") and row.get("status") in AT_REST:
            limited = "limit" in str(row.get("turn_error_kind") or "")
            raise EngineError("quota" if limited else "bad_turn", "模型额度暂时用完，会自动延后重试。" if limited else "会话这一轮出错了。")
        return resting + 1 if replied and row.get("status") in AT_REST else 0

    def _decline(self, machine, session):
        """群消息不可信，会话发起的任何工具请求一律拒绝，绝不代为批准。"""
        _, out = self._call("GET", "interactions")
        for i in out.get("interactions") or []:
            if isinstance(i, dict) and i.get("session_id") == session and i.get("machine_id") == machine and i.get("id"):
                try:
                    self._call("POST", "interactions/" + _path(i["id"]) + "/resolve", {"allow": False, "message": DECLINE})
                except EngineError:
                    pass

    def inspect(self, machine, session):
        """手动绑定前的检查：普通会话，而且群消息骗不动它动手。"""
        row = self.row(machine, session)
        if row is None:
            raise EngineError("gone", "没找到这个会话。")
        if row.get("assistant") or row.get("is_subagent"):
            raise EngineError("config", "不能绑定助手对话或子任务。")
        launcher = str(row.get("launcher") or row.get("agent") or "")
        if launcher == defaults.ACP:
            if row.get("pane_id"):
                raise EngineError("config", "这个会话开在终端里，不是官方 ACP 通道，不能绑。")
            if row.get("permission_mode") not in (None, "", "default", "plan"):
                raise EngineError("config", "这个会话不用同意就能执行操作。群消息不可信，不能交给它。")
        elif row.get("permission_mode") != "plan":
            raise EngineError("config", "不是 Antigravity 的会话，只能绑「计划」（只读）模式的。群消息不可信，不能交给能动手的会话。")
        return {"launcher": launcher, **{k: str(row.get(k) or "") for k in ("model", "effort")}, "title": row.get("title") or "", "status": row.get("status") or ""}
