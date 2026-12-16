# CLS 日志服务：从采集到告警的完整链路（考点 16%）

## 一、链路五段，缺一段就查不动

```
产生 → 采集 → 处理(ETL) → 存储分层 → 检索/分析 → 告警/投递
```

| 段 | 关键选择 | 常见错法 |
| --- | --- | --- |
| 采集 | LogListener（机器）/ 云产品原生 / TKE 采集 / SDK-API | 只采了 stdout，没采文件里的错误栈 |
| 处理 | ETL 脱敏、字段提取、丢弃噪声 | 脱敏规则写错，日志里留下手机号（本项目 `etl_desensitize.py --verify` 就是防这个） |
| 存储 | 标准存储（随时查）/ 低频（便宜但检索受限） | 全部放标准，一个月账单爆炸 |
| 检索 | 索引配置（全文/键值）+ 检索语法 + CQL | 没建索引直接查，全量扫描超时 |
| 告警 | 基于查询结果 → 通知渠道 | 告警语句不带时间窗，重启后重复触发 |

## 二、索引决定检索，不是反过来

CLS 的检索快慢**几乎完全由索引配置决定**：

- **全文索引**：适合「我知道有个词，但不知道在哪个字段」。开销大。
- **键值索引**：适合 `status:500 AND route:"/api/order/create"`。开销小、精度高。
- **不开索引**：只能按时间范围扫，超过几十 GB 就基本不可用。

**结论**：先想清楚要按什么查，再建索引。所以本项目把 `slo.py` 需要的四个字段
（`ts` / `route` / `status` / `latency_ms`）单独拎出来，就是「索引该建在哪」的答案。

## 三、检索语法速查（真实会用到的那几条）

```
status:500                                  # 键值精确
route:"/api/order/create" AND status:>=500   # 组合 + 范围
* | SELECT route, count(*) AS n GROUP BY route ORDER BY n DESC LIMIT 10
* | SELECT approx_percentile(latency_ms, 0.99) AS p99
status:500 | SELECT date_trunc('minute', __TIMESTAMP__) AS m, count(*) GROUP BY m
NOT level:DEBUG                              # 排除噪声，先把量降下来
```

**CQL 和检索的分工**：检索负责「缩小范围」，CQL 负责「聚合计算」。
先检索后聚合，永远比直接全量聚合便宜。

## 四、采样与成本：日志是成本第一杀手

三个立竿见影的手段：
1. **按级别分流**：DEBUG 进低频存储或直接丢弃，ERROR 进标准存储。
2. **按比例采样**：健康流量 1% 采样，错误流量 100% 保留（尾部采样）。
3. **保留期分级**：热查 7 天、归档 180 天。

注意：**采样的分母不是请求数，是「你要判断的事情」**。算 SLO 用的日志不能采样，
否则 `bad/total` 会失真——这是采样最容易踩的坑。

## 五、验收

```bash
python3 03-logs/etl_desensitize.py 03-logs/samples/access.log -o data/access.clean.log   # 泄漏必须为 0
python3 03-logs/etl_desensitize.py data/access.clean.log -o /tmp/x.log                     # 再跑命中必须为 0（幂等）
```
