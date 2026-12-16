# 知识点 → 代码 → 自测题（对着考纲复习）

考卷：40 单选 + 20 多选，120 分钟，**70 分及格**，**多选错选漏选不得分**。
最后一条决定复习策略：**多选题不要"猜第三项"**，只勾你有代码依据的选项。

## 4% 系统维护理论

| 知识点 | 代码依据 | 自测 |
| --- | --- | --- |
| 责任共拥 | `docs/00-ownership-maturity.md` 的表 | 托管 MySQL 的备份，谁负责配策略？ |
| SLI/SLO/错误预算 | `00-slo/config/slo.json`、`slo.py` | 99.9% 的 SLO，30 天允许停机多少分钟？ |
| 成熟度五级 | 同上 | 有监控、阈值靠拍，是第几级？ |
| SysOps 三支柱张力 | 同上第三节 | 关备份省成本，是优化还是转移风险？ |
| AIOps 演进 | `04-observe` 的告警演进 | 异常检测和根因分析的区别？ |

## 20% 系统生态运营

| 知识点 | 代码依据 | 自测 |
| --- | --- | --- |
| CVM 生命周期/启动模板 | `01-infra/compute.tf` | 两台跨 AZ 分别对应哪个可用区参数？ |
| 安全组 vs 网络 ACL | `network.tf` 的 `source_security_group_id` | 为什么源写安全组 ID 而不是网段？ |
| VPC 流日志 | `network.tf` + `docs/04` | 流日志能查到被安全组拒掉的包吗？ |
| CLB 健康检查 | `compute.tf` 的 `health_check_*` | 不健康阈值和健康阈值分别是什么意思？ |
| 三大存储选型 | `storage.tf` | 日志桶为什么要开版本控制？ |
| 快照 vs 备份 | `cbs_snapshot_policy` | 快照能跨可用区恢复吗？ |

## 20% 数据库运维

| 知识点 | 代码依据 | 自测 |
| --- | --- | --- |
| 慢 SQL 分析 | `slowlog_analyze.py` | 为什么按总耗时排而不是单次最慢？ |
| 参数调优 | `database.tf` 的 `parameters` | `slow_query_log` 不开会失去什么能力？ |
| 备份恢复 | `mysql_backup_policy` | `backup_retention_period` 和 `binlog_standby_days` 各管什么？ |
| DBbrain 六大功能 | `docs/02` 的归因输出 | 空间分析和慢 SQL 分析各解决什么问题？ |
| DTS 一致性校验 | `docs/02` | 迁移完为什么要做行数+校验和对账？ |

## 16% 日志服务

| 知识点 | 代码依据 | 自测 |
| --- | --- | --- |
| 采集方式 | `03-logs/loglistener.json` | TKE 采集和 LogListener 的区别？ |
| ETL 脱敏 | `etl_desensitize.py` | 为什么脱敏要幂等？ |
| 索引配置 | `docs/03-cls-playbook.md` | 全文索引 vs 键值索引，谁更适合 `status:500`？ |
| 检索 vs CQL | `queries.md` | 检索和聚合的分工是什么？ |
| 存储分层 | `docs/03` | 算 SLO 的日志能不能采样？ |

## 20% 可观测平台

| 知识点 | 代码依据 | 自测 |
| --- | --- | --- |
| 静态阈值局限 | `alert_rules.json` 的埋错 | 为什么 p99 用静态阈值必然误报？ |
| 多窗口燃烧率 | `slo.py` 的三档规则 | 1h/5m 与 6h/30m 为什么要成对？ |
| 低流量抑制 | `min_requests` | 短窗只有 3 个请求时报警说明什么？ |
| TMP/TCMG | `docs/04` 分层表 | 托管 Prometheus 和自建的差别在哪？ |
| APM × CLS 关联 | `docs/04` 第四节 | 拿 trace_id 去日志里查，查的是什么？ |

## 20% 自动化运维

| 知识点 | 代码依据 | 自测 |
| --- | --- | --- |
| Terraform IaC | `01-infra/*.tf` | 为什么 state 必须放远端并加锁？ |
| CAM 策略语法 | `cam_policies/*.json` | `*:*` 和 `cvm:*` 的风险差在哪？ |
| 最小权限 | `ops-minimal.json` | condition 加 IP 限制解决了什么问题？ |
| TAT / EventBridge | `05-automation/runbooks` | 自动修复的边界应该画在哪？ |
| CloudAudit | `docs/06` 时间线 | 复盘时间线的证据该从哪取？ |
| 成本管理 | `docs/00` 三支柱表 | 标签缺失会失去哪三样能力？ |

## 一周复习顺序建议

1. 先跑 `sh scripts/run_all.sh`，把 10 项跑绿（有体感再背概念）
2. 再读 `docs/` 四篇（各 5 分钟）
3. 然后只做一件事：**把上面每个"自测"栏答一遍**，答不出的回到对应代码文件看实现
4. 考前只复习两处：燃烧率三档表、CAM 三条高危模式

## 自动化域：最小权限的三个抓手（考点 + 操作）

| 抓手 | 从哪收敛到哪 | 代码 | 自测 |
|---|---|---|---|
| 动作 | `*:*` → `cvm:*` → `cvm:StartInstances` | `derive_policy.py`（eventSource/eventName 合成） | `cvm:*` 为什么还是 high？ |
| 资源 | `*` → `qcs::cvm:ap-guangzhou:uin/:instance/ins-xxx` | 同上，写操作各绑一条 | 为什么 Describe 类给 `*` 是对的？ |
| 条件 | 无 → `ip_equal` + `qcs:current_time` + `qcs:mfa` | 同上，每段都带 | 目的到底是什么？ |

**顺序**：审计倒推 → 门禁复检 → 影子策略并跑（新旧策略同时挂，只看日志不发权限）→ 切正式 → 观察拒绝事件。
**永不自动生成**：`cam:PassRole` / `cam:Attach*Policy` / `cam:CreatePolicyVersion` / `sts:AssumeRole`。

```bash
python3 05-automation/derive_policy.py 05-automation/samples/audit-events.jsonl -o data/derived.json
python3 05-automation/lint_cam.py data/derived.json
```
