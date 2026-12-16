#!/usr/bin/env python3
"""Terraform 配置的离线体检（无网络、无凭证也能跑的门禁）。

`terraform validate` 需要先 `terraform init` 下载 provider；在没有外网或 registry
不可达的机器上，最常见的做法是「跳过校验直接 apply」——那才是事故的起点。
这个脚本用纯文本分析补上离线这一环，查四类东西：

  1. 悬空引用：`tencentcloud_subnet.app[0].id` 里 app 没声明 → apply 时才炸
  2. 端口暴露：22/3389/3306 对 0.0.0.0/0 开放 → 等于把数据库放公网
  3. 明文密钥：密码写在 default 里 → 会随 state 一起进对象存储
  4. 状态文件：backend 被注释掉 → 多人协作时 state 互相覆盖

用法：
    python3 01-infra/check_refs.py 01-infra/
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

RES = re.compile(r'^\s*(resource|data)\s+"([\w-]+)"\s+"([\w-]+)"', re.M)
VAR = re.compile(r'^\s*variable\s+"([\w-]+)"', re.M)
LOCALS_BLOCK = re.compile(r'^\s*locals\s*\{', re.M)
LOCAL_KEY = re.compile(r'^\s{2}([\w-]+)\s*=', re.M)
# 引用形态：type.name / type.name[0] / type.name.key
REF = re.compile(r'\b([a-z][a-z0-9_]+)\.([a-z][\w-]*)(?:\[[^\]]+\])?(?:\.[a-z_]+)?')
# 判断「这个是资源引用」而不是别的点号：靠前缀白名单
RES_PREFIXES = ("tencentcloud_",)
SENSITIVE_PORTS = {"22", "3389", "3306", "6379", "27017", "9200"}


def parse(root: Path) -> dict:
    files = sorted(root.glob("*.tf"))
    text = "\n".join(f.read_text(encoding="utf-8") for f in files)
    resources = {(m.group(2), m.group(3)) for m in RES.finditer(text)}
    variables = set(VAR.findall(text))
    locals_: set[str] = set()
    for block in re.split(r"^\s*locals\s*\{", text, flags=re.M)[1:]:
        body = block.split("\n}")[0]
        locals_.update(LOCAL_KEY.findall(body))
    return {"files": files, "text": text, "resources": resources,
            "variables": variables, "locals": locals_}


def check(info: dict) -> list[tuple[str, str]]:
    text, out = info["text"], []
    declared = {name for _t, name in info["resources"]}

    # 1) 悬空引用
    for m in REF.finditer(text):
        typ, name = m.group(1), m.group(2)
        if typ.startswith(RES_PREFIXES) and name not in declared:
            out.append(("error", f"引用 {typ}.{name} 没有对应声明（apply 时才炸）"))
        elif typ == "var" and name not in info["variables"]:
            out.append(("error", f"引用 var.{name} 未声明"))
        elif typ == "local" and name not in info["locals"]:
            out.append(("error", f"引用 local.{name} 未声明"))

    # 2) 敏感端口对全网开放
    for m in re.finditer(r'port_range\s*=\s*"([^"]+)"[^}]*?(?:cidr_ip|source_security_group_id)'
                         r'\s*=\s*"([^"]+)"', text, re.S):
        port, cidr = m.group(1), m.group(2)
        if cidr == "0.0.0.0/0" and (port in SENSITIVE_PORTS or port in ("ALL", "0-65535")):
            out.append(("error", f"端口 {port} 对 0.0.0.0/0 开放（应只允许安全组引用或堡垒机网段）"))

    # 3) 明文密钥
    for m in re.finditer(r'variable\s+"(\w*(?:password|secret|key)\w*)"\s*\{([^}]*)\}', text, re.I):
        body = m.group(2)
        if re.search(r'default\s*=\s*"', body) and "sensitive" in body:
            out.append(("warn", f"{m.group(1)} 有明文默认值，会随 state 落盘；"
                                "改成无默认值 + 环境变量注入"))
    if 'sensitive = true' not in text:
        out.append(("warn", "没有任何 sensitive 变量，密码/密钥可能在 plan 输出里被打印"))

    # 4) state 后端
    if re.search(r'^\s*#\s*backend\s+"cos"', text, re.M):
        out.append(("warn", "backend 被注释：state 在本地，多人协作会互相覆盖（上线前必须打开）"))

    if not re.search(r'required_version\s*=', text):
        out.append(("warn", "没锁 terraform 版本，CI 与本机可能用不同版本改 state 格式"))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Terraform 离线体检")
    ap.add_argument("path", nargs="?", default="01-infra")
    args = ap.parse_args(argv)

    root = Path(args.path)
    info = parse(root)
    if not info["files"]:
        print(f"{root} 下没有 .tf", file=sys.stderr)
        return 2

    print(f"{len(info['files'])} 个 .tf　"
          f"{len(info['resources'])} 个资源/数据源　{len(info['variables'])} 个变量")
    findings = check(info)
    errs = [f for f in findings if f[0] == "error"]
    warns = [f for f in findings if f[0] == "warn"]
    for lvl, msg in errs:
        print(f"  ✗ error  {msg}")
    for _lvl, msg in warns:
        print(f"  ! warn   {msg}")
    if not findings:
        print("  无问题")
    print(f"\n结论：{len(errs)} 个 error，{len(warns)} 个 warn")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())