# Runbook：下单接口 5xx 燃烧率告警

**先判断止损还是先判断原因：看错误预算剩余。** 剩 <20% 直接止损，别查原因。

## 1 分钟：确认是真的
```bash
python3 00-slo/slo.py data/fault.jsonl          # 燃烧率与预算剩余
tccli cls SearchLog --TopicId <topic> --Query 'route:"/api/order/create" AND status:>=500' --Limit 20
```

## 3 分钟：分流（四选一，别同时查）
| 现象 | 最可能 | 下一步 |
| --- | --- | --- |
| 5xx 陡增且 QPS 正常 | 新版本/配置变更 | 回滚（`tat_commands.json` 的 rollback） |
| 5xx 陡增且 QPS 归零 | 上游/CLB 健康检查全灭 | 查 CLB 后端健康状态 |
| 5xx 陡增且 RT 同步上升 | 依赖超时（DB/缓存/下游） | `slowlog_analyze.py` + 下游面板 |
| 只有单台机器 5xx | 单机故障 | 摘除该节点，保留现场 |

## 5 分钟：止损动作（按顺序，不可跳）
1. 摘除异常节点：CLB 控制台或 `tccli clb DeregisterTargets`
2. 回滚最近一次变更
3. 若依赖打满：限流（先保核心路由 `/api/order/create`）

## 恢复后 24 小时内必做
- 填 `docs/06-postmortem.md`
- 检查本次是否被燃烧率告警发现（若是被投诉发现，补告警覆盖）
- 把「本该提前拦住」的那一层写进改进项
