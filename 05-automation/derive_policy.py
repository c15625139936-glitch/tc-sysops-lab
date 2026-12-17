#!/usr/bin/env python3
"""从 CloudAudit 事件反推「最小权限策略」草案。

为什么需要这一步：
凭记忆写 policy 一定会错。错的方向只有一个——**多给**。所以正确的流程不是
「先想我要什么权限」，而是「先把实际发生的调用抓下来，再倒推」：

    CloudAudit（过去 7～30 天真实调用） → 本脚本 → policy 草案 → lint_cam 复检 → 灰度替换

本脚本做三件事：
1. **动作收敛**：把 eventName + eventSource 合成 `service:Action`，只读/写分开列。
2. **资源收敛**：写操作按 resourceId 生成 `qcs::...` 前缀；只读的 Describe/List/Get
   一律给 `*`——**绝大多数 Describe 类接口不支持资源级授权**，硬写反而会被拒。
3. **拒绝清单**：把 AuthFailure / UnauthorizedOperation 的事件单独列出来，那是权限缺口，
   也是攻击面证据（谁在试提权）。

安全默认：**提权类动作（PassRole / Attach*Policy / Create*PolicyVersion / AssumeRole）
不会自动写进策略**，只报警。自动生成的策略如果需要提权，人必须自己动手加。

用法：
    python3 05-automation/derive_policy.py 05-automation/samples/audit-events.jsonl
    python3 05-automation/derive_policy.py <导出.jsonl> -o 05-automation/cam_policies/derived.json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

PRIV_ESCALATION = {
    "cam:PassRole", "cam:AttachUserPolicy", "cam:AttachRolePolicy",
    "cam:AttachGroupPolicy", "cam:CreatePolicyVersion", "cam:PutRolePolicy",
    "sts:AssumeRole",
}
# 这些前缀的接口通常不支持资源级授权，写具体资源会 403
READ_PREFIXES = ("Describe", "List", "Get", "Search", "Check", "Query", "Head")

# 办公网/堡垒机网段 + 策略到期时间（这两个值应该来自公司实际，不要照抄我的示例）
OFFICE_CIDR = "203.0.113.0/24"
EXPIRES_AT = 1893427200  # 2030-01-01T00:00:00Z


def load_events(path: Path) -> list[dict]:
    events = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{path}:{lineno} 不是合法 JSON：{exc}") from exc
    return events


def action_of(ev: dict) -> str:
    svc = (ev.get("eventSource") or ev.get("service") or "").strip().lower()
    name = (ev.get("eventName") or "").strip()
    return f"{svc}:{name}" if svc and name else name


PERM_TOKENS = ("UnauthorizedOperation", "AuthFailure", "Forbidden",
               "AccessDenied", "NotAuthorized", "InvalidCredential")


def is_perm_error(code: str) -> bool:
    """区分"没有权限"和"资源不存在"。

    真实云审计里 ResourceNotFound.OrganizationNotExist 这类码占绝大多数，
    把它算进权限缺口会导致策略被"补"上一堆根本不需要的只读动作。
    """
    return any(tok.lower() in code.lower() for tok in PERM_TOKENS)


def is_read(ev: dict) -> bool:
    if "isRead" in ev:
        return bool(ev["isRead"])
    return (ev.get("eventName") or "").startswith(READ_PREFIXES)


def qcs(service: str, region: str, resource_type: str, resource_id: str) -> str:
    """CAM 资源六段式：qcs::<service>:<region>:<account>:<type>/<id>。
    account 段留空表示「当前账号」，跨账号委派时才需要写 uin。"""
    rid = resource_id if resource_id else "*"
    return f"qcs::{service}:{region or '*'}:uin/:{resource_type}/{rid}"


def derive(events: list[dict]) -> dict:
    read_actions: set[str] = set()
    write_res: dict[str, set[str]] = defaultdict(set)
    denied: list[dict] = []
    errored: list[dict] = []
    unclassified: list[dict] = []
    escalation_seen: list[str] = []

    for ev in events:
        act = action_of(ev)
        if not act:
            continue
        if act.split(":", 1)[0] in ("unknown", ""):
            unclassified.append({"action": act, "time": ev.get("eventTime", "")})
            continue
        code = str(ev.get("errorCode") or "").strip()
        # 只要这次调用报过错，它就不能用来证明"我需要这个权限"。
        # 但错有两种，混在一起会得出错误结论（ResourceNotFound 不是权限问题）：
        if code:
            item = {"action": act, "resource": ev.get("resourceId", ""),
                    "code": code, "time": ev.get("eventTime", "")}
            if is_perm_error(code):
                denied.append(item)          # 缺口 or 试探提权
                if act in PRIV_ESCALATION:
                    escalation_seen.append(act)
            else:
                errored.append(item)         # 业务错误：查了个不存在的东西，与权限无关
            continue

        svc = act.split(":", 1)[0]
        if act in PRIV_ESCALATION:
            escalation_seen.append(act)
            continue  # 一律不自动加入

        if is_read(ev):
            read_actions.add(act)
        else:
            write_res[act].add(qcs(svc, ev.get("region", ""),
                                   ev.get("resourceType") or "*",
                                   ev.get("resourceId") or ""))

    # 每段都加同一组 condition：来源 IP 收敛 + 策略到期。
    # 不要单独写一条「所有写操作 + resource * + condition」的聚合语句——
    # 那是把自己的收敛成果又摊平回去，等于白做。
    cond = {
        "ip_equal": {"qcs:ip": [OFFICE_CIDR]},
        "numeric_less_equal": {"qcs:current_time": EXPIRES_AT},
    }
    statements = []
    if read_actions:
        statements.append({
            "effect": "allow",
            "action": sorted(read_actions),
            "resource": ["*"],
            "condition": cond,
        })
    for act in sorted(write_res):
        statements.append({
            "effect": "allow",
            "action": [act],
            "resource": sorted(write_res[act]),
            "condition": cond,
        })
    return {
        "version": "2.0",
        "statement": statements,
        "_denied": denied,
        "_errored": errored,
        "_escalation_seen": sorted(set(escalation_seen)),
        "_unclassified": unclassified,
    }


def report(policy: dict) -> None:
    st = policy["statement"]
    # 只读语句的特征是 resource == ["*"]（读接口不支持资源级授权）
    reads = next((s for s in st if s["resource"] == ["*"]), None)
    writes = [s for s in st if s["resource"] != ["*"]]
    print(f"动作：只读 {len(reads['action']) if reads else 0} 个，"
          f"写 {len(writes)} 个（各自绑定资源）")
    if reads:
        print(f"  只读：{', '.join(reads['action'][:6])}"
              + (" …" if len(reads["action"]) > 6 else ""))
    for s in writes:
        print(f"  写  ：{s['action'][0]:<22} → {s['resource'][0]}")

    if policy["_escalation_seen"]:
        print(f"\n⚠ 提权类动作出现 {len(policy['_escalation_seen'])} 个，"
              f"**未自动写入策略**：{', '.join(policy['_escalation_seen'])}")
        print("  要加必须人工确认，并配 MFA 条件（qcs:mfa）。")
    if policy["_denied"]:
        print(f"\n✗ 权限被拒 {len(policy['_denied'])} 条（缺口 or 试探提权）：")
        for d in policy["_denied"]:
            print(f"  {d['time'][:19]}  {d['action']} ｜ {d['code']}  {d['resource']}")
        print("  → 若这是 SOP 内该有的动作，补进策略；若是试探提权，按 Username 溯源到人。")
    unc = policy.get("_unclassified") or []
    if unc:
        print(f"\n? 有 {len(unc)} 条事件认不出服务名，已剔除（不进策略）："
              f"{', '.join(sorted({u['action'] for u in unc}))}")
        print("  → 审计字段对不上，加 --debug-map 打印原始事件再定位。")
    business = policy.get("_errored") or []
    if business:
        kinds = {}
        for d in business:
            kinds[d["code"]] = kinds.get(d["code"], 0) + 1
        print(f"\n· 业务错误 {len(business)} 条（资源不存在之类，与权限无关，不计入缺口）：")
        for code, n in sorted(kinds.items(), key=lambda kv: -kv[1])[:4]:
            print(f"  {n:>3} 次  {code}")
        print("  → 若这是 SOP 内应允许的动作，补进策略；若是试探提权，查 CloudAudit 溯源到人。")


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except BrokenPipeError:  # 配合 head/sed 使用时不刷屏
        return 0


def _main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="从审计日志反推最小权限策略")
    ap.add_argument("events")
    ap.add_argument("-o", "--out", default=None)
    args = ap.parse_args(argv)

    events = load_events(Path(args.events))
    if not events:
        print("事件为空", file=sys.stderr)
        return 2
    policy = derive(events)
    report(policy)

    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(policy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n草案已写出：{out}")
        print(f"下一步复检：python3 05-automation/lint_cam.py {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())