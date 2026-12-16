# Runbook：数据库连接数接近上限

## 判断
```bash
python3 02-db/slowlog_analyze.py data/mysql-slow.log    # 是否慢查询占着连接不放
tccli cdb DescribeDBInstances --instance-ids <id>       # 看当前连接数/最大连接数
```

## 三种成因，处置完全不同
| 成因 | 特征 | 处置 |
| --- | --- | --- |
| 连接泄漏（应用没关） | 连接数单调上升，不回落 | 重启应用进程，修连接池配置 |
| 慢查询堆积 | `Threads_running` 高，慢日志有指纹 | 先 kill 掉长事务，再补索引 |
| 流量真涨 | QPS 与连接数同比例 | 扩只读实例 + 读写分离，别调大 max_connections |

**不要做的**：直接把 `max_connections` 调大。连接数上限受内存约束，调大只会让 OOM 来得更突然。
