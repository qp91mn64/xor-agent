"""主题解析/补录离线测试（新功能单独成文件，不动 tests/selftest.py）。

运行: python tests/test_theme.py
"""

import os
import sys
import tempfile
from types import SimpleNamespace

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

import agent  # noqa: E402
import theme  # noqa: E402


def test_theme_parser():
    """固定抬头、加粗/全角冒号、英文缺省、书名号兜底、无主题。"""
    t = theme.parse_theme(
        "主题：夜河穿过苍白花园\n英文：Night River Through the Pale Garden\n含义：一束近黑的斜流切开苍白纹理平原。"
    )
    assert t["name"] == "夜河穿过苍白花园", t
    assert t["en"] == "Night River Through the Pale Garden", t
    assert t["meaning"] == "一束近黑的斜流切开苍白纹理平原。", t

    t = theme.parse_theme("**主题**：对角线瀑布\n**英文**：无\n**含义**：一条由粗到细的黑方格瀑布。")
    assert t["name"] == "对角线瀑布" and t["en"] == "" and t["meaning"], t

    t = theme.parse_theme("## 最终设计说明：《夜河穿过苍白花园》\n\n整体结构……")
    assert t == {"name": "夜河穿过苍白花园", "en": "", "meaning": ""}, t

    t = theme.parse_theme("主题：夜河\n英文：无\n含义：")
    assert t["name"] == "夜河" and t["meaning"] == "", t

    assert theme.parse_theme("没有主题") is None
    assert theme.parse_theme("") is None
    print("主题解析 OK: 抬头/加粗/书名号兜底/缺省/无主题")


def test_theme_repair():
    """补录只发“最终总结 + 要求”，不带工具、不写实时思考。"""
    orig = agent.chat_stream
    calls = []

    def fake(client, messages, round_id, **kwargs):
        calls.append({"messages": messages, "kwargs": kwargs})
        return SimpleNamespace(content="主题：补录名\n英文：Repair\n含义：补录的一句话。")

    agent.chat_stream = fake
    log_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False, encoding="utf-8") as f:
            log_path = f.name
        got = agent._repair_theme(
            None, "旧总结", {"name": "旧名", "en": "", "meaning": ""}, log_path,
        )
        assert got == {"name": "补录名", "en": "Repair", "meaning": "补录的一句话。"}, got
        assert calls[0]["messages"][1] == {"role": "assistant", "content": "旧总结"}, calls
        assert calls[0]["kwargs"].get("use_tools") is False, calls
        assert calls[0]["kwargs"].get("live") is False and calls[0]["kwargs"].get("verbose") is False, calls
    finally:
        agent.chat_stream = orig
        try:
            os.remove(log_path)
        except OSError:
            pass
    print("主题补录 OK: 只带最终总结；不带工具、不写实时思考")


if __name__ == "__main__":
    test_theme_parser()
    test_theme_repair()
    print("\n主题测试全部通过 OK")
