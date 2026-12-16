#!/usr/bin/env python3
"""CAM 策略风险扫描（最小权限的可执行检查）。

考卷里「访问管理 CAM：权限架构、策略体系与语法」占自动化那一档的相当篇幅，
而最容易考、生产里最容易出事的三条就是：

  1. action 写 `*:*` —— 等于 root。任何一次密钥泄露都是整账号沦陷。
  2. 写操作 + resource `*` —— 一条命令能把全账号的 CVM 关掉。
  3. 没有 condition —— 密钥泄露后攻击者可以从任何 IP 用；加 IP/时间/MFA 条件
     能让「泄露」不等于「可用」。

这三个检查做成门禁，比在文档里写「请遵循最小权限」有用一万倍。

用法：
    python3 05-automation/lint_cam.py 05-automation/cam_policies/
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# 写操作/高危动作：出现即需要更严的资源与条件约束
WRITE_PREFIX = ("cvm:Run", "cvm:Terminate", "cvm:Reboot", "cvm:Start", "cvm:Stop",
                "cos:Put", "cos:Delete", "cos:Upload",
                "cls:Delete", "cls:Create", "cls:Upload", "cls:Merge",
                "cam:Attach", "cam:Create", "cam:PassRole", "cam:Update",
                "vpc:Delete", "vpc:Create", "tat:Run", "tat:Invoke",
                "cdb:Create", "cdb:Delete", "cdb:Modify", "cdb:Upgrade")
# 只读动作前缀：这些不该被算进「写操作」判据
READ_PREFIXES = ("Describe", "List", "Get", "Search", "Check", "Query", "Head")
PRIV_ESCALATION = {"cam:PassRole", "cam:AttachUserPolicy", "cam:AttachRolePolicy",
                   "cam:CreatePolicyVersion", "sts:AssumeRole"}


def _actions(stmt: dict) -> list[str]:
    a = stmt.get("action", [])
    return [a] if isinstance(a, str) else list(a)


def _resources(stmt: dict) -> list[str]:
    r = stmt.get("resource", [])
    return [r] if isinstance(r, str) else list(r)


def check_policy(doc: dict) -> list[tuple[str, str, str]]:
    """返回 [(级别, 位置, 说明)]。"""
    out: list[tuple[str, str, str]] = []
    for i, stmt in enumerate(doc.get("statement", [])):
        where = f"statement[{i}]"
        if stmt.get("effect") != "allow":
            continue
        actions, resources = _actions(stmt), _resources(stmt)

        if any(a in ("*", "*:*") for a in actions):
            out.append(("critical", where, "action 含 `*:*`：等价于管理员，密钥一旦泄露等于整账号失守"))
        for a in actions:
            # 通配到服务级（cvm:*）也算高危，但要跟 *:* 区分开
            if a.endswith(":*") and a != "*:*":
                out.append(("high", where, f"action `{a}` 通配整个服务，无法审计到具体动作"))
            if not re.fullmatch(r"(\*|[\w-]+:[\w*]+)", a):
                out.append(("low", where, f"action `{a}` 不符合 `服务:动作` 语法"))
            if a in PRIV_ESCALATION:
                out.append(("critical", where, f"含提权动作 `{a}`：拿到这个策略就能给自己加权限"))

        wide_resource = any(r == "*" for r in resources)
        def _is_read(a: str) -> bool:
            name = a.split(":", 1)[-1]
            return name.startswith(READ_PREFIXES) and a not in PRIV_ESCALATION
        has_write = any(not _is_read(a) for a in actions)
        if wide_resource and has_write:
            out.append(("high", where, "写操作 + resource `*`：一条命令可改动全账号资源，必须收敛到 qcs 前缀"))
        for r in resources:
            if r != "*" and not r.startswith("qcs:"):
                out.append(("low", where, f"resource `{r}` 缺少 `qcs:` 前缀，跨账号/跨地域时语义会漂移"))

        if not stmt.get("condition"):
            out.append(("medium", where,
                        "没有 condition：泄露的密钥可从任意 IP 使用；"
                        "建议加 ip_equal / 时间窗 / MFA 条件，让「泄露」不等于「可用」"))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="CAM 策略风险扫描")
    ap.add_argument("path")
    args = ap.parse_args(argv)

    root = Path(args.path)
    files = sorted(root.glob("*.json")) if root.is_dir() else [root]
    if not files:
        print(f"{root} 下没有 json", file=sys.stderr)
        return 2

    rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    tag = {"critical": "✗ critical", "high": "✗ high    ", "medium": "! medium  ", "low": "· low     "}
    total_crit = 0
    print(f"{'策略文件':<24}{'critical':>9}{'high':>6}{'medium':>8}{'low':>5}")
    detail: list[tuple[str, list[tuple[str, str, str]]]] = []
    for f in files:
        doc = json.loads(f.read_text(encoding="utf-8"))
        findings = sorted(check_policy(doc), key=lambda x: rank[x[0]])
        n = {k: sum(1 for x in findings if x[0] == k) for k in rank}
        total_crit += n["critical"]
        print(f"{f.name:<24}{n['critical']:>9}{n['high']:>6}{n['medium']:>8}{n['low']:>5}")
        detail.append((f.name, findings))

    for name, findings in detail:
        if not findings:
            print(f"\n{name}：无风险")
            continue
        print(f"\n{name}")
        for lvl, where, msg in findings:
            print(f"  {tag[lvl]} {where}　{msg}")

    print(f"\n结论：critical {total_crit} 个"
          + ("　→ 不允许上线" if total_crit else "　→ 无致命项，按 high 逐条收敛"))
    return 1 if total_crit else 0


if __name__ == "__main__":
    sys.exit(main())