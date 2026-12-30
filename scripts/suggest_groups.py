"""按本机近 7 天的聊天情况，建议先监控哪些群。只读 larkx.db，不写任何文件。

python3 scripts/suggest_groups.py                匿名统计，可以放进报告
python3 scripts/suggest_groups.py --show-names   显示真实群名，只在自己的终端里看
"""
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

from group_radar.defaults import SETTINGS  # noqa: E402
from group_radar.source import LarkSource  # noqa: E402

DAYS = 7


def suggest(source, now=None, top=8):
    """像水群的群：真人多、你自己也在聊、不是机器人刷卡片。"""
    now = time.time() if now is None else now
    rows = source._read(
        # 别名不能和列重名：HAVING 里会优先取原始列 mine、chat，而不是汇总值。
        "SELECT c.id, c.name, COUNT(*) AS n_all, SUM(m.type IN ('TEXT','POST','STICKER','IMAGE')) AS n_chat, "
        "COUNT(DISTINCT m.sender) AS n_people, SUM(m.mine) AS n_mine "
        "FROM messages m JOIN chats c ON c.id = m.chat "
        "WHERE m.seq > (SELECT MAX(seq) FROM messages) - 100000 AND m.at > ? AND m.type != 'SYSTEM' AND c.kind = 'group' AND c.name != '' "
        "GROUP BY c.id HAVING n_people >= 10 AND n_all >= 100 AND n_chat >= n_all * 0.8 AND n_mine >= 3", (now - DAYS * 86400,))
    return sorted((dict(r) for r in rows), key=lambda r: -(min(r["n_mine"], 100) * 10 + r["n_all"] / 20))[:top]


def main():
    names = "--show-names" in sys.argv
    print("近 %d 天，按参与度排序" % DAYS)
    for i, r in enumerate(suggest(LarkSource(SETTINGS["larkx_db"]))):
        label = r["name"] if names else "候选群 %s" % chr(ord("A") + i)
        print("%-10s 日均 %4d 条  %3d 人发言  你发了 %3d 条" % (label, r["n_all"] / DAYS, r["n_people"], r["n_mine"]))


if __name__ == "__main__":
    main()
