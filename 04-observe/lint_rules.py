#!/usr/bin/env python3
"""告警规则静态体检（「上云之前先把自己查一遍」）。

考卷里 20% 在「可观测平台」，其中反复考的一个点是：**静态阈值告警的局限**。
局限不是理论问题，它会长成具体的样子：

  1. 阈值写单位错（0.1% 写成 1，或反过来 80 写成 0.8）→ 要么永远不响，要么响个不停
  2. 没有 for 持续时间 → 一次抓取抖动就叫醒人，三天之内所有人开始忽略告警
  3. 没有 runbook → 半夜被叫起来的人在群里问「这个告警什么意思」
  4. 长尾指标用静态阈值 → p99 天然抖动，静态阈值必然误报，应该用燃烧速率
  5. 同一份 SLO 里有的路由没被任何告警覆盖 → 最该保的那条出事没人知道

lint_rules.py 把上面五条变成可执行检查。它不是"建议"，是门禁：
有 error 就非零退出，CI 里挡合并。

用法：
    python3 04-observe/lint_rules.py 04-observe/alert_rules.json
    python3 04-observe/lint_rules.py 04-observe/alert_rules.json --slo 00-slo/config/slo.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REQUIRED = ("name", "metric", "expression_type", "threshold", "for", "severity", "owner", "runbook")
SEVERITY = {"page", "ticket"}
UNITLESS_RATIO_METRICS = {"error_rate", "db_conn_ratio", "success_rate", "cpu_ratio", "mem_ratio"}
LONGTAIL_METRICS = {"latency_p99_ms", "latency_p95_ms", "error_rate", "gc_pause_ms"}

_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(text: str) -> int:
    """'5m' → 300 秒。不合法直接抛错，别把 '5min' 静默当 0。"""
    m = re.fullmatch(r"(\d+)([smhd])", str(text).strip().lower())
    if not m:
        raise ValueError(f"看不懂的持续时间：{text!r}")
    return int(m.group(1)) * _UNIT[m.group(2)]


def lint(cfg: dict, slo: dict | None = None) -> list[tuple[str, str, str]]:
    """返回 [(级别, 规则名, 说明)]，级别 ∈ {error, warn, info}。"""
    out: list[tuple[str, str, str]] = []
    rules = cfg.get("rules", [])
    if not rules:
        return [("error", "-", "没有任何告警规则")]

    for r in rules:
        name = r.get("name", "(未命名)")
        for field in REQUIRED:
            # 0 是合法阈值（例如 scrape_up == 0 就是告警条件），不能用 not 判断
            if field not in r or r[field] is None or r[field] == "":
                out.append(("error", name, f"缺字段 {field}（缺这个等于没人知道该找谁）"))

        # 单位陷阱：0-1 的比率指标，阈值写成 >1 几乎一定是把百分数当小数
        metric, th = r.get("metric", ""), r.get("threshold")
        # 燃烧速率本身就是「倍数」（14.4 = 1 小时烧掉 2% 预算），量纲检查只对静态阈值生效
        if (r.get("expression_type") == "static" and metric in UNITLESS_RATIO_METRICS
                and isinstance(th, (int, float)) and th > 1):
            out.append(("error", name,
                        f"阈值 {th} 与指标 {metric} 量纲不符：{metric} 期望 0–1，{th} 像是百分数。"
                        f"要么改成 {th / 100:.4g}，要么把指标换成 *_percent"))

        # for 持续时间
        try:
            secs = parse_duration(r.get("for", ""))
            if secs == 0:
                out.append(("error", name, "for=0：任何一次抓取抖动都会立刻触发，必须给持续时间"))
            elif secs < 60 and r.get("severity") == "page":
                out.append(("warn", name,
                            f"for={r.get('for')} 小于 1 分钟就 page，误报概率高；"
                            "建议 page 级不低于 2–5 分钟，靠短窗+长窗双条件收敛"))
        except ValueError as exc:
            out.append(("error", name, str(exc)))

        # 长尾指标 + 静态阈值
        if metric in LONGTAIL_METRICS and r.get("expression_type") == "static":
            out.append(("warn", name,
                        f"{metric} 是长尾指标，静态阈值必然误报或漏报；"
                        "建议改为基于 SLO 的燃烧速率（多窗口多燃烧率）"))

        # 燃烧速率规则必须成对窗口
        if r.get("expression_type") == "burn_rate":
            if not r.get("window"):
                out.append(("error", name, "燃烧速率规则缺 window（长窗），无法计算燃烧率"))
            if r.get("threshold") is not None and float(r["threshold"]) < 1:
                out.append(("warn", name,
                            f"燃烧速率阈值 {r['threshold']} < 1 意味着「比预算允许的速度还慢也报警」"))

        if r.get("severity") and r["severity"] not in SEVERITY:
            out.append(("error", name, f"severity={r['severity']} 不是 page/ticket"))

    # 阈值单一化：所有规则同一个数字，说明没按业务影响分级
    ths = [r.get("threshold") for r in rules if isinstance(r.get("threshold"), (int, float))]
    if len(ths) >= 3 and len(set(ths)) == 1:
        out.append(("warn", "-", f"{len(ths)} 条规则共用同一个阈值 {ths[0]}，没有分级"))

    # 覆盖度：SLO 里定义的路由，至少要有一条告警指向它
    if slo:
        covered = {r.get("slo_ref") for r in rules if r.get("slo_ref")}
        for route, rcfg in slo.get("routes", {}).items():
            if route not in covered:
                out.append(("warn", "-", f"SLO 路由 {route}（目标 {rcfg['availability']:.3%}）"
                                         "没有任何告警引用，等于定了目标没人守"))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="告警规则静态体检")
    ap.add_argument("rules")
    ap.add_argument("--slo", default=None, help="可选：同时检查 SLO 覆盖度")
    args = ap.parse_args(argv)

    cfg = json.loads(Path(args.rules).read_text(encoding="utf-8"))
    slo = json.loads(Path(args.slo).read_text(encoding="utf-8")) if args.slo else None
    findings = lint(cfg, slo)

    order = {"error": 0, "warn": 1, "info": 2}
    findings.sort(key=lambda f: order.get(f[0], 3))
    tag = {"error": "✗ error", "warn": "! warn ", "info": "· info "}
    print(f"规则 {len(cfg.get('rules', []))} 条　问题 {len(findings)} 个")
    for lvl, name, msg in findings:
        print(f"  {tag.get(lvl, lvl)}  [{name}] {msg}")

    errors = sum(1 for f in findings if f[0] == "error")
    warns = sum(1 for f in findings if f[0] == "warn")
    print(f"\n结论：{errors} 个 error，{warns} 个 warn"
          + ("　→ 门禁不通过（CI 应挡合并）" if errors else "　→ 可以上线"))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())