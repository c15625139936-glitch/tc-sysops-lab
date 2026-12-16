# Runbook：Prometheus 抓取失败

## 先看是「一台」还是「一片」
- 一台：target 进程挂了 / 端口变了 / 安全组改了
- 一片：Prometheus 自身 OOM / 服务发现配置错 / 网络策略变更

```bash
curl -s http://<target>:9100/metrics | head    # 从 Prometheus 所在机器上试
tccli monitor DescribeBaseMetrics --Namespace QCE/CVM
```

## 注意
抓取失败 **不等于** 服务挂了。但它是「观测盲区」的开始——盲区期间的所有 SLO 数据都是缺失的，
所以这条告警优先级要按「观测能力」算，而不是按「业务影响」算。
