#!/usr/bin/env python3
"""生成一份 1200+ 条的 MySQL 慢日志，用来演示「高频小慢查询 > 单次大慢查询」。

故意构造的分布（总计约 260s 库时间）：
  - SELECT count(*) ... WHERE user_id=? AND status=?  900 次 × 0.22s ≈ 198s  ← 占总时间 75%
  - SELECT * FROM t_cart WHERE user_id=?              40 次 × 0.74s ≈  30s
  - 报表 JOIN + ORDER BY LIMIT                        3 次 × 8.4s ≈  25s   ← 单次最慢，只占 10%
  - LIKE '%张%'                                       5 次 × 1.9s ≈   9s

真实慢日志就是这么分布的。所以「打开慢日志先看第一条」这个习惯是错的：
默认按单次耗时排，你会先去修那个只占 10% 的报表。
"""
from __future__ import annotations

import argparse
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))

TEMPLATES = [
    ("shop", "SELECT count(*) FROM t_order WHERE user_id = {uid} AND status = {st}", 900, 0.22, 1, 2400),
    ("shop", "SELECT * FROM t_cart WHERE user_id = {uid}", 40, 0.74, 1, 12000),
    ("bi", "SELECT * FROM t_order o JOIN t_order_item i ON o.id = i.order_id "
           "WHERE o.created_at >= '{d}' ORDER BY o.created_at DESC LIMIT 200", 3, 8.412, 120, 5200000),
    ("shop", "SELECT id,name FROM t_user WHERE name LIKE '%张%'", 5, 1.9, 8, 890000),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/mysql-slow.log")
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args(argv)

    rng = random.Random(args.seed)
    end = datetime.now(TZ).replace(microsecond=0)
    start = end - timedelta(hours=6)

    rows: list[tuple[datetime, str, str, float, int, int]] = []
    for db, tpl, count, qt, sent, exam in TEMPLATES:
        for _ in range(count):
            ts = start + timedelta(seconds=rng.uniform(0, (end - start).total_seconds()))
            uid = rng.randint(302910000, 302999999)
            sql = tpl.format(uid=uid, st=rng.randint(0, 5),
                             d=(end - timedelta(days=rng.randint(20, 40))).strftime("%Y-%m-%d"))
            rows.append((ts, db, sql, round(qt * rng.uniform(0.9, 1.15), 3),
                         sent, int(exam * rng.uniform(0.9, 1.1))))
    rows.sort()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for i, (ts, db, sql, qt, sent, exam) in enumerate(rows):
            fh.write(f"# Time: {ts.isoformat(timespec='microseconds')}\n"
                     f"# User@Host: app[{db}] @ 10.2.3.{i % 7 + 10}  Id: {1000 + i}\n"
                     f"# Query_time: {qt}  Lock_time: 0.001 Rows_sent: {sent}  Rows_examined: {exam}\n"
                     f"SET timestamp={int(ts.timestamp())};\n{sql};\n")
    total = sum(r[3] for r in rows)
    print(f"{out}　{len(rows)} 条　库时间 {total:.0f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())