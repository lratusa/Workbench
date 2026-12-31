"""把一张卡片交给 Daily_summary 的回考队列。"""
import re
import subprocess


class DsumError(Exception):
    pass


def add_card(cmd: list[str], project: str, q: str, a: str) -> str:
    if not cmd:
        raise DsumError("没有配置外部复习工具。")
    q = re.sub(r"\|{2,}|\|$", lambda m: "｜" * len(m[0]), q)   # dsum 用第一个 || 分开问题和答案
    try:
        p = subprocess.run([*cmd, "cards", f"--add-self={q}||{a}", f"--project={project}"], capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise DsumError(f"运行不了 dsum：{e}") from None
    out, err = (x.decode("utf-8", "replace").strip() for x in (p.stdout, p.stderr))
    if p.returncode:
        raise DsumError(err[-300:] or out[-300:] or f"dsum 退出码 {p.returncode}")
    return out
