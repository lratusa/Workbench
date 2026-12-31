"""区分真人输入和工具消息。"""
from __future__ import annotations

import re

# 以小写 xml 风格标签开头 => 机器注入。
# 依据 spec F6: 1078 条真人消息中无一条以此开头; 311 条机器消息全部命中。
_LEADING_TAG = re.compile(r"^<[a-z][a-z0-9_-]{1,40}[\s>/]")

_REJECT_PREFIXES = (
    "Base directory for this skill",
    "Caveat:",
    "[Request interrupted",
    "[Image: source:",
    "<local-command",
    "<command-name>",
)

_REJECT_CONTAINS_HEAD = (
    "Another Claude session sent a message",
)

# promptSource 取值 (实测): typed / queued / system / suggestion_accepted / sdk
_HUMAN_PROMPT_SOURCES = frozenset(("typed", "queued", "suggestion_accepted"))
_MACHINE_PROMPT_SOURCES = frozenset(("system", "sdk"))


def message_text(rec):
    """从一条转录记录里取出纯文本内容（拼接所有 text block）。"""
    msg = rec.get("message")
    if not isinstance(msg, dict):
        return ""
    content = msg.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                t = block.get("text")
                if t:
                    parts.append(t)
        return "".join(parts)
    return ""


def is_human(rec, text=None):
    """判断一条 type=='user' 的记录是否为真人输入。

    只看结构与内容，**不看 origin 字段** —— origin 留作交叉验证，
    这样判别器在没有 origin 的老转录上行为一致。
    """
    if text is None:
        text = message_text(rec)
    text = (text or "").strip()
    if not text:
        return False

    if rec.get("isMeta"):
        return False
    if rec.get("isSidechain"):
        return False

    ps = rec.get("promptSource")
    if ps in _MACHINE_PROMPT_SOURCES:
        return False
    if ps in _HUMAN_PROMPT_SOURCES:
        return True

    # 无 promptSource -> 靠内容形状
    if _LEADING_TAG.match(text):
        return False
    for p in _REJECT_PREFIXES:
        if text.startswith(p):
            return False
    head = text[:200]
    for c in _REJECT_CONTAINS_HEAD:
        if c in head:
            return False
    return True
