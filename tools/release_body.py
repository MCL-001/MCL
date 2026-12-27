#!/usr/bin/env python3
"""从 CHANGELOG.txt 截取最上面当前版本那一段，转成 GitHub 能正常分段的 Markdown。

CHANGELOG 是给人看的纯文本：编号条目 + 缩进的「·」子项 + 硬折行。
直接贴进 Release 正文，GitHub 会忽略单个换行，把所有内容合成一大段，
所以这里重排成「## 标题 + **N. 小标题** + 列表项」，段与段之间留空行。
"""
import re
import sys
from pathlib import Path


def cut_current_version(text: str) -> list[str]:
    out, seen = [], False
    for ln in text.splitlines():
        if re.match(r"^构建 \d+ 更新说明", ln):
            if seen:
                break
            seen = True
        if re.match(r"^=+$", ln):
            continue
        out.append(ln)
    while out and not out[0].strip():
        out.pop(0)
    while out and not out[-1].strip():
        out.pop()
    return out


def join_wrapped(parts: list[str]) -> str:
    """把硬折行拼回一句：中文之间直接相连，中文与西文/符号之间补一个空格。"""
    out = ""
    for part in parts:
        if out and part:
            a, b = out[-1], part[0]
            ascii_a = a.isascii() and not a.isspace()
            ascii_b = b.isascii() and not b.isspace()
            if ascii_a or ascii_b:
                out += " "
        out += part
    # 尖括号统一转义，避免 <version> 这类片段被当成 HTML 标签吞掉
    return out.replace("<", "&lt;").replace(">", "&gt;")


def to_markdown(lines: list[str]) -> str:
    blocks: list[str] = []          # 依次输出的段落
    cur_item: list[str] | None = None   # 当前列表项（含续行）

    def flush_item() -> None:
        nonlocal cur_item
        if cur_item:
            blocks.append("- " + join_wrapped(cur_item).strip())
            cur_item = None

    for ln in lines:
        if not ln.strip():
            continue
        stripped = ln.strip()

        # 一级：1. 2. 3. 这样的编号条目
        m_num = re.match(r"^(\d+)\.\s*(.+)$", stripped)
        if m_num:
            flush_item()
            blocks.append("**{}. {}**".format(m_num.group(1), join_wrapped([m_num.group(2)])))
            continue

        # 二级：· 开头的子项
        if stripped.startswith("·"):
            flush_item()
            cur_item = [stripped.lstrip("·").strip()]
            continue

        # 其余：上一行的续写（原文本的硬折行）
        if cur_item is not None:
            cur_item.append(stripped)
        else:
            blocks.append(join_wrapped([stripped]))

    flush_item()

    # 标题单独一段，其余段落之间空行
    if not blocks:
        return ""
    head, rest = blocks[0], blocks[1:]
    out = ["## " + head, ""]
    for b in rest:
        out.append(b)
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def main() -> int:
    src = Path(sys.argv[1] if len(sys.argv) > 1 else "CHANGELOG.txt")
    dst = Path(sys.argv[2] if len(sys.argv) > 2 else "RELEASE_BODY.md")
    body = to_markdown(cut_current_version(src.read_text(encoding="utf-8")))
    if not body:
        print("没有找到「构建 N 更新说明」段落", file=sys.stderr)
        return 1
    dst.write_text(body, encoding="utf-8")
    print(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
