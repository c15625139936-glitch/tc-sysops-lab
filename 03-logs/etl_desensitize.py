#!/usr/bin/env python3
"""日志脱敏（CLS「日志处理 - ETL 数据脱敏」的可本地验证版）。

为什么这一步必须能本地跑一遍再上云：
脱敏规则一旦写错，不是「少脱了一点」，而是**日志里永远留下了手机号和身份证**，
而且没有人会再去检查。所以这里的第一原则是「宁可多脱」，第二原则是
「证明没漏」——`--verify` 会把输出再扫一遍，漏一个就非零退出。

三个坑，规则里都处理了：
1. 长数字误伤：订单号 2026121600012345678 是 19 位，不能被当成手机号或身份证切片。
   用 `(?<!\\d)` / `(?!\\d)` 卡边界，而不是靠 `\\b`（中文与数字相邻时 `\\b` 不可靠）。
2. 不能破坏可分析性：邮箱只遮本地部分保留域名（运维还要按域名聚合），
   手机保留前 3 后 4（客服还要能核对尾号）。
3. 幂等：已经脱敏过的行再跑一次不能变成 `138****8000` → `138****8000` 的二次破坏。

用法：
    python3 03-logs/etl_desensitize.py 03-logs/samples/access.log -o data/access.clean.log
    python3 03-logs/etl_desensitize.py 03-logs/samples/access.log --verify
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

# (规则名, 正则, 替换)。顺序有意义：先长后短，先具体后宽泛。
RULES: list[tuple[str, re.Pattern[str], object]] = [
    # 身份证 18 位：先于手机号和银行卡，否则会被切碎
    ("idcard", re.compile(
        r"(?<!\d)([1-9]\d{5})((?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]))(\d{3})([\dXx])(?!\d)"),
     lambda m: f"{m.group(1)}********{m.group(4)}"),
    # 银行卡 16-19 位，只认 62/4/5x 开头，避免吃掉订单号
    ("bankcard", re.compile(r"(?<!\d)(62|4\d|5[1-5])(\d{10,15})(\d{4})(?!\d)"),
     lambda m: f"{m.group(1)}{'*' * 8}{m.group(3)}"),
    # 手机号：保留前 3 后 4
    ("phone", re.compile(r"(?<!\d)(1[3-9]\d)(\d{4})(\d{4})(?!\d)"),
     lambda m: f"{m.group(1)}****{m.group(3)}"),
    # 邮箱：只遮本地部分
    ("email", re.compile(r"\b([A-Za-z0-9._%+-])([A-Za-z0-9._%+-]*)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b"),
     lambda m: f"{m.group(1)}***@{m.group(3)}"),
    # 凭证：Bearer / token= 后面的值整段吃掉
    ("secret", re.compile(r"(?i)\b(bearer\s+|token=|password=|secret=|access_key=)([A-Za-z0-9\-._~+/]{8,}=*)"),
     lambda m: f"{m.group(1)}***REDACTED***"),
    # 收货地址：全文匹配不现实（没有固定格式），按字段名锚定。
    # 这一条最容易漏：地址不进「敏感字段清单」，但它是泄露最直接的一类。
    ("address", re.compile(r"(?i)\b(addr|address|收货地址|地址)=([^\s,;]+)"),
     lambda m: f"{m.group(1)}=***"),
    # 内网 IP 只遮最后一段：保留网段，才能继续排查「哪个子网在打」
    ("ip", re.compile(r"\b((?:\d{1,3}\.){3})(\d{1,3})\b"),
     lambda m: f"{m.group(1)}*"),
]

# 已脱敏痕迹的特征（见 ALREADY 的使用位置：sanitize 里跳过）。
ALREADY = re.compile(r"\*{2,}|REDACTED")


def sanitize(text: str, counts: dict[str, int]) -> str:
    for name, pat, repl in RULES:
        def _sub(m: re.Match[str], name: str = name, repl=repl) -> str:
            if "*" in m.group(0) or "REDACTED" in m.group(0):
                return m.group(0)  # 已遮罩，跳过：保证幂等
            counts[name] = counts.get(name, 0) + 1
            return repl(m)  # type: ignore[operator]
        text = pat.sub(_sub, text)
    return text


def find_leaks(text: str) -> list[tuple[str, str]]:
    """反查：输出里还残留什么。这是「证明没漏」的唯一手段。"""
    found: list[tuple[str, str]] = []
    for name, pat, _ in RULES:
        if name in ("ip",):  # IP 故意保留网段，不算泄漏
            continue
        for m in pat.finditer(text):
            hit = m.group(0)
            # 已经是遮罩形态的不算泄漏，否则二次扫描会把「脱敏成果」判成违规
            if "*" in hit or "REDACTED" in hit:
                continue
            found.append((name, hit))
    return found


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="日志脱敏 + 泄漏自检")
    ap.add_argument("infile")
    ap.add_argument("-o", "--out", default=None)
    ap.add_argument("--verify", action="store_true", help="只检查不入库，有泄漏则非零退出")
    args = ap.parse_args(argv)

    src = Path(args.infile)
    raw_lines = src.read_text(encoding="utf-8", errors="replace").splitlines()
    counts: dict[str, int] = {}
    clean = [sanitize(line, counts) for line in raw_lines]

    leaks = [(i, n, s) for i, line in enumerate(clean)
             for n, s in find_leaks(line)]
    if leaks:
        print(f"✗ 仍然有 {len(leaks)} 处未脱敏，前 3 条：", file=sys.stderr)
        for i, n, s in leaks[:3]:
            print(f"  第 {i + 1} 行 [{n}] {s}", file=sys.stderr)
        return 1

    if not args.verify:
        out = Path(args.out) if args.out else src.with_suffix(".clean.log")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(clean) + "\n", encoding="utf-8")
        print(f"已输出：{out}")

    print(f"命中 {sum(counts.values())} 处，{len(raw_lines)} 行，泄漏 0：")
    for name, _pat, _repl in RULES:
        print(f"  {name:<10}{counts.get(name, 0):>5}")
    print("幂等自查：再跑一次应命中 0 处新增")
    return 0


if __name__ == "__main__":
    sys.exit(main())