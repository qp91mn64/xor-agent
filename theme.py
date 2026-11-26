"""最终总结 → 主题字段的唯一解析入口。

约定格式（系统提示词要求最终总结前三行，见 FORMAT_HINT）：
    主题：<中文作品名>
    英文：<英文名；没有就写“无”>
    含义：<一句话>

解析只读最终总结的前 15 行，避免把设计说明里的“主题”误当成抬头。
解析失败返回 None；只解析到名称时返回 name + 空 meaning，由 agent 决定是否补录。
"""

import re

# 系统提示词和补录提示词共用同一份格式，避免提示词与解析器各写一套。
FORMAT_HINT = """主题：<中文作品名，2-12 个字>
英文：<英文名，全大写；没有就写“无”>
含义：<一句话，40-80 字>"""

REPAIR_PROMPT = (
    "上面是你的最终总结。请只补一条主题信息，不要重复设计说明，严格按以下三行输出：\n"
    + FORMAT_HINT
)

_FIELD_RE = re.compile(
    r"^(?P<key>主题|作品名|作品名称|题目|英文|英文名|English|含义|一句话|一句话总结|简述)"
    r"\s*[:：]\s*(?P<value>.*)$",
    re.IGNORECASE,
)
_TITLE_RE = re.compile(r"《([^》\n]{1,40})》")
_PAREN_RE = re.compile(r"[（(]([^）)\n]{2,60})[）)]")
_MEANING_LIMIT = 200
_NAME_LIMIT = 40


def _clean_line(line):
    """去掉列表符号、加粗标记和首尾空白，得到可匹配的一行。"""
    s = line.strip()
    s = s.replace("**", "").replace("__", "")
    s = re.sub(r"^#{1,6}\s*", "", s)  # 允许“## 主题：…”这种标题写法
    s = re.sub(r"^[-*+]\s+", "", s)  # 列表符号要求后跟空白，避免吃掉加粗的星号
    return s.strip()


def _clean_name(raw):
    s = _clean_line(raw)
    s = s.strip("《》「」『』<>\"“”'‘’ ")
    # 常见副标题分隔：—— / -- / 两侧带空格的单个破折号；只取作品名。
    # 不匹配词内的 en dash（如 Yin–Yang），否则会把英文名切坏。
    s = re.split(r"\s*(?:——|--)\s*|\s+[–—]\s+", s)[0]
    s = s.strip("《》「」『』<>\"“”'‘’ ")
    s = re.sub(r"\s+", " ", s)
    if len(s) > _NAME_LIMIT:
        s = s[:_NAME_LIMIT].rstrip() + "…"
    return s


def _clean_en(raw):
    s = _clean_line(raw).strip("《》<>\"“”'‘’ ")
    if s.lower() in ("无", "none", "n/a", "-", "—"):
        return ""
    return s


def parse_theme(text):
    """把最终总结解析成 {"name", "en", "meaning"}；找不到作品名时返回 None。

    宽容点：允许 **加粗**、全角/半角冒号、列表符号、书名号；抬头缺失时退到前 10 行
    里的《...》。这是兜底，不代替固定格式；只有 name 没有 meaning 时由 agent 补录。
    """
    if not text or not isinstance(text, str):
        return None
    fields = {}
    for line in text.splitlines()[:15]:
        s = _clean_line(line)
        m = _FIELD_RE.match(s)
        if not m:
            continue
        key = m.group("key").lower()
        value = m.group("value").strip()
        if key in ("主题", "作品名", "作品名称", "题目"):
            fields.setdefault("name", value)
        elif key in ("英文", "英文名", "english"):
            fields.setdefault("en", value)
        else:
            fields.setdefault("meaning", value)
        if all(k in fields for k in ("name", "en", "meaning")):
            break

    name = _clean_name(fields.get("name", ""))
    if not name:
        m = _TITLE_RE.search("\n".join(text.splitlines()[:10]))
        if not m:
            return None
        name = _clean_name(m.group(1))
    if name in ("无", "None", "none", "N/A", "n/a"):
        return None

    en = _clean_en(fields.get("en", ""))
    if not en:
        # 名称里常见的“中文名 / English Name”写法；只在两侧有空格时拆，避免切坏普通斜杠
        parts = re.split(r"\s+[/／]\s+", name, maxsplit=1)
        if len(parts) == 2:
            name, en = _clean_name(parts[0]), _clean_en(parts[1])
    if not en:
        # 名称里常见的“中文名（English Name）”写法，顺手把英文名提出来
        m = _PAREN_RE.search(fields.get("name", ""))
        if m:
            en = _clean_en(m.group(1))

    meaning = re.sub(r"\s+", " ", _clean_line(fields.get("meaning", ""))).strip()
    if len(meaning) > _MEANING_LIMIT:
        meaning = meaning[:_MEANING_LIMIT].rstrip() + "…"
    return {"name": name, "en": en, "meaning": meaning}
