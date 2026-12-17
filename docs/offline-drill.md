# 离线演练手册：不充值也能把六域练完

真机实验（`free_cos_lab.sh`）只是"真实事件源"的一种。它需要能写入的云账号，而**考纲里要考的判断力
几乎全在本地可跑的部分**。这份手册把八段串成一条可验收的线，全程：

- 不需要 tccli、不需要密钥、不需要网络；
- 不产生任何费用（连桶都不建）；
- 每段都有一个**具体数字**作为验收标准，对不上就是环境问题，不是"感觉差不多"。

预计总时长 25–35 分钟。**建议一段一段来，每段跑完再进下一段**，出问题只影响一段。

## 总览

| 段 | 内容 | 覆盖考纲 | 时长 | 验收（对不上即异常） |
|---|---|---|---|---|
| 0 | 单元测试 | 全 | 1 min | `Ran 39 tests ... OK` |
| 1 | SLO 健康数据 | 4% 理论 + 20% 可观测 | 1 min | 健康数据 exit **0**（静默） |
| 2 | SLO 故障数据 | 同上 | 1 min | 故障数据 exit **1**，结论 page |
| 3 | 日志脱敏 | 16% 日志服务 | 2 min | 13 处命中 / 泄漏 0 / 二次命中 0 |
| 4 | 慢日志归因 | 20% 数据库 | 2 min | 948 条 → 4 指纹；75.8% vs 9.3% |
| 5 | 告警规则门禁 | 20% 可观测 | 3 min | 5 error / 5 warn，退出码 1 |
| 6 | CAM 门禁 | 20% 自动化 | 2 min | critical 2，退出码 1 |
| 7 | IaC 离线体检 | 20% 生态运营 | 3 min | 0 error / 2 warn |
| 8 | 审计 → 倒推 → 复检 | 20% 自动化 | 5 min | 反推策略 0 critical |

前置只有一条：`cd ~/tc-sysops-lab`。本机有 `python3` 就够；`jq` 只在第 8 段用得到。

---

## 0 段：先建立基线

```bash
cd ~/tc-sysops-lab && python3 tests/test_all.py | tail -3
```

**验收**：`Ran 39 tests in ...` 后面是 `OK`。

为什么先跑这个：后面每一段都是"工具 + 门禁"的组合，单测是它们的契约。契约红了，后面所有
数字都不可信——先排除这个可能，再谈业务结论。

---

## 1 段 + 2 段：SLO 必须"该静默时静默，该喊时喊"

```bash
python3 06-drill/gen_traffic.py --out data/healthy.jsonl --days 3 --per-minute 8 --seed 7
python3 00-slo/slo.py data/healthy.jsonl; echo "healthy exit=$?"

python3 06-drill/gen_traffic.py --out data/fault.jsonl --days 3 --per-minute 8 --seed 7 \
    --fault-minutes 60 --fault-error 0.5
python3 00-slo/slo.py data/fault.jsonl; echo "fault exit=$?"
```

**验收**：

- 健康：`healthy exit=0`，输出里每个窗口都写着 `静默`；
- 故障：`fault exit=1`，燃烧速率那几行长这样——**多窗口同时超阈值**才 page：

```
    长窗    短窗     阈值      长窗燃烧      短窗燃烧  判定
    1h    5m   14.4      91.1     184.2  🔥 触发 page
    6h   30m    6.0      16.0     113.0  🔥 触发 page
   72h    6h    1.0       1.4      16.0  🔥 触发 ticket
```

这就是"静态阈值告警"和"燃烧速率告警"的差别：前者在预算还剩 90% 时就把你叫醒，在预算烧完时
反而一声不响；后者看的是"还剩多少 + 烧得多快"。

**破坏性练习**：把 `00-slo/config/slo.json` 里 `target` 从 99.9 改成 99.99，再跑健康数据。
预算从 43 分钟缩到 4.3 分钟，同样流量下 72h 窗口会开始告警。改回原值再跑一次确认静默。

---

## 3 段：脱敏要"命中数可解释、二次幂等"

```bash
python3 03-logs/etl_desensitize.py 03-logs/samples/access.log -o data/access.clean.log
python3 03-logs/etl_desensitize.py data/access.clean.log -o data/access.clean2.log
```

**验收**：首轮命中 `13` 处，`泄漏 0`；次轮新增命中 `0`（幂等）。

幂等为什么重要：日志管道会被重跑（补数据、回放、任务重试）。不幂等的脱敏等于"跑一次多糊一层"，
最后连原始值都还原不回来。

**破坏性练习**：往 `03-logs/samples/access.log` 末尾追加一行带明文手机号和身份证的记录，
重跑首轮——命中数应 +2、泄漏仍为 0。验证完把那行删掉。

---

## 4 段：慢 SQL 要按"总耗时"排，不是按"单次最慢"

```bash
python3 02-db/make_slowlog.py --out data/mysql-slow.log
python3 02-db/slowlog_analyze.py data/mysql-slow.log --top 4
python3 02-db/slowlog_analyze.py data/mysql-slow.log --top 4 --sort max
```

**验收**：`948 条 → 4 个指纹`；按 `total` 排，第一名占 **75.8%**（0.22 秒、900 次那条）；
按 `max` 排，第一名换成 8.8 秒那条，占比只有 **9.3%**。

这两个数字的差距就是这段的全部意义：**拖垮库的是最频繁的那条，不是最慢的那条**。考卷上问到
"DBbrain 慢 SQL 分析为什么按总耗时排序"，答案就在这两行输出里。

**破坏性练习**：把 `--top 4` 改成 `--top 1`，看归因建议是不是还指向同一条 SQL。

---

## 5 段：告警规则门禁（故意埋了 5 个错）

```bash
python3 04-observe/lint_rules.py 04-observe/alert_rules.json --slo 00-slo/config/slo.json; echo "exit=$?"
```

**验收**：`5 个 error，5 个 warn`，`exit=1`。

五个 error 对应五类真实事故：阈值单位写错、没有 `for` 持续时长、没有 runbook、长尾指标用静态阈值、
SLO 里的路由没有任何告警覆盖。任何一个漏掉，都会以"半夜没人知道"的形式在生产上出现。

**破坏性练习**：给任意一条告警补一个指向不存在文件的 `runbook`，重跑——error 数应不变但要出现
"runbook 文件不存在"的新 error。验证完改回去。

---

## 6 段：CAM 门禁（`*:*` 必须 critical）

```bash
python3 05-automation/lint_cam.py 05-automation/cam_policies/; echo "exit=$?"
```

**验收**：`critical 2 个`，`exit=1`。其中一条是 `action "*:*"`，另一条是写操作配了 `resource: ["*"]`。

**破坏性练习**：打开 `05-automation/cam_policies/ops-minimal.json`，把某个 `resource` 从具体实例
改成 `"*"`，重跑——critical 应变成 3。改回去。

这段的要害：`*:*` + `*` 等于把账号交出去；而"写操作 + `*`"这种半宽策略最容易被漏掉，因为动作名看起来
很收敛。

---

## 7 段：IaC 离线体检（没有 terraform 也能查）

```bash
python3 01-infra/check_refs.py 01-infra/; echo "exit=$?"
```

**验收**：`0 个 error，2 个 warn`（backend 被注释、以及另一条）。

`terraform validate` 要先 `terraform init` 下载 provider，离线机器上常常被跳过——而"跳过校验直接
apply"就是事故起点。`check_refs.py` 用纯文本查四类问题：悬空引用、22/3389/3306 对 `0.0.0.0/0` 开放、
明文密码、state 没配 backend。

**破坏性练习**：把 `01-infra/network.tf` 里安全组的 22 端口来源改成 `0.0.0.0/0`，重跑——error 应 +1。

装了 terraform 的话再加一步（不需要凭据）：`cd 01-infra && terraform fmt -check -recursive`。

---

## 8 段：审计 → 倒推 → 复检（离线版）

```bash
sh 05-automation/free_cos_lab.sh --replay 05-automation/samples/real-20261217.json --user lionc
python3 05-automation/lint_cam.py data/derived-real.json; echo "exit=$?"
```

**验收**：

- 4 段映射出 3 条、去重后 2 条（`LookUpEvents` 是工具自己的调用，会被剔掉）；
- 5 段只列 `cos:PutBucket → qcs::cos:ap-guangzhou:uin/:bucket/<桶名>`，被拒 1 条
  `cvm:DescribeInstances ｜ UnauthorizedOperation`；
- 复检 `零 critical`，`exit=0`。

这条链是自动化那 20% 的核心：**用真实发生过的调用倒推最小权限，再用门禁挡住它**。回放数据来自
真机跑出来的响应（含 `EventSource` 只有一个 `/`、资源名 `prefix//APPID/桶/` 这些真实形状）。

**破坏性练习**：`--replay` 时把 `LAB_REGION` 换成 `ap-beijing`，看资源段里的 region 跟着变——
资源六段式里 region 是硬约束，跨地域授权是常见踩坑点。

---

## 卡住了怎么办

| 现象 | 先查 |
|---|---|
| 某段数字少一条/多一条 | `git status` 看有没有改错的样例文件；`git checkout -- .` 复位 |
| `ModuleNotFoundError` | 本项目零依赖，一定是 cd 错了目录 |
| 第 8 段输出 `unknown:` 动作 | 审计字段对不上，加 `--debug-map` 打印原始事件 |
| 想跑真机实验 | 账户需可写入（欠费会报 `UnavailableForLegalReasons ... arrears`） |

全套一起跑：`sh scripts/run_all.sh`（应 11 PASS / 0 FAIL）。

---

## 跑通记录（2026-12-17，macOS / 离线 / 余额为零）

全部 8 段在 MacBook Air 上以 `sh`（bash 3.2 POSIX）跑通，未产生任何云上调用：

| 段 | 关键数字 | 状态 |
|---|---|---|
| 0 | `Ran 39 tests` / `OK` | ✅ |
| 1-2 | 健康 `exit=0`、三窗静默；故障 `exit=1`，1h/5m 91.1→184.2 page | ✅ |
| 3 | 命中 13 处 / 15 行 / 泄漏 0 / 二次新增 0 | ✅ |
| 4 | 948 条→4 指纹；total 首 900 次 202.2s 75.8%，max 首 3 次 24.7s 9.3% | ✅ |
| 5 | 5 error / 5 warn，`exit=1`（门禁按退出码判，不要 grep 计数） | ✅ |
| 6 | critical 2（`cam:PassRole` / `*:*`），`exit=1` | ✅ |
| 7 | 0 error / 2 warn（明文 `db_password`、backend 被注释） | ✅ |
| 8 | 映射 3 条→去重 2 条；写段仅 `cos:PutBucket`→桶级 qcs；复检 critical 0 | ✅ |

**已踩过的两个环境坑（跨平台复现时先看这里）：**

1. 变量后面紧跟中文时必须写成 `${VAR}`。bash 3.2 在 C locale 下会把多字节字节吃进变量名，
   `set -u` 下直接报 `VAR: unbound variable`——同一个脚本在 Linux 上是好的。
2. 产物要当成一次性文件：每轮开头 `rm -f data/derived-real.json`。否则某一步静默失败时，
   测试会读到上一次的旧文件，把旧结果当新结果（症状是断言里出现本次输入根本没有的动作）。