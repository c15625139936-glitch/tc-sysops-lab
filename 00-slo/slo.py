#!/usr/bin/env python3
"""SLI / SLO / 错误预算 / 多窗口燃烧速率 计算器。

零依赖，只吃 JSONL 访问日志。对应考点：腾讯云系统维护理论（4%）里的
SLI/SLO/错误预算定义与「从业务需求转化为 SLI/SLO 的方法」，
以及可观测平台（20%）里的静态阈值告警 → 燃烧速率告警 的演进。

为什么要燃烧速率而不是「错误率 > 1% 就报警」：
99.9% 的 SLO 允许 0.1% 失败。如果按「错误率 > 1%」告警，你会在预算还剩 90% 时
就被叫醒十次（狼来了），然后在预算已经烧完时因为它刚好卡在 0.9% 而一声不响。
燃烧速率把「还剩多少预算」和「烧得多快」合起来看，才有决策价值。

用法：
    python3 00-slo/slo.py data/access.jsonl
    python3 00-slo/slo.py data/access.jsonl --json
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_CFG = ROOT / "config" / "slo.json"

_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_window(text: str) -> timedelta:
    """'5m' / '1h' / '72h' / '3d' → timedelta。写错就立刻报错，别静默成 0。"""
    text = text.strip().lower()
    if text and text[-1] in _UNIT:
        return timedelta(seconds=int(float(text[:-1]) * _UNIT[text[-1]]))
    raise ValueError(f"看不懂的窗口：{text!r}（示例：5m / 1h / 6h / 72h / 3d）")


@dataclass
class Event:
    ts: datetime
    route: str
    status: int
    latency_ms: float

    @property
    def ok(self) -> bool:
        """服务端错误才算不可用。4xx 是客户端问题，算进可用性会掩盖真实故障。"""
        return self.status < 500


def load_events(path: Path) -> list[Event]:
    events: list[Event] = []
    with path.open(encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
                events.append(Event(
                    ts=datetime.fromisoformat(row["ts"]),
                    route=row.get("route", "/"),
                    status=int(row["status"]),
                    latency_ms=float(row["latency_ms"]),
                ))
            except (KeyError, ValueError) as exc:
                raise SystemExit(f"{path}:{lineno} 日志格式不对：{exc}") from exc
    if not events:
        raise SystemExit(f"{path} 里没有事件")
    events.sort(key=lambda e: e.ts)
    return events


def _window_stats(events: list[Event], start: datetime, end: datetime) -> tuple[int, int]:
    total = bad = 0
    for e in events:
        if start <= e.ts < end:
            total += 1
            if not e.ok:
                bad += 1
    return total, bad


def _latency_good(events: list[Event], start: datetime, end: datetime,
                  threshold_ms: float) -> tuple[int, int]:
    total = good = 0
    for e in events:
        if start <= e.ts < end:
            total += 1
            if e.latency_ms <= threshold_ms:
                good += 1
    return total, good


def burn_rate(total: int, bad: int, target: float) -> float:
    """燃烧速率：实际错误率 / 允许错误率。1.0 = 正好按预算烧，30 天正好烧完。"""
    if total == 0:
        return 0.0
    allowed = 1.0 - target
    if allowed <= 0:
        return 0.0
    return (bad / total) / allowed


def evaluate(events: list[Event], cfg: dict) -> dict:
    end = events[-1].ts + timedelta(seconds=1)
    total_span = parse_window(f"{cfg['window_days']}d")
    start_all = end - total_span

    report: dict = {"service": cfg.get("service", "service"), "window": end.isoformat(),
                    "routes": [], "burn_rules": [], "verdict": "ok"}

    for route, rcfg in cfg["routes"].items():
        rs = [e for e in events if e.route == route and start_all <= e.ts < end]
        tot = len(rs)
        bad = sum(1 for e in rs if not e.ok)
        target = rcfg["availability"]
        lat_th = rcfg["latency_ms"]
        lat_bad = sum(1 for e in rs if e.latency_ms > lat_th)
        elapsed_days = ((end - rs[0].ts).total_seconds() / 86400) if rs else 0

        error_budget_events = tot * (1 - target)
        consumed = bad / error_budget_events if error_budget_events else 0.0
        # 剩余时间按「照这个速度烧」折算，比百分比更直观：还能错多少分钟
        # 剩余分钟按「实际观测到的跨度」折算。用 30 天窗口去乘会凭空多出没观测到的额度，
        # 那不是保守，是虚构。
        minutes_total = ((end - rs[0].ts).total_seconds() / 60) if rs else 0.0
        minutes_left = minutes_total * (1 - consumed)

        report["routes"].append({
            "route": route,
            "requests": tot,
            "availability": (tot - bad) / tot if tot else 1.0,
            "target": target,
            "latency_p_ok": (tot - lat_bad) / tot if tot else 1.0,
            "latency_threshold_ms": lat_th,
            "budget_consumed": consumed,
            "budget_left_minutes": max(minutes_left, 0.0),
            "elapsed_days": elapsed_days,
            "burn_1h": burn_rate(*_window_stats(rs, end - timedelta(hours=1), end), target),
        })

    service_target = cfg["availability_target"]
    for rule in cfg["burn_rate_rules"]:
        lw, sw = parse_window(rule["long"]), parse_window(rule["short"])
        l_tot, l_bad = _window_stats(events, end - lw, end)
        s_tot, s_bad = _window_stats(events, end - sw, end)
        l_burn = burn_rate(l_tot, l_bad, service_target)
        s_burn = burn_rate(s_tot, s_bad, service_target)
        fire = l_burn >= rule["threshold"] and s_burn >= rule["threshold"]
        # 低流量保护：短窗只有 3 个请求时，1 个错误就是 33%，燃烧速率会飙到 333。
        # 这种「抖动」是静态阈值告警最常见的误报来源，必须按请求数闸掉，
        # 而不是靠调大阈值——调大阈值会让真正的故障也报不出来。
        min_req = rule.get("min_requests", 0)
        suppressed = bool(min_req) and min(s_tot, l_tot) < min_req
        report["burn_rules"].append({
            "long": rule["long"], "short": rule["short"],
            "threshold": rule["threshold"], "action": rule["action"],
            "long_burn": l_burn, "short_burn": s_burn,
            "long_requests": l_tot, "short_requests": s_tot,
            "fire": fire and not suppressed,
            "suppressed": fire and suppressed,
        })
        if fire and report["verdict"] == "ok":
            report["verdict"] = rule["action"]
        elif fire and rule["action"] == "page":
            report["verdict"] = "page"

    return report


def print_report(rep: dict) -> None:
    print(f"服务 {rep['service']}　截止 {rep['window'][:19]}")
    head = f"{'路由':<18}{'请求':>7}{'可用性':>10}{'目标':>8}{'延迟达标':>10}{'预算已烧':>10}{'剩余':>10}"
    print("\n" + head)
    for r in rep["routes"]:
        left = f"{r['budget_left_minutes']:.0f} 分"
        print(f"{r['route']:<20}{r['requests']:>7}{r['availability']:>10.4%}"
              f"{r['target']:>8.3%}{r['latency_p_ok']:>10.2%}"
              f"{r['budget_consumed']:>10.1%}{left:>10}")
    print(f"\n{'长窗':>6}{'短窗':>6}{'阈值':>7}{'长窗燃烧':>10}{'短窗燃烧':>10}  判定")
    for b in rep["burn_rules"]:
        if b["fire"]:
            state = "🔥 触发 " + b["action"]
        elif b.get("suppressed"):
            state = f"抖动抑制（短窗仅 {b['short_requests']} 个请求）"
        else:
            state = "静默"
        print(f"{b['long']:>6}{b['short']:>6}{b['threshold']:>7.1f}"
              f"{b['long_burn']:>10.1f}{b['short_burn']:>10.1f}  {state}")
    print(f"\n结论：{rep['verdict']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="SLI/SLO/错误预算/燃烧速率")
    ap.add_argument("logfile")
    ap.add_argument("--config", default=str(DEFAULT_CFG))
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    args = ap.parse_args(argv)

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    events = load_events(Path(args.logfile))
    rep = evaluate(events, cfg)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        print_report(rep)
    return 0 if rep["verdict"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())