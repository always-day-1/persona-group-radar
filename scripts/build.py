"""生成 persona-extension.json 里的页面清单，并可打出安装目录。

python3 scripts/build.py            只更新清单里的文件摘要
python3 scripts/build.py --pack DIR 另外把运行所需文件复制到 DIR（必须是新目录）
"""
import hashlib
import json
import pathlib
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PAGE = "group-radar"
WEB = ROOT / "web" / "privileged" / PAGE
VERSION = "0.5.1-beta.1"
PUBLISHER = "always-day-1"
HOMEPAGE = "https://github.com/always-day-1/persona-group-radar"
SOURCE_ONLY_MANIFEST_FIELDS = ("tags", "icon")
CONFIRM = {
    "remove_group": {"confirm": True, "destructive": True},
    "delete_tag": {"confirm": True, "destructive": True},
    "reset_session": {"confirm": True},
    "reset_prompt": {"confirm": True},
    "confirm_route": {"confirm": True},
}


def packaged_manifest(raw):
    """返回打进包与市场索引的运行时清单：剥离仅用于源码/市场条目的 tags、icon 字段。"""
    return {k: v for k, v in raw.items() if k not in SOURCE_ONLY_MANIFEST_FIELDS}


def manifest(version=None):
    sys.path.insert(0, str(ROOT / "src"))
    from group_radar.api import Api
    from group_radar.defaults import BRAND, NAME
    api = Api(None, None, None)
    files = [{"path": p.relative_to(WEB).as_posix(), "sha256": hashlib.sha256(p.read_bytes()).hexdigest(), "bytes": p.stat().st_size}
             for p in sorted(WEB.rglob("*")) if p.is_file()]
    return {
        "manifest_version": 1,
        "id": "group-radar",
        "name": NAME,
        "version": version or VERSION,
        "description": "把飞书群聊按话题整理好：速览最上面是重要的和正在热聊的，写明来自哪个群、是不是必看，下面按群列出其他话题；也可以点进单个群细看。闲聊自动折叠，关注的人单独高亮。每个群绑定一个持久的 AI 会话，由 Persona 自己的会话接口驱动；用哪个启动器和模型可以自己选，默认 Gemini 4 Neon；没有新内容时不调用模型。只读本机 larkx 消息库，不标已读，不发消息。",
        "publisher": PUBLISHER,
        "homepage": HOMEPAGE,
        "tags": ["飞书", "群聊", "话题总结"],
        "engines": {"persona": ">=202612150000", "extension_protocol": 1},
        "activation_events": ["on_startup"],
        "runtime": {"command": "bin/group-radar"},
        "permissions": {"hub": ["agents.read", "agents.control", "machines.read"]},
        "configuration": {"type": "object", "properties": {
            # 这几个选择框由 Persona 画、列表由 Persona 给，和它自己开会话时选的是同一份。
            "launcher": {"type": "string", "title": "谁来处理", "format": "launcher", "maxLength": 64,
                         "description": "整理群消息用它。不选就用 Antigravity 的 Gemini 4 Neon，走官方 ACP。⚠️ 换成别的启动器，群消息可能经过中转或 API，要先到%s的 设置 › 运行 里确认一次才会开始用。⚠️ 刷新过快或并发过高，可能导致账号被风控甚至封号，建议间隔保持 5 分钟以上。" % NAME},
            "model": {"type": "string", "title": "模型", "format": "model", "x-launcher-field": "launcher", "x-machine-field": "machine", "maxLength": 128,
                      "description": "留空就用启动器的默认模型。换了以后，各群下次有新消息时换用新会话，已有话题会带过去。"},
            "effort": {"type": "string", "title": "思考强度", "format": "effort", "x-model-field": "model", "maxLength": 32, "description": "留空就用模型的默认强度。"},
            "machine": {"type": "string", "title": "运行会话的电脑", "format": "machine", "maxLength": 128, "description": "留空就是装这个插件的电脑。"},
            "larkx_db": {"type": "string", "title": "larkx 消息库位置", "default": "~/.persona/extensions/data/larkx/larkx.db",
                         "description": "只读打开。群、标签、提示词这些都在%s页面里改。" % NAME}}},
        "contributes": {
            "ui": [
                {"id": PAGE, "title": NAME, "placement": "nav_page", "icon": "chat", "fallback_ui": "group-radar-lite", "web_bundle": {
                    "tier": "privileged", "entry": "index.html", "allowed_queries": sorted(api.queries), "allowed_actions": sorted(api.actions),
                    "action_metadata": CONFIRM, "files": files}},
                # 只给 App：网页端拿不到备用页，就不会出现「标准视图」这个多余的切换；App 画不了网页时仍要用它
                {"id": "group-radar-lite", "title": BRAND, "placement": "extension_page", "clients": ["ios", "mac", "android"]},
                {"id": "group-radar-panel", "title": NAME, "placement": "side_panel"},
                {"id": "group-radar-card", "title": BRAND, "placement": "overview_card", "opens": PAGE},
            ],
            "events": [{"id": "sessions", "subscribe": ["agent.changed"]}],
        },
    }


def main():
    text = json.dumps(manifest(), ensure_ascii=False, indent=2) + "\n"
    (ROOT / "persona-extension.json").write_text(text, encoding="utf-8")
    print("persona-extension.json 已更新")
    if len(sys.argv) == 3 and sys.argv[1] == "--pack":
        out = pathlib.Path(sys.argv[2])
        out.mkdir(parents=True)
        packed = packaged_manifest(json.loads(text))
        for name in ("persona-extension.json", "persona-plugin.json"):
            (out / name).write_text(json.dumps(packed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for name in ("bin", "src", "web"):
            shutil.copytree(ROOT / name, out / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copy2(ROOT / "README.md", out / "README.md")
        if (ROOT / "LICENSE").is_file():
            shutil.copy2(ROOT / "LICENSE", out / "LICENSE")
        print("安装目录：%s" % out)


if __name__ == "__main__":
    main()
