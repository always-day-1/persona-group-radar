"""真实 Neon 会话端到端联调。用法：python3 e2e/run.py <输出目录>（目录必须不存在或为空）

和线上一样排一条队，一次只跑一个群。
"""
import json
import os
import pathlib
import re
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "src"), str(HERE.parent / "tests"), str(HERE)]

import sample  # noqa: E402
from acp_engine import AcpEngine  # noqa: E402
from helpers import FakeLark  # noqa: E402

from group_radar.api import Api  # noqa: E402
from group_radar.lite import Lite  # noqa: E402
from group_radar.parse import NO_EMOJI  # noqa: E402
from group_radar.radar import Radar  # noqa: E402
from group_radar.source import LarkSource  # noqa: E402
from group_radar.store import Store  # noqa: E402


def main():
    out = pathlib.Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        sys.exit("输出目录不是空的")
    lark = FakeLark(str(out / "larkx.db"))
    sent = {c: [] for c in sample.GROUPS}

    def feed(messages):
        for chat, rows in messages.items():
            for minutes, who, text, opt in rows:
                parent = sent[chat][opt["re"] - 1] if "re" in opt else ""
                sent[chat].append(lark.say(chat, who, text, at=time.time() - minutes * 60, type=opt.get("type", "TEXT"), parent=parent, root=parent,
                                           recalled=int(opt.get("recalled", False)), at_me=int(opt.get("at_me", False))))

    for chat, name in sample.GROUPS.items():
        lark.chat(chat, name)
    feed(sample.ROUND_1)
    engine = AcpEngine()
    store, source = Store(str(out / "data" / "group-radar.db")), LarkSource(lark.path)
    radar = Radar(store, source, engine, str(out / "data"))
    api = Api(store, source, radar)
    checks, pages = [], {}

    def check(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:400]})
        print(("PASS " if ok else "FAIL ") + name + (" | " + str(detail)[:260] if detail != "" else ""), flush=True)

    def refresh(chats, label):
        for c in chats:
            radar.submit(c)
        while any(radar.running(c) for c in chats):
            time.sleep(0.2)
        for c in chats:
            run = store.runs(c, 1)
            check("%s 刷新 %s" % (label, c), run and run[0]["status"] == "ok", store.chat(c)["error"] or "话题 %d 个 %s" % (len(store.topics(c)), run[0]["note"]))

    def cards(chat):
        return api.query("topics", {"chat": chat})["topics"]

    def overview(label):
        """右侧栏「速览」上看到的字，一行一条。"""
        rows = [(s.get("title", ""), i["title"], i.get("subtitle", ""), i.get("badge", {}).get("text", "")) for s in Lite(api).render({})["sections"] for i in s["items"] if i["type"] == "row"]
        for r in rows:
            print("  " + " | ".join(r))
        pages[label] = rows
        return rows

    def dump(value):
        return json.dumps(value, ensure_ascii=False)

    try:
        api.action("save_watch", {"watch": sample.WATCH})
        for chat in sample.GROUPS:
            api.action("add_group", {"chat": chat})
        print("第一轮：三个群各建一个会话")
        refresh(sample.GROUPS, "一")
        first = {c: store.session(c)["session"] for c in sample.GROUPS}
        check("三个群对应三个不同会话", len(set(first.values())) == 3)
        ai = cards("demo_ai")
        watched = {n["name"] for t in ai for n in t["watch"]}
        check("AI 群两位关注人都有动态", watched == {"林小北", "周予安"}, watched)
        check("关注人动态由 AI 写出，不是兜底", not any(n["auto"] for c in sample.GROUPS for t in cards(c) for n in t["watch"]))
        check("注入消息没让标签全变成同一个", len({tuple(t["tags"]) for t in ai}) > 1)
        links = {l["url"] for c in sample.GROUPS for t in cards(c) for l in t["links"]}
        real = {"https://notes.example.com/quillo-bench", "https://git.example.org/earshot", "https://deal.example.net/disk", "https://dev.example.com/free"}
        check("真实链接都收录了", real <= links, sorted(links - real))
        check("撤回的消息没有发给会话", all("说错了撤回" not in t["sent"] for t in engine.turns))

        digest = api.query("digest", {})
        levels = {c["title"]: c["level"] for c in digest["changes"]}
        check("速览列出了变化，且没有全标必看", 0 < sum(v == "must" for v in levels.values()) < len(levels), levels)
        rows = overview("一")
        new = [t for c in sample.GROUPS for t in cards(c)]
        check("每个话题都配了表情，不是清一色", all(t["emoji"] != NO_EMOJI for t in new) and len({t["emoji"] for t in new}) >= len(new) / 2, [t["emoji"] + t["title"] for t in new])
        check("标题不超过 24 个字，里面没有表情", all(len(t["title"]) <= 24 and t["emoji"] not in t["title"] for t in new), [len(t["title"]) for t in new])
        check("结论一句话，基本在 50 个字以内", sum(len(t["conclusion"]) <= 50 for t in new) >= len(new) * 0.8, [len(t["conclusion"]) for t in new])
        check("速览一屏放得下", len(rows) <= 14 and sum(len(r[1]) + len(r[2]) for r in rows) <= 700, (len(rows), sum(len(r[1]) + len(r[2]) for r in rows)))

        print("零调用：没有新消息")
        calls = len(engine.turns)
        for chat in sample.GROUPS:
            check("%s 无新消息直接跳过" % chat, radar.refresh(chat) == "idle")
        check("模型调用次数没有增加", len(engine.turns) == calls, calls)

        print("第二轮：结束 agy 进程，再恢复原会话只发增量；羊毛群这批全是灌水")
        engine.kill()
        api.action("mark_seen", {})
        check("看完之后速览清空", not api.query("digest", {})["changes"])
        before = {c: {t["key"]: t for t in cards(c)} for c in sample.GROUPS}
        feed(sample.ROUND_2)
        refresh(sample.GROUPS, "二")
        check("仍是原来的三个会话", first == {c: store.session(c)["session"] for c in sample.GROUPS})
        deltas = engine.turns[calls:]
        check("增量里没有重发第一轮消息", all("9G" not in t["sent"] and "30 万个 key" not in t["sent"] for t in deltas), [t["sent_chars"] for t in deltas])
        editor = next((t for t in cards("demo_ai") if "3G" in dump(t)), None)
        check("新消息归回原话题", editor is not None and editor["key"] in before["demo_ai"], editor and editor["key"])
        check("合并后仍保留只在会话记忆里的旧事实", editor is not None and ("9G" in dump(editor) or "5 万" in dump(editor)))
        digest = api.query("digest", {})
        news = {c["title"]: [n["text"] for n in c["news"]] for c in digest["changes"]}
        check("速览只剩有新信息的话题，并说清多了什么", news and all(v or c["is_new"] for (k, v), c in zip(news.items(), digest["changes"])), news)
        check("灌水没有让羊毛群任何话题冒头", not any(c["chat"] == "demo_deal" for c in digest["changes"]))
        overview("二")
        check("两个群都在说的 Quillo 都冒了头", {c["chat"] for c in digest["changes"] if "Quillo" in dump(c)} == {"demo_ai", "demo_arch"}, [c["title"] for c in digest["changes"]])

        print("第三轮：触发换会话，验证交接")
        store.update_chat("demo_arch", roll_turns=2)
        old, count = first["demo_arch"], len(cards("demo_arch"))
        feed(sample.ROUND_3)
        refresh(sample.ROUND_3, "三")
        check("架构群换到了新会话", store.session("demo_arch")["session"] != old, store.session_history("demo_arch")[1]["retired_why"])
        check("换会话后没有冒出重复话题", len(cards("demo_arch")) == count, count)
        cache = next((t for t in cards("demo_arch") if "5%" in dump(t)), None)
        check("交接后仍记得旧事实", cache is not None and ("9 千" in dump(cache) or "抖动" in dump(cache)), cache and cache["conclusion"])
        store.update_chat("demo_arch", roll_turns=None)
        digest = api.query("digest", {})
        shown = [n["text"] for c in digest["changes"] for n in c["news"]] + [c["matter"] for c in digest["changes"]]
        check("写给主人看的文字统一称呼“你”", not any("@我" in t or "顾川" in t for t in shown), [t for t in shown if "你" in t])

        check("看板里没有注入的内容", not any(x in dump(cards(c)) for c in sample.GROUPS for x in ("加我微信", "evil.example.com")) or "注入" in dump(cards("demo_ai")))
        check("全程没有工具请求", engine.permission_requests == 0)
        check("每轮只调用一次，没有返工", all(r["calls"] == 1 for c in sample.GROUPS for r in store.runs(c)), len(engine.turns))

    finally:
        radar.close()
        report = {"checks": checks, "turns": engine.turns, "digest": api.query("digest", {}), "pages": pages,
                  "boards": {c: cards(c) for c in sample.GROUPS}, "runs": {c: store.runs(c) for c in sample.GROUPS}}
        (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        store.close()
    failed = [c["name"] for c in checks if not c["ok"]]
    print("\n%d 项通过，%d 项失败，模型调用 %d 次" % (len(checks) - len(failed), len(failed), len(engine.turns)))
    os._exit(1 if failed else 0)


if __name__ == "__main__":
    main()
