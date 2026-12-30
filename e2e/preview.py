"""本机预览：只监听 127.0.0.1，用联调产出的虚构数据打开真实页面。

用法：python3 e2e/preview.py <联调输出目录> [端口]
页面拿到的 window.persona 按宿主的规则模拟：一次可信点击只放行一个动作、动作 16 KiB、查询 64/512 KiB、10 秒 8 个动作。
"""
import json
import pathlib
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "src")]

from group_radar.main import PAGE, Plugin, load_manifest  # noqa: E402

WEB = HERE.parent / "web" / "privileged" / PAGE
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; img-src data:; connect-src 'self'"
BRIDGE = """(() => {
  let click = null;
  addEventListener('click', e => { click = e.isTrusted && navigator.userActivation?.isActive ? e : null; }, true);
  const bytes = v => new TextEncoder().encode(JSON.stringify(v ?? null)).length;
  const call = async (kind, name, params) => {
    const res = await fetch('/rpc', {method: 'POST', body: JSON.stringify({kind, name, params: params ?? {}})});
    if (!res.ok) throw new Error('Request declined');
    return res.json();
  };
  const gesture = () => { if (!click || !click.eventPhase) throw new Error('User gesture required'); click = null; };
  const asked = new URLSearchParams(location.search), dark = asked.get('dark') === '1';
  // host=app：注入手机 App 的真实配色。那里的 accent-ink 是强调色底上的字，和网页端含义相反
  const tokens = 'page canvas surface inset hover ink ink-2 ink-3 border border-strong accent accent-ink green red'.split(' ');
  const app = dark ? '0f0f11 0f0f11 18181b 232327 2a2a2f f0f0f2 a1a1aa 6c6c74 27272b 36363c 729ad1 111113 5da590 dc8671' : 'ffffff f6f6f4 f6f6f4 ecece8 e4e4df 18181b 6e6e75 9a9aa2 e6e6e2 d6d6d0 3b6399 ffffff 397867 bf6550';
  if (asked.get('host') === 'app') app.split(' ').forEach((hex, i) => document.documentElement.style.setProperty('--p-' + tokens[i], '#' + hex));
  window.copied = [];
  window.persona = Object.freeze({
    theme: {dark, vars: {}, subscribe: () => () => {}},
    data: {query: async (n, p) => { if (bytes(p) > 65536) throw new Error('Request declined'); return call('query', n, p); }},
    actions: {invoke: (n, p) => new Promise((ok, no) => { gesture(); if (bytes(p) > 16384) throw new Error('Request declined'); call('action', n, p).then(ok, no); })},
    clipboard: {copy: t => new Promise(ok => { gesture(); window.copied.push(t); ok({protectedCopyApplied: true}); })},
    events: {subscribe: () => () => {}},
  });
})();"""


def serve(plugin, port):
    recent = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, kind, body):
            self.send_response(status)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            name = self.path.split("?")[0].strip("/") or "index.html"
            if name == "preview-bridge.js":
                return self._send(200, "text/javascript", BRIDGE.encode())
            path = WEB / name
            if path.parent != WEB or not path.is_file():
                return self._send(404, "text/plain", b"not found")
            body = path.read_bytes()
            if name == "index.html":
                body = body.replace(b"<head>", b'<head><script src="/preview-bridge.js"></script>', 1)
            self._send(200, TYPES.get(path.suffix, "application/octet-stream"), body)

        def do_POST(self):
            msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            params = {"contribution": PAGE, "params": msg["params"]}
            try:
                if msg["kind"] == "query":
                    out = plugin.handle("ui.query", {**params, "query": msg["name"]})["data"]
                    limit = 512 * 1024
                else:
                    now = time.time()
                    recent[:] = [t for t in recent if now - t < 10]
                    if len(recent) >= 8:
                        raise ValueError("rate limited")
                    recent.append(now)
                    if msg["name"] not in ALLOWED:
                        raise ValueError("not in allowed_actions")
                    out = plugin.handle("ui.action", {**params, "action": msg["name"]})
                    limit = 16 * 1024
                body = json.dumps(out, ensure_ascii=False).encode()
                if len(body) > limit:
                    raise ValueError("reply too large")
            except Exception as e:
                print("declined", msg["name"], type(e).__name__, e, file=sys.stderr, flush=True)
                return self._send(403, "application/json", b"{}")
            self._send(200, "application/json", body)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print("http://127.0.0.1:%d/" % server.server_address[1], flush=True)
    server.serve_forever()


if __name__ == "__main__":
    base = pathlib.Path(sys.argv[1]).resolve()
    manifest = load_manifest()
    bundle = next(u for u in manifest["contributes"]["ui"] if u["id"] == PAGE)["web_bundle"]
    ALLOWED = set(bundle["allowed_actions"])
    plugin = Plugin(manifest)
    # 预览不带会话引擎，也不启动调度，只看界面和本地配置读写。
    from group_radar.api import Api
    from group_radar.radar import Radar
    from group_radar.source import LarkSource
    from group_radar.store import Store
    store = Store(str(base / "data" / "group-radar.db"))
    source = LarkSource(str(base / "larkx.db"))
    plugin.store, plugin.radar = store, Radar(store, source, None, str(base / "data"))
    plugin.api = Api(store, source, plugin.radar)
    serve(plugin, int(sys.argv[2]) if len(sys.argv) > 2 else 0)
