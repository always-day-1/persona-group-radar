"""仅供联调：直接对接官方 `agy acp`（Agent Client Protocol），接口与 HostEngine 一致。

插件运行时不用这个文件，也不会把它打进安装包；线上由 Persona 宿主驱动同一个官方子命令。
登录、鉴权全部由 agy 自己处理，这里不读取任何凭据。
"""
import json
import queue
import subprocess
import threading
import time

from group_radar.hub import EngineError


class AcpEngine:
    def __init__(self, log=print):
        self.log = log
        self.stopping = threading.Event()
        self.proc = None
        self.loaded = set()
        self.replies = {}      # session -> [(seq, text)]
        self.chunks = {}
        self.cwds = {}
        self.models = {}
        self.turns = []        # 每次真实模型调用的记录
        self.permission_requests = 0
        self._id = 0
        self._waiting = {}
        self._lock = threading.Lock()
        self._starting = threading.Lock()

    def wake(self):
        pass

    def stop(self):
        self.stopping.set()
        self.kill()

    def kill(self):
        """结束 agy 进程。会话由 agy 落盘，下次用 session/resume 接着聊。"""
        if self.proc is not None:
            self.proc.terminate()
            self.proc.wait(10)
            self.proc = None
            self.loaded.clear()

    def _start(self):
        with self._starting:  # 两个群并行时只起一个 agy
            self._start_once()

    def _start_once(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        self.loaded.clear()
        self.proc = subprocess.Popen(["agy", "acp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        self._rpc("initialize", {"protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
                                 "clientInfo": {"name": "group-radar-e2e", "version": "0.1.0"}})

    def _write(self, msg):
        with self._lock:
            self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()

    def _rpc(self, method, params, timeout=60):
        with self._lock:
            self._id += 1
            key = self._id
            box = self._waiting[key] = queue.Queue()
        self._write({"id": key, "method": method, "params": params})
        try:
            out = box.get(timeout=timeout)
        except queue.Empty:
            raise EngineError("timeout", "agy 没有回应 " + method) from None
        if "error" in out:
            raise EngineError("bad_turn", "%s: %s" % (method, str(out["error"].get("message"))[:200]))
        return out.get("result") or {}

    def _read(self, proc):
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("method") == "session/update":
                p = msg["params"]
                update = p.get("update") or {}
                if update.get("sessionUpdate") == "agent_message_chunk" and p["sessionId"] in self.chunks:
                    self.chunks[p["sessionId"]].append((update.get("content") or {}).get("text") or "")
            elif msg.get("method") == "session/request_permission":
                self.permission_requests += 1
                self._write({"id": msg["id"], "result": {"outcome": {"outcome": "cancelled"}}})
            elif msg.get("method") and "id" in msg:
                self._write({"id": msg["id"], "error": {"code": -32601, "message": "not supported"}})
            elif msg.get("id") in self._waiting:
                self._waiting.pop(msg["id"]).put(msg)

    def create(self, settings, cwd, title, prompt, op_id):
        if settings["launcher"] != "agy":
            raise EngineError("config", "这个联调只会用 agy。")
        self._start()
        sid = self._rpc("session/new", {"cwd": cwd, "mcpServers": []})["sessionId"]
        self._rpc("session/set_model", {"sessionId": sid, "modelId": settings["model"]})
        self.loaded.add(sid)
        self.cwds[sid], self.models[sid], self.replies[sid] = cwd, settings["model"], []
        self._prompt(sid, prompt, "新建会话")
        return "local", sid

    def send(self, machine, session, text, op_id):
        self._start()
        how = "续聊"
        if session not in self.loaded:
            self._rpc("session/resume", {"sessionId": session, "cwd": self.cwds[session], "mcpServers": []})
            self.loaded.add(session)
            how = "重启 agy 后恢复同一会话续聊"
        self._prompt(session, text, how)

    def _prompt(self, sid, text, how):
        self.chunks[sid] = []
        clock = time.monotonic()
        out = self._rpc("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]}, 300)
        reply = "".join(self.chunks.pop(sid))
        seconds = time.monotonic() - clock
        self.replies[sid].append((len(self.replies[sid]) + 1, reply))
        self.turns.append({"session": sid, "how": how, "model": self.models[sid], "sent_chars": len(text), "reply_chars": len(reply),
                           "seconds": round(seconds, 1), "stop": out.get("stopReason"), "sent": text, "reply": reply})
        self.log("  %s %s 发 %d 字 收 %d 字 %.1fs" % (sid[:8], how, len(text), len(reply), seconds))

    def wait(self, machine, session, accept, after_seq=0, timeout=300):
        texts = [(s, t) for s, t in self.replies[session] if s > after_seq]
        for seq, text in reversed(texts):
            result = accept(text)
            if result is not None:
                return result, seq, len(text)
        raise EngineError("bad_reply", "回复里没有可用的 JSON")

    def working(self, machine, session):
        return False  # _prompt 等到回复才返回，不会有还在写的

    def machines(self):
        return [{"id": "local", "name": "本机", "online": True}]

    def inspect(self, machine, session):
        raise EngineError("gone", "没找到这个会话。")
