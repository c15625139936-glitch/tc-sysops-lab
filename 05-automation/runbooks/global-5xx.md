# Runbook：全局错误率告警

全局错误率是最粗的指标，**它响的时候你已经丢了上下文**。所以第一件事不是查，是定范围。

```bash
python3 00-slo/slo.py data/access.jsonl          # 哪个 route 在坏
```

- 只有一个 route 坏 → 走该 route 的 runbook（如 `order-5xx.md`）
- 所有 route 都坏 → 查 CLB / VPC / DNS 这类**共享依赖**
- 错误率上升但可用性没掉 → 检查 4xx（可能是风控或鉴权误杀，不算可用性故障但影响业务）

**这条规则本该被燃烧率替代**（见 `04-observe/alert_rules.json` 的 lint warn）。
