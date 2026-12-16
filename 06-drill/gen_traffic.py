#!/usr/bin/env python3
"""造一份可复现的访问日志（JSONL），用来喂 00-slo/slo.py。

两种模式，配合 run_all.sh 演示「同一套工具，健康时静默、故障时报警」：
    python3 06-drill/gen_traffic.py --out data/healthy.jsonl
    python3 06-drill/gen_traffic.py --out data/fault.jsonl --fault-minutes 90 --fault-error 0.08

真实演练里这份日志应该来自 CLS（日志服务）的检索导出，格式一致：
{"ts": "...", "route": "...", "status": 200, "latency_ms": 120}
所以从 CLS 导出的 JSON 可以直接替换这个文件，脚本不用改。
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))  # 深圳/北京

# 路由权重：下单接口不是最高频，但它最贵 —— 真实系统里「最贵的接口」和「最多的接口」
# 往往不是同一个，只按 QPS 排优先级会漏掉真正该保的那个。
# 最后一列是健康期的错误率，注意是 0.0002 = 0.02%，不是 2%。
# 写成 0.02 就会得到一份「健康但可用性 98%」的假日志——这种单位错误在真实告警配置里
# 同样会发生（0.1% 写成 1%），是静态阈值告警最常见的翻车点。
ROUTES = [
    ("/api/user/profile", 0.45, 0.0002, 80, 40),
    ("/api/cart", 0.35, 0.0002, 90, 35),
    ("/api/order/create", 0.20, 0.0003, 140, 60),
]


def gen(out: Path, days: float, per_minute: int, seed: int,
        fault_minutes: int, fault_error: float, fault_latency_mult: float,
        fault_route: str | None) -> tuple[int, datetime]:
    rng = random.Random(seed)
    end = datetime.now(TZ).replace(microsecond=0)
    start = end - timedelta(days=days)
    fault_start = end - timedelta(minutes=fault_minutes) if fault_minutes > 0 else end

    out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    total_minutes = int(days * 24 * 60)
    with out.open("w", encoding="utf-8") as fh:
        for m in range(total_minutes):
            minute_ts = start + timedelta(minutes=m)
            burst = per_minute + rng.randint(-1, 1)
            for _ in range(max(burst, 1)):
                route, weight, base_err, base_lat, spread = rng.choices(
                    ROUTES, weights=[r[1] for r in ROUTES])[0]
                ts = minute_ts + timedelta(seconds=rng.uniform(0, 59))
                in_fault = ts >= fault_start and (fault_route is None or route == fault_route)
                err = fault_error if in_fault else base_err
                lat = max(5.0, rng.gauss(base_lat, spread))
                if in_fault:
                    lat *= fault_latency_mult
                status = 503 if rng.random() < err else 200
                # 慢请求也计入延迟 SLO：只看错误码会漏掉「没报错但已经超时」的那批
                fh.write(json.dumps({
                    "ts": ts.isoformat(timespec="milliseconds"),
                    "route": route,
                    "status": status,
                    "latency_ms": round(lat, 1),
                }, ensure_ascii=False) + "\n")
                n += 1
    return n, end


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="造访问日志")
    ap.add_argument("--out", default="data/access.jsonl")
    ap.add_argument("--days", type=float, default=3.0)
    ap.add_argument("--per-minute", type=int, default=3)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--fault-minutes", type=int, default=0, help="最后 N 分钟注入故障")
    ap.add_argument("--fault-error", type=float, default=0.5,
                    help="故障期错误率（只作用于 --fault-route）。0.5 = 下单接口一半请求 503")
    ap.add_argument("--fault-latency-mult", type=float, default=2.5)
    ap.add_argument("--fault-route", default="/api/order/create")
    args = ap.parse_args(argv)

    n, end = gen(Path(args.out), args.days, args.per_minute, args.seed,
                 args.fault_minutes, args.fault_error, args.fault_latency_mult,
                 args.fault_route)
    print(f"{args.out}　{n} 条　{args.days:g} 天　截止 {end.isoformat()}"
          + (f"　最后 {args.fault_minutes} 分钟注入故障" if args.fault_minutes else "　全健康"))
    return 0


if __name__ == "__main__":
    sys.exit(main())