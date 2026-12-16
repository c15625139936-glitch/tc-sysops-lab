#!/usr/bin/env python3
"""MySQL 慢日志归因（DBbrain「慢 SQL 分析」的可本地验证版）。

这份脚本要纠正一个几乎所有新手都会犯的排序错误：

    按「单次最慢」排序 → 你会盯着一条 8 秒跑一次的报表 SQL
    按「总耗时」排序   → 你才会发现那条 0.2 秒、每秒 300 次的查询吃掉了 60% 的库时间

生产库上真正拖垮别人的，通常不是最慢的那条，而是**最频繁的那条**。
slowlog_analyze.py 默认按 total_time 排序，这是运维该有的默认值。

用法：
    python3 02-db/slowlog_analyze.py 02-db/samples/mysql-slow.log
    python3 02-db/slowlog_analyze.py 02-db/samples/mysql-slow.log --sort max
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

HEAD = re.compile(r"^# Time: (?P<time>\S+)")
META = re.compile(
    r"^# Query_time: (?P<qt>[\d.]+)\s+Lock_time: (?P<lt>[\d.]+)\s+"
    r"Rows_sent: (?P<sent>\d+)\s+Rows_examined: (?P<exam>\d+)"
)
USER = re.compile(r"^# User@Host: (?P<user>[^\[]+)\[(?P<db>[^\]]*)\] @ (?P<host>\S+)")

# SQL 指纹：把字面量抹平，才能把「同一个模子」的慢查询归并
_LITERAL = [
    (re.compile(r"'(?:[^'\\]|\\.)*'"), "?"),
    (re.compile(r"\b\d+(?:\.\d+)?\b"), "?"),
    (re.compile(r"\s+"), " "),
]
_COLLAPSE_VALUES = re.compile(r"(?i)\b(in)\s*\([^)]*\)")


def fingerprint(sql: str) -> str:
    s = _COLLAPSE_VALUES.sub(r"\1 (?)", sql)
    for pat, repl in _LITERAL:
        s = pat.sub(repl, s)
    return s.strip().rstrip(";").lower()


@dataclass
class Entry:
    ts: str
    db: str
    query_time: float
    lock_time: float
    rows_sent: int
    rows_examined: int
    sql: str

    @property
    def fp(self) -> str:
        return fingerprint(self.sql)


@dataclass
class Agg:
    fp: str
    sample_sql: str
    count: int = 0
    total_time: float = 0.0
    max_time: float = 0.0
    times: list[float] = field(default_factory=list)
    rows_examined: int = 0
    rows_sent: int = 0
    dbs: set[str] = field(default_factory=set)

    def add(self, e: Entry) -> None:
        self.count += 1
        self.total_time += e.query_time
        self.max_time = max(self.max_time, e.query_time)
        self.times.append(e.query_time)
        self.rows_examined += e.rows_examined
        self.rows_sent += e.rows_sent
        self.dbs.add(e.db)

    @property
    def avg_time(self) -> float:
        return self.total_time / self.count if self.count else 0.0

    @property
    def p95(self) -> float:
        if not self.times:
            return 0.0
        s = sorted(self.times)
        idx = min(int(round(0.95 * (len(s) - 1))), len(s) - 1)
        return s[idx]

    @property
    def scan_ratio(self) -> float:
        """扫了多少行才出一行。>1000 基本等于没走索引。"""
        return self.rows_examined / self.rows_sent if self.rows_sent else float("inf")


def parse(path: Path) -> list[Entry]:
    entries: list[Entry] = []
    cur: dict[str, object] = {}
    buf: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.rstrip()
        if m := HEAD.match(line):
            cur = {"ts": m.group("time"), "db": ""}
            buf = []
        elif m := USER.match(line):
            cur["db"] = m.group("db")
        elif m := META.match(line):
            cur.update(query_time=float(m.group("qt")), lock_time=float(m.group("lt")),
                       rows_sent=int(m.group("sent")), rows_examined=int(m.group("exam")))
        elif line.startswith("SET timestamp="):
            continue
        elif line.startswith("#"):
            continue
        elif "query_time" in cur:
            buf.append(line)
            # 慢日志里一条 SQL 可能跨行；以分号结尾视为一条结束
            if line.rstrip().endswith(";"):
                entries.append(Entry(
                    ts=str(cur.get("ts", "")), db=str(cur.get("db", "")),
                    query_time=float(cur["query_time"]),  # type: ignore[arg-type]
                    lock_time=float(cur.get("lock_time", 0.0)),  # type: ignore[arg-type]
                    rows_sent=int(cur.get("rows_sent", 0)),  # type: ignore[arg-type]
                    rows_examined=int(cur.get("rows_examined", 0)),  # type: ignore[arg-type]
                    sql=" ".join(buf).strip(),
                ))
                cur.pop("query_time", None)
                buf = []
    return entries


def advice(a: Agg) -> list[str]:
    out: list[str] = []
    sql = a.sample_sql.lower()
    if a.scan_ratio > 1000:
        out.append(f"扫描/返回比 {a.scan_ratio:,.0f}:1 —— 几乎肯定没走索引，先看 WHERE 列的执行计划 type")
    elif a.scan_ratio > 100:
        out.append(f"扫描/返回比 {a.scan_ratio:,.0f}:1 —— 索引选择性差，考虑联合索引把过滤列前置")
    if "select *" in sql:
        out.append("SELECT * 会强制回表取全字段，改成只取需要的列可让覆盖索引生效")
    if re.search(r"order by", sql) and re.search(r"limit", sql):
        out.append("ORDER BY + LIMIT 无匹配索引时会产生 filesort，把排序键并入索引末位")
    if re.search(r"like\s+'%", sql):
        out.append("前导通配 LIKE 无法走索引，改用前缀匹配或全文检索")
    if a.count >= 1000 and a.avg_time < 0.3:
        out.append(f"单次仅 {a.avg_time * 1000:.0f}ms 但调用 {a.count} 次 —— 属于高频查询，"
                   "优先做结果缓存或合并请求，调索引收益不如降频")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="MySQL 慢日志归因")
    ap.add_argument("logfile")
    ap.add_argument("--sort", choices=["total", "max", "count"], default="total")
    ap.add_argument("--top", type=int, default=5)
    args = ap.parse_args(argv)

    entries = parse(Path(args.logfile))
    if not entries:
        print("没解析到任何慢查询，检查日志格式", file=sys.stderr)
        return 2

    aggs: dict[str, Agg] = {}
    for e in entries:
        a = aggs.setdefault(e.fp, Agg(fp=e.fp, sample_sql=e.sql))
        a.add(e)

    key = {"total": lambda a: a.total_time, "max": lambda a: a.max_time,
           "count": lambda a: a.count}[args.sort]
    ranked = sorted(aggs.values(), key=key, reverse=True)

    grand = sum(a.total_time for a in aggs.values())
    print(f"慢查询 {len(entries)} 条 → {len(aggs)} 个指纹　库时间合计 {grand:.1f}s　"
          f"排序：{args.sort}")
    print(f"\n{'#':<3}{'次数':>6}{'总耗时':>9}{'占比':>7}{'均值':>8}{'P95':>8}{'最大':>8}"
          f"{'扫描/返回':>11}")
    for i, a in enumerate(ranked[:args.top], 1):
        ratio = "∞" if a.scan_ratio == float("inf") else f"{a.scan_ratio:,.0f}"
        print(f"{i:<3}{a.count:>6}{a.total_time:>8.1f}s{a.total_time / grand:>7.1%}"
              f"{a.avg_time:>7.2f}s{a.p95:>7.2f}s{a.max_time:>7.2f}s{ratio:>11}")

    print("\n归因与建议：")
    for i, a in enumerate(ranked[:min(args.top, 3)], 1):
        print(f"\n{i}. 占库时间 {a.total_time / grand:.0%}｜{a.count} 次｜库 {','.join(sorted(a.dbs))}")
        print(f"   {a.sample_sql[:150]}")
        for line in advice(a) or ["无明显模式，建议抓执行计划 EXPLAIN 再判断"]:
            print(f"   → {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())