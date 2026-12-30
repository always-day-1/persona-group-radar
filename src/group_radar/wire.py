"""Persona 扩展协议 1 的传输层：stdin/stdout 上每行一个 JSON。"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor


class RpcError(Exception):
    """返回给宿主的错误。message 给人看，不带正文、令牌。"""

    def __init__(self, message, code=""):
        super().__init__(message)
        self.message = message
        self.code = code


class Peer:
    def __init__(self, reader, writer, handle):
        self._reader = reader
        self._writer = writer
        self._handle = handle
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="rpc")
        self._ready = threading.Event()

    def serve(self):
        """一直读到宿主关闭 stdin。"""
        for line in self._reader:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if msg.get("method"):
                # 握手必须先于后续调用完成，否则紧跟着的请求会误报 not_initialized。
                if msg["method"] in ("manifest", "initialize"):
                    self._answer(msg)
                else:
                    self._pool.submit(self._answer, msg)
            elif msg.get("event"):
                self._pool.submit(self._event, msg)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _event(self, msg):
        try:
            self._handle(msg["event"], msg.get("params") or {})
        except Exception:  # 事件没有应答；处理失败不影响后续轮询兜底
            pass

    def _answer(self, msg):
        out = {"id": msg.get("id")}
        try:
            out["result"] = self._handle(msg["method"], msg.get("params") or {})
        except RpcError as e:
            out["error"] = {"message": e.message}
            if e.code:
                out["error"]["code"] = e.code
        except Exception as e:  # 只报类型，异常文本可能带群消息
            out["error"] = {"message": "内部错误（%s）" % type(e).__name__}
        self._write(out)

    def emit(self, event, params):
        self._write({"event": event, "params": params})

    def _write(self, msg):
        line = json.dumps(msg, ensure_ascii=False, separators=(",", ":")) + "\n"
        with self._lock:
            try:
                self._writer.write(line)
                self._writer.flush()
            except (BrokenPipeError, ValueError):
                pass
