"""扩展入口：协议握手，以及把页面的查询和动作转给 Api。"""
import json
import os
import sys

from .api import Api
from .defaults import NAME, SETTINGS, who
from .hub import HostEngine, HubClient
from .lite import PAGE as FALLBACK, PANEL, Lite
from .radar import Radar
from .source import LarkSource
from .store import Store
from .wire import Peer, RpcError

PROTOCOL = 1
PAGE = "group-radar"
CARD = "group-radar-card"
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_manifest(root=ROOT):
    with open(os.path.join(root, "persona-extension.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    # tags、icon 是只写在源码清单里的字段，回答宿主时要去掉。
    return {k: v for k, v in manifest.items() if k not in ("tags", "icon")}


class Plugin:
    def __init__(self, manifest, engine=None):
        self.manifest = manifest
        self.engine = engine
        self.peer = None
        self.radar = None
        self.api = None
        self.store = None

    def log(self, line):
        # stderr 会进宿主日志：只写状态，不写群名、人名和消息。
        print("group-radar: " + line, file=sys.stderr, flush=True)

    def changed(self):
        if self.peer is not None:
            self.peer.emit("ui.invalidate", {})

    def handle(self, method, params):
        if method == "manifest":
            return self.manifest
        if method == "initialize":
            return self.initialize(params)
        if self.api is None:
            raise RpcError("initialize first", "not_initialized")
        if method == "ping":
            return {}
        if method in ("agent.changed", "agent.finished", "event.agent.changed", "event.agent.finished"):
            if self.radar.engine is not None:
                self.radar.engine.wake()
            return {}
        if method in ("ui.render", "ui.action", "ui.query"):
            return self.ui(method, params)
        raise RpcError("unknown method " + method, "unknown_method")

    def initialize(self, params):
        if params.get("protocol") != PROTOCOL:
            raise RpcError("this program speaks extension protocol %d" % PROTOCOL, "wrong_protocol")
        if self.api is None:
            info, hub = params.get("extension") or {}, params.get("hub") or {}
            data_dir = info.get("data_dir") or os.environ.get("PERSONA_EXTENSION_DATA")
            if not data_dir:
                raise RpcError("no data directory", "invalid_params")
            os.makedirs(data_dir, mode=0o700, exist_ok=True)
            url, token = hub.get("url") or os.environ.get("PERSONA_HUB_URL"), hub.get("token") or os.environ.get("PERSONA_HUB_TOKEN")
            engine = self.engine or (HostEngine(HubClient(url, token)) if url and token else None)
            config = params.get("config") or {}
            self.store = Store(os.path.join(data_dir, "group-radar.db"), who(config))  # 改了设置宿主会重启插件，所以只读一次
            source = LarkSource(config.get("larkx_db") or SETTINGS["larkx_db"])
            self.radar = Radar(self.store, source, engine, data_dir, self.log, self.changed)
            self.api = Api(self.store, source, self.radar)
            self.radar.start()
        return {"protocol": PROTOCOL, "id": self.manifest["id"], "version": self.manifest["version"], "contributes": self.manifest["contributes"]}

    def ui(self, method, params):
        page = params.get("contribution")
        if page not in (PAGE, FALLBACK, PANEL, CARD):
            raise RpcError("no contribution " + str(page), "no_contribution")
        if method == "ui.render":
            return self.render(page, params)
        if page != PAGE:
            if method == "ui.action":
                return {"view": self.render(page)} if page == CARD else Lite(self.api, page).action(params)
            raise RpcError("unknown method " + method, "unknown_method")
        if method == "ui.query":
            return {"data": self.api.query(params.get("query"), params.get("params"))}
        try:
            out = self.api.action(params.get("action"), params.get("params") or params.get("values"))
        except RpcError as e:
            if e.code == "unknown_method":
                raise
            # 宿主只会把 RPC 错误翻译成“被拒绝”，原因要放在数据里页面才看得到。
            return {"data": {"ok": False, "message": e.message}}
        return {"data": {"ok": True, "message": out.get("toast", "")}}

    def render(self, page, params=None):
        """声明式视图：右侧栏、手机原生页和首页概览卡片。"""
        if page != CARD:
            if page == PANEL:
                self.api.panel_drawn()
            return Lite(self.api, page).render(params or {})
        if not self.api.query("overview", {})["groups"]:
            return {"sections": [{"items": [{"type": "empty", "title": "还没有监控的群", "detail": "打开%s添加。" % NAME}]}]}
        rows = [Lite.row(c, c["chat_name"]) for c in self.api.query("digest", {})["changes"][:4]]
        return {"sections": [{"items": [{k: v for k, v in r.items() if k not in ("key", "action")} for r in rows] or [{"type": "text", "text": "没有新的要看"}]}]}

    def close(self):
        if self.radar is not None:
            self.radar.close()
            self.store.close()


def main():
    stdin = open(sys.stdin.fileno(), encoding="utf-8", closefd=False)
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", closefd=False)
    sys.stdout = sys.stderr  # stdout 只给协议用
    plugin = Plugin(load_manifest())
    plugin.peer = Peer(stdin, stdout, plugin.handle)
    try:
        plugin.peer.serve()
    finally:
        plugin.close()
