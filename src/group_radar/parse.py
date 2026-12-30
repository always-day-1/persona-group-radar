"""从会话回复里取出 JSON 并逐项校验。模型写的任何内容都要过这里才能进看板。"""
import json
import re

URL_RE = re.compile(r"https?://[^\s<>\"'`，。；！？、（）()【】\[\]{}]+")
TITLE_MAX, CONCLUSION_MAX, POINT_MAX, POINTS_MAX = 60, 240, 220, 6
LINKS_MAX, WATCH_POINTS_MAX, TAGS_MAX = 12, 4, 3
NEWS_MAX = 140
VALUES = ("must", "useful", "noise")
# 一个表情：主体加可选的变体符。组合表情、国旗、文字都不收，免得各家设备画得不一样
EMOJI_RE = re.compile("[\u203c\u2049\u2139\u231a-\u23ff\u2600-\u27bf\u2934\u2935\u2b00-\u2bff\U0001f300-\U0001f64f\U0001f680-\U0001f6ff\U0001f7e0-\U0001f7eb\U0001f900-\U0001f9ff\U0001fa70-\U0001faff]\ufe0f?")
NO_EMOJI, HOT_EMOJI = "💬", "🔥"
# 漏归类的消息超过这个比例，就让会话重做，而不是悄悄丢掉。
UNASSIGNED_LIMIT = 0.3


class ParseError(Exception):
    """回复不能用。message 会作为修正要求发回同一个会话。"""


def urls(text):
    return [u.rstrip(".,;:!?") for u in URL_RE.findall(text or "")]


def _balanced(text):
    """依次给出文本里每个最外层的 {...}，能正确跳过字符串里的括号。"""
    start, depth, quoted, escaped = -1, 0, False, False
    for i, ch in enumerate(text):
        if depth and quoted:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
            continue
        if ch == '"' and depth:
            quoted = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0:
                yield text[start:i + 1]


def _without_trailing_commas(text):
    out, quoted, escaped = [], False, False
    for i, ch in enumerate(text):
        if quoted:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                quoted = False
        elif ch == '"':
            quoted = True
        elif ch == "," and text[i + 1:].lstrip()[:1] in ("}", "]"):
            continue
        out.append(ch)
    return "".join(out)


def extract(text, request_id):
    """取出 request_id 对得上的那个 JSON 对象；没有就返回 None。"""
    found = None
    for part in _balanced(text or ""):
        for candidate in (part, _without_trailing_commas(part)):
            try:
                data = json.loads(candidate, strict=False)
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("request_id") == request_id:
                found = data
            break
    if found is None:
        # 正文前若有零散的左括号，上面的配对会错位；逐个左括号再试一次。
        decoder = json.JSONDecoder(strict=False)
        for m in re.finditer(r"\{\s*\"", text or ""):
            try:
                data, _ = decoder.raw_decode(text, m.start())
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("request_id") == request_id:
                return data
    return found


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"\s+", " ", value).strip()
    return value if len(value) <= limit else value[:limit - 1].rstrip() + "…"


def _texts(value, count, limit):
    items = value if isinstance(value, list) else []
    return [t for t in (_text(v, limit) for v in items) if t][:count]


def emoji(value):
    """取第一个能用的表情。没写、写成文字，或者占用了热度的记号，就给个普通的。"""
    found = EMOJI_RE.match(value.strip()) if isinstance(value, str) else None
    return found.group(0) if found and found.group(0)[0] != HOT_EMOJI else NO_EMOJI


def validate(data, refs, topic_keys, tags, people, known_links=()):
    """校验并归一化。

    refs: {"m1": 消息}；topic_keys: 当前活跃话题的编号；tags: {"g1": tag_id}；people: {"p1": 关注人}。
    返回 {"topics", "ignored", "missing_watch"}。
    结构性问题抛 ParseError。
    """
    if not isinstance(data, dict) or not isinstance(data.get("topics"), list):
        raise ParseError("缺少 topics 数组")
    allowed_links = set(known_links)
    for m in refs.values():
        allowed_links.update(urls(m["text"]))
    used, topics, missing = set(), [], []
    seen_keys = set()
    for index, raw in enumerate(data["topics"]):
        if not isinstance(raw, dict):
            raise ParseError("topics[%d] 不是对象" % index)
        key = raw.get("key")
        key = key.strip() if isinstance(key, str) else ""
        existing = key in topic_keys
        if not existing and not key.startswith("new"):
            raise ParseError("topics[%d].key 写了不存在的话题编号 %s；新话题请用 new-1、new-2" % (index, _text(key, 20) or "（空）"))
        if key in seen_keys:
            raise ParseError("话题 %s 出现了两次，请合并" % _text(key, 20))
        seen_keys.add(key)
        title, conclusion = _text(raw.get("title"), TITLE_MAX), _text(raw.get("conclusion"), CONCLUSION_MAX)
        if not title or not conclusion:
            raise ParseError("话题 %s 缺少 title 或 conclusion" % _text(key, 20))
        messages = []
        for ref in raw.get("messages") if isinstance(raw.get("messages"), list) else []:
            if isinstance(ref, str) and ref in refs and ref not in used:
                used.add(ref)
                messages.append(ref)
        if not messages and not existing:
            continue  # 没有任何真实消息支撑的新话题不收
        links, link_seen = [], set()
        for link in raw.get("links") if isinstance(raw.get("links"), list) else []:
            url = link.get("url") if isinstance(link, dict) else link
            url = url.strip().rstrip(".,;:!?") if isinstance(url, str) else ""
            # 只收消息里真出现过的链接，防止模型编造或改写地址。
            if url in allowed_links and url not in link_seen:
                link_seen.add(url)
                links.append({"url": url, "title": _text(link.get("title"), 60) if isinstance(link, dict) else ""})
        tag_ids = []
        for t in raw.get("tags") if isinstance(raw.get("tags"), list) else []:
            if isinstance(t, str) and t in tags and tags[t] not in tag_ids:
                tag_ids.append(tags[t])
        watch = {}
        for w in raw.get("watch") if isinstance(raw.get("watch"), list) else []:
            person = w.get("person") if isinstance(w, dict) else None
            did = _text(w.get("did"), 200) if isinstance(w, dict) else ""
            if isinstance(person, str) and person in people and did:
                watch[person] = {"did": did, "points": _texts(w.get("points"), WATCH_POINTS_MAX, 160),
                                 "resources": _texts(w.get("resources"), WATCH_POINTS_MAX, 200)}
        spoke = {refs[r].get("person") for r in messages} - {None, ""}
        missing += [(key, p) for p in sorted(spoke) if p in people and p not in watch]
        value = raw.get("value") if raw.get("value") in VALUES else "useful"
        topics.append({"key": key, "existing": existing, "emoji": emoji(raw.get("emoji")), "title": title, "conclusion": conclusion, "value": value,
                       "matter": _text(raw.get("matter"), 100) if value == "must" else "",
                       "news": _text(raw.get("news"), NEWS_MAX) if existing and messages else "",
                       "points": _texts(raw.get("points"), POINTS_MAX, POINT_MAX), "links": links[:LINKS_MAX],
                       "tags": tag_ids[:TAGS_MAX], "messages": messages, "watch": watch})
    skipped = data.get("ignored") if isinstance(data.get("ignored"), list) else []
    ignored = {r for r in skipped if isinstance(r, str) and r in refs} - used
    unassigned = [r for r in refs if r not in used and r not in ignored]
    if len(unassigned) > max(2, len(refs) * UNASSIGNED_LIMIT):
        raise ParseError("有 %d 条消息既没归入话题也没放进 ignored：%s" % (len(unassigned), "、".join(unassigned[:20])))
    return {"topics": topics, "ignored": sorted(ignored | set(unassigned)), "missing_watch": missing}
