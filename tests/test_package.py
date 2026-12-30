"""安装前自查：把宿主安装器会拒收的情况提前拦在单测里。

规则移植自 nwverse/persona 的 server/internal/extension/web_bundle_scan.go 和 web_bundle.go。
设置 PERSONA_SCHEMA_DIR 指向 persona 仓的 schema/extension 时，另外用官方 JSON Schema 校验清单和简版页面。
"""
import hashlib
import json
import pathlib
import re
import time
import unittest

from helpers import SCHEMAS, RadarCase, validate

from group_radar import defaults
from group_radar.main import Plugin

ROOT = pathlib.Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "persona-extension.json").read_text(encoding="utf-8"))
PAGE = next(u for u in MANIFEST["contributes"]["ui"] if "web_bundle" in u)
BUNDLE = PAGE["web_bundle"]
WEB = ROOT / "web" / BUNDLE["tier"] / PAGE["id"]

EXTERNAL = re.compile(r"""(?i)(?:\b(?:https?|wss?)://|(?:^|[\s"'=(,])//)[a-z0-9\[]""")
DYNAMIC = re.compile(r"\b(?:eval\s*\(|new\s+Function\s*\(|WebAssembly\b)")
JS_REF = re.compile(r"""(?:(?:^|[}\s*])from\s*|\bimport\s*(?:\(\s*)?|\b(?:fetch|new\s+URL)\s*\(\s*)(["'][^"'\r\n]+["'])""")
CSS_REF = re.compile(r"""(?i)(?:@import\s+)?url\(\s*([^)]+)\)|@import\s+(["'][^"']+["'])""")
HTML_REF = re.compile(r"""\b(?:src|href)=["']([^"']+)["']""")


class Bundle(unittest.TestCase):
    def test_every_file_is_listed_with_its_digest(self):
        listed = {f["path"]: f for f in BUNDLE["files"]}
        real = {p.relative_to(WEB).as_posix(): p for p in WEB.rglob("*") if p.is_file()}
        self.assertEqual(listed.keys(), real.keys())
        self.assertEqual([f["path"] for f in BUNDLE["files"]], sorted(listed))
        for name, p in real.items():
            data = p.read_bytes()
            self.assertEqual((listed[name]["bytes"], listed[name]["sha256"]), (len(data), hashlib.sha256(data).hexdigest()), name)
            self.assertRegex(name, r"^[A-Za-z0-9._~/-]+$")
        self.assertLess(sum(f["bytes"] for f in BUNDLE["files"]), 2 << 20)

    def test_page_has_no_external_or_dynamic_code(self):
        names = {f["path"] for f in BUNDLE["files"]}
        for p in WEB.rglob("*"):
            text = p.read_text(encoding="utf-8")
            self.assertIsNone(EXTERNAL.search(text), p.name)
            self.assertIsNone(DYNAMIC.search(text), p.name)
            found = {".js": JS_REF, ".css": CSS_REF, ".html": HTML_REF}[p.suffix].findall(text)
            for ref in (r if isinstance(r, str) else r[0] or r[1] for r in found):
                self.assertIn(ref.strip("\"'").removeprefix("./"), names, p.name)

    def test_page_avoids_what_the_sandbox_blocks(self):
        text = "\n".join(p.read_text(encoding="utf-8") for p in WEB.rglob("*") if p.is_file())
        for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "localStorage", "sessionStorage", "document.cookie", "window.open", "<form", "style=\""):
            self.assertNotIn(bad, text, bad)

    def test_page_only_uses_declared_names(self):
        text = "\n".join(p.read_text(encoding="utf-8") for p in WEB.glob("*.js"))
        self.assertLessEqual(set(re.findall(r"\bquery\('(\w+)'", text)), set(BUNDLE["allowed_queries"]))
        self.assertEqual(set(re.findall(r"\b(?:act|run)\('(\w+)'", text)), set(BUNDLE["allowed_actions"]))
        self.assertLessEqual(BUNDLE["action_metadata"].keys(), set(BUNDLE["allowed_actions"]))

    def test_manifest_asks_for_the_least(self):
        self.assertEqual(sorted(MANIFEST["permissions"]), ["hub"])
        self.assertEqual(sorted(MANIFEST["permissions"]["hub"]), ["agents.control", "agents.read", "machines.read"])


    def test_name_and_slogan_are_the_same_everywhere(self):
        slogan = "亲自水群，亲自回复"
        self.assertEqual((defaults.SLOGAN, defaults.BRAND), (slogan, "认知空间 · " + slogan))
        titles = {u["id"]: u["title"] for u in MANIFEST["contributes"]["ui"]}
        self.assertEqual((titles["group-radar-card"], titles["group-radar-lite"]), (defaults.BRAND, defaults.BRAND))
        self.assertEqual((MANIFEST["name"], titles["group-radar"]), ("认知空间", "认知空间"), "侧栏菜单放不下长标题")
        page = (ROOT / "web/privileged/group-radar/app.js").read_text(encoding="utf-8")
        self.assertEqual(page.count("h('h1', null, '认知空间'), h('p.slogan', null, '%s')" % slogan), 1)
        everything = "".join(p.read_text(encoding="utf-8") for d in ("src", "web", "scripts") for p in (ROOT / d).rglob("*") if p.suffix in (".py", ".js", ".css", ".html"))
        self.assertNotIn("亲自水群,", everything, "标语用全角逗号")
        self.assertNotIn("水群看板", everything + json.dumps(MANIFEST, ensure_ascii=False), "旧名字不能残留")
        self.assertEqual(MANIFEST["id"], "group-radar", "改名不改插件 ID，否则接不上原来的数据")


    def test_one_view_on_the_desktop(self):
        """桌面网页拿不到备用页，就没有「标准视图」这个切换；手机 App 仍能退回原生页。规则照抄宿主的 uiFor。"""
        items = {u["id"]: u for u in MANIFEST["contributes"]["ui"]}

        def pick(item, platform, web_bundle):
            while ("web_bundle" in item and not web_bundle) or platform not in item.get("clients", ("ios", "mac", "android", "web")):
                if "fallback_ui" not in item:
                    return None
                item = items[item["fallback_ui"]]
            return item["id"]
        page = items["group-radar"]
        self.assertEqual((pick(page, "web", True), pick(page, "web", False)), ("group-radar", None))
        for platform in ("ios", "mac", "android"):
            self.assertEqual((pick(page, platform, True), pick(page, platform, False)), ("group-radar", "group-radar-lite"))

    def test_the_page_tells_devices_apart_by_touch_not_by_width(self):
        js = (ROOT / "web/privileged/group-radar/app.js").read_text(encoding="utf-8")
        self.assertIn("const touch = matchMedia('(pointer: coarse)').matches;", js, "开着右侧栏时电脑页面和手机一样窄，不能按宽度分")
        self.assertIn("reading: touch,", js, "触屏上打开就是内容，电脑上先是大按钮和设置")

    def test_the_arrow_does_not_pretend_to_be_a_button(self):
        """右侧栏只有 Persona 自己的图标能打开。页面上只能指过去，不能做成点了没反应的按钮。"""
        js = (ROOT / "web/privileged/group-radar/app.js").read_text(encoding="utf-8")
        self.assertIn("h('p.dock', null,", js)
        self.assertIn("h('button.big', { onclick: () => go('home') },", js, "大按钮点了直接看内容")

    def test_side_panel_follows_the_host_rules(self):
        panel = next(u for u in MANIFEST["contributes"]["ui"] if u["placement"] == "side_panel")
        self.assertEqual(panel.keys(), {"id", "title", "placement"}, "右侧面板不能带图标、备用页和自定义网页")

    def test_wording_and_places(self):
        """改名后不留旧说法；取消的功能不留说明；提示词只在一个地方改；删群在群列表里直接能点（触屏在群聊页，电脑在主页面的设置里）。"""
        web = ROOT / "web/privileged/group-radar"
        code = {p.name: re.sub(r"(?m)^\s*//.*$", "", p.read_text(encoding="utf-8")) for p in web.glob("*.js")}
        for old in ("水群简报", "看板", "标准视图", "简报", "推荐回复", "待跟进"):
            self.assertNotIn(old, "".join(code.values()) + json.dumps(MANIFEST, ensure_ascii=False), old)
        self.assertEqual([n for n, t in code.items() if "save_prompt" in t or "prompt_extra: " in t], ["prompts.js"])
        self.assertEqual([n for n, t in code.items() if "remove_group" in t], ["app.js", "settings.js"])


class Suggestions(RadarCase):
    def test_suggests_lively_groups_the_owner_takes_part_in(self):
        import sys
        sys.path.insert(0, str(ROOT / "scripts"))
        from suggest_groups import suggest
        for i in range(120):
            self.lark.say("c1", "人%d" % (i % 12), "聊天 %d" % i)
            self.lark.say("c2", "人%d" % (i % 12), "刷屏卡片", type="CARD")
        self.assertEqual(suggest(self.source), [])
        self.lark.write("UPDATE messages SET mine = 1 WHERE sender = 'u_人1'")
        self.assertEqual([(r["id"], r["n_all"], r["n_people"], r["n_mine"]) for r in suggest(self.source)], [("c1", 120, 12, 10)])


@unittest.skipUnless(SCHEMAS, "没有设置 PERSONA_SCHEMA_DIR")
class Schemas(RadarCase):
    def test_manifest(self):
        validate("manifest.schema.json", "Manifest", MANIFEST)

    def test_declarative_pages(self):
        plugin = Plugin(MANIFEST)
        plugin.api, plugin.radar = self.api, self.radar
        validate("view.schema.json", "View", plugin.render("group-radar-lite"))
        for i in range(8):
            self.lark.say("c1", "甲", "消息 %d" % i, at=time.time())
        self.watch("c1", "c2")
        self.radar.refresh("c1")
        for page in ("group-radar-lite", "group-radar-panel", "group-radar-card"):
            view = plugin.render(page)
            validate("view.schema.json", "View", view)
        self.assertEqual({k for k in plugin.render("group-radar-card") if k != "sections"}, set())
        self.assertLessEqual(sum(len(s["items"]) for s in view["sections"]), 12)


class Picker(unittest.TestCase):
    """选谁来处理：用 Persona 自己的选择框，插件不带模型名单。"""

    def test_fields_are_the_hosts_own_linked_pickers(self):
        p = MANIFEST["configuration"]["properties"]
        self.assertEqual({k: p[k]["format"] for k in ("launcher", "model", "effort", "machine")}, {"launcher": "launcher", "model": "model", "effort": "effort", "machine": "machine"})
        self.assertEqual((p["model"]["x-launcher-field"], p["model"]["x-machine-field"], p["effort"]["x-model-field"]), ("launcher", "machine", "model"))
        for k in ("launcher", "model", "effort", "machine"):
            self.assertNotIn("default", p[k], "写了默认值，只换启动器时宿主会把 Neon 填给别家")

    def test_the_red_line_is_spelled_out_where_it_is_set(self):
        page, css = ((ROOT / "web/privileged/group-radar" / f).read_text(encoding="utf-8") for f in ("settings.js", "styles.css"))
        self.assertIn("刷新过快或并发过高，可能导致账号被风控甚至封号。", page)
        self.assertRegex(css, r"\.risk \{[^}]*color: var\(--red\)")
        self.assertIn("可能导致账号被风控甚至封号", MANIFEST["configuration"]["properties"]["launcher"]["description"])

    def test_no_new_permission_is_needed(self):
        self.assertEqual(MANIFEST["permissions"], {"hub": ["agents.read", "agents.control", "machines.read"]})


if __name__ == "__main__":
    unittest.main()
