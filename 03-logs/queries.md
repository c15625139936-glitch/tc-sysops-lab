# CLS 检索与聚合速查（配合 `loglistener.json` 的索引）

索引决定能怎么查：`route`/`status`/`latency_ms`/`ts` 四个键值索引，加一个全文索引。
**先想清楚要按什么查，再建索引**——反过来做，只能全量扫描。

## 1. 缩小范围（检索）

```
status:500
route:"/api/order/create" AND status:>=500
route:"/api/order/create" AND latency_ms:>300
ts:"2026-12-16 13:*"       # 按分钟模糊
NOT level:DEBUG            # 先降量，再聚合
```

要点：`*` 在键值检索里是通配，`:` 后不带引号的字符串不需要转义；
`>=` `>` `<` 只对数值型索引生效。

## 2. 聚合计算（CQL）

```sql
-- 每个路由的错误数与错误率（直接对应 SLO 的分子分母）
* | SELECT route,
           count(*) AS total,
           count_if(status >= 500) AS bad,
           round(count_if(status >= 500) * 100.0 / count(*), 3) AS err_pct
    GROUP BY route ORDER BY bad DESC LIMIT 20

-- P99 延迟（近似分位，比精确分位便宜一个数量级）
* | SELECT route, approx_percentile(latency_ms, 0.99) AS p99
    GROUP BY route

-- 按分钟看抖动：燃烧率告警的短窗就是这么算的
status:>=500 | SELECT date_trunc('minute', __TIMESTAMP__) AS m, count(*) AS n
    GROUP BY m ORDER BY m DESC LIMIT 60
```

## 3. 三条会踩的坑

1. **告警语句不带时间窗**：`status:500 > 10` 会在服务重启后把历史数据重算一遍，重复触发。
   必须限定 `__TIMESTAMP__` 范围，或直接用告警策略的「最近 N 分钟」。
2. **采样后的日志算 SLO**：`bad/total` 的分母被采样过，比率会失真。算 SLO 用不采样的主题。
3. **低频存储上做聚合**：低频存储检索受限，聚合会失败或超时。归档数据先导回标准存储再算。

## 4. 与 `slo.py` 的关系

`slo.py` 吃的就是上面第 1 条查询导出的 JSONL。所以本地验证过的 SLI 算法，
搬到 CLS 上只需要换数据源，不需要改逻辑——**这就是"先本地跑通再上云"的实际收益**。
