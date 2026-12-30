import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from helpers import FakeLark

ROOT = pathlib.Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "persona-extension.json").read_text(encoding="utf-8"))


class Program:
    """按宿主的方式启动真实程序，走 stdin/stdout。"""

    def __init__(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PERSONA_")}
        self.p = subprocess.Popen([str(ROOT / "bin" / "group-radar")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=env)
        self.n = 0

    def call(self, method, params=None):
        self.n += 1
        self.p.stdin.write(json.dumps({"id": self.n, "method": method, "params": params or {}}) + "\n")
        self.p.stdin.flush()
        while True:
            msg = json.loads(self.p.stdout.readline())
            if msg.get("id") == self.n:
                return msg

    def close(self):
        if self.p.stdin.closed:
            return self.p.returncode
        self.p.stdin.close()
        code = self.p.wait(5)
        self.err = self.p.stderr.read()
        self.p.stdout.close()
        self.p.stderr.close()
        return code


class Protocol(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lark = FakeLark(os.path.join(self.tmp.name, "larkx.db"))
        self.lark.chat("c1", "测试一群")
        self.lark.say("c1", "甲", "私密内容不能进日志")
        self.prog = Program()
        self.addCleanup(self.prog.close)

    def init(self, protocol=1):
        info = {"id": "group-radar", "version": MANIFEST["version"], "data_dir": os.path.join(self.tmp.name, "data")}
        return self.prog.call("initialize", {"protocol": protocol, "hub": {}, "extension": info, "config": {"larkx_db": self.lark.path}})

    def act(self, name, params):
        return self.prog.call("ui.action", {"contribution": "group-radar", "action": name, "params": params})["result"]["data"]

    def ask(self, name, params=None):
        return self.prog.call("ui.query", {"contribution": "group-radar", "query": name, "params": params or {}})["result"]["data"]

    def test_handshake_and_error_codes(self):
        self.assertEqual(self.prog.call("ping")["error"]["code"], "not_initialized")
        manifest = self.prog.call("manifest")["result"]
        self.assertEqual(manifest["id"], "group-radar")
        self.assertNotIn("tags", manifest)
        self.assertEqual(self.init(9)["error"]["code"], "wrong_protocol")
        self.assertEqual(self.init()["result"]["version"], MANIFEST["version"])
        self.assertEqual(self.prog.call("ping")["result"], {})
        self.assertEqual(self.prog.call("nope.nope")["error"]["code"], "unknown_method")
        self.assertEqual(self.prog.call("ui.render", {"contribution": "other"})["error"]["code"], "no_contribution")
        self.assertEqual(self.prog.close(), 0)

    def test_page_round_trip_without_hub_access(self):
        self.init()
        self.assertTrue(self.act("add_group", {"chat": "c1"})["ok"])
        self.assertFalse(self.act("save_settings", {"interval_s": 5})["ok"])
        self.assertTrue(self.ask("settings")["who"]["is_default"])
        self.assertEqual(self.prog.call("ui.action", {"contribution": "group-radar-panel", "action": "who"})["result"], {"open_url": "persona://settings/extensions/group-radar"})
        view = self.ask("overview")
        self.assertEqual((view["ready"], view["groups"][0]["name"]), (False, "测试一群"))
        for lite in ("group-radar-lite", "group-radar-panel", "group-radar-card"):
            self.assertIn("sections", self.prog.call("ui.render", {"contribution": lite})["result"])
        self.prog.close()
        self.assertNotIn("私密内容", self.prog.err)
        self.assertNotIn("测试一群", self.prog.err)

    def test_manifest_matches_the_shipped_page(self):
        code = "import sys; sys.path.insert(0, 'scripts'); import build, json; print(json.dumps(build.manifest()))"
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(out.stdout), MANIFEST, "页面改过之后要重新运行 scripts/build.py")


if __name__ == "__main__":
    unittest.main()
