# tc-sysops-lab：一条下单链路，从建起来到被打挂一次再修好

对着**腾讯云运维高级工程师认证**的六个知识域搭的实战项目。它不是一个"演示 demo"，
而是一套**能本地跑、能验收、能搬到真云**的运维工程：SLO 定义、IaC、数据库、日志、可观测、自动化六块全串在一条业务链路上。

> 目标不是"跑通脚本"，而是让你能回答考卷和面试里真正会问的那句：
> **「这条链路挂了，你怎么知道？知道之后你怎么判断该止损还是该修？」**

## 为什么是「一条链路 + 一次故障」

六个知识域单看是六门课，串起来只有一条线：**业务目标 → 架构 → 数据 → 证据 → 告警 → 处置**。
所以项目用一个场景贯穿：`order-api` 下单链路。它有一个 SLO、两台跨 AZ 的 CVM、一个 CLB、一套 MySQL、
一份脱敏后的日志、一组燃烧率告警、一套 CAM 最小权限。然后在最后 60 分钟注入一次 503 事故，
让整套系统自己把事故叫出来。

## 项目状态：已结项（2026-12-17）

八段离线演练全部跑通，全程零云调用、零花费；此后不再新增功能。

- **已验证**：39 个单测 / 11 段 `run_all` 全绿；SLO 双窗口燃烧率、脱敏 13 处零泄漏且幂等、
  948 条慢日志归并为 4 指纹、告警门禁 5 error、CAM 门禁 2 critical、IaC 静态体检 0 error、
  审计回放 3 条→去重 2 条倒推出仅含 `cos:PutBucket` 的桶级策略。
- **挂起（需账户可写）**：真机三段（建桶/上传/倒推）、三个残留桶的清理、
  `cos:PutObject` 是否进 CloudAudit 的验证。账户欠费期间这三项都做不了，也不影响其余验收。
- **复现**：`sh scripts/run_all.sh`（3 秒）；细节与每段验收数字见 [`docs/offline-drill.md`](docs/offline-drill.md)。

## 快速开始（零成本、不联网）

```bash
sh scripts/run_all.sh
```

10 项验收，全绿约 3 秒。要求：Python ≥ 3.9，无第三方依赖。Terraform 可选（没装会自动跳过联网校验）。

## 六域与代码的对应关系

| 知识域 | 权重 | 项目位置 | 可验收的东西 |
| --- | --- | --- | --- |
| 系统维护理论 | 4% | `00-slo/`、`docs/00-ownership-maturity.md` | SLI/SLO/错误预算/燃烧率真算；责任共拥矩阵；成熟度自评三问 |
| 系统生态运营 | 20% | `01-infra/`（VPC/CVM/CLB/CBS/COS）、`network.tf` 的安全组引用 | `check_refs.py` 零 error；`terraform fmt` 一致 |
| 数据库运维 | 20% | `02-db/`、`slowlog_analyze.py` | 948 条慢日志归并成 4 个指纹，高频 0.22s 查询占 76% 库时间排在首位 |
| 日志服务 | 16% | `03-logs/`、`etl_desensitize.py`、`docs/03-cls-playbook.md` | 脱敏泄漏 0、幂等命中 0；19 位订单号不被误伤 |
| 可观测平台 | 20% | `04-observe/`、`slo.py` 的燃烧率 | 健康静默 / 故障 page；规则门禁抓出 5 个错 |
| 自动化运维 | 20% | `05-automation/`、`06-drill/` | CAM `*:*` 判 critical；故障演练脚本可复现 |

## 八步操作（每步都有验收标准）

### 第 1 步：先定义"什么叫坏"（4% + 贯穿全部）

看 `00-slo/config/slo.json`：三条路由、三个可用性目标、一个 300ms 延迟线。

```bash
python3 06-drill/gen_traffic.py --out data/healthy.jsonl --days 3 --per-minute 8
python3 00-slo/slo.py data/healthy.jsonl        # 退出码 0 = 静默
```

**验收**：三条路由的「预算已烧」都接近 0，三条燃烧率规则全部「静默」。

要点：`4xx` 不算不可用（只有 5xx 算），因为把客户端错误算进 SLO 会掩盖真实故障。

### 第 2 步：造一次事故，看系统自己叫不叫（4% + 20% 可观测）

```bash
python3 06-drill/gen_traffic.py --out data/fault.jsonl --days 3 --per-minute 8 \
    --fault-minutes 60 --fault-error 0.5
python3 00-slo/slo.py data/fault.jsonl          # 退出码 1 = 触发 page
```

**验收**：输出里出现 `🔥 触发 page`，且 **1h/5m 和 6h/30m 两档同时触发**——这就是多窗口多燃烧率：
单看短窗会被抖动骗，单看长窗会慢到用户先投诉。

### 第 3 步：把架构写成代码（20% 生态运营）

```bash
python3 01-infra/check_refs.py 01-infra/     # 0 error
terraform fmt -check -recursive 01-infra/    # 格式一致
```

**验收**：0 error。两个 warn 是故意留的教学点——`db_password` 有明文默认值（会随 state 落盘）、
`backend` 被注释（多人协作会覆盖 state）。上线前这两条必须清掉。

要点：`app_from_lb` 那条规则用**安全组 ID 引用**而不是网段。CLB 扩容换 IP 时规则不用改。

### 第 4 步：数据库不是"配好就完"（20% 数据库）

```bash
python3 02-db/make_slowlog.py --out data/mysql-slow.log
python3 02-db/slowlog_analyze.py data/mysql-slow.log
python3 02-db/slowlog_analyze.py data/mysql-slow.log --sort max   # 换排序，第一名换人
```

**验收**：默认排序第一名是 900 次 × 0.22s（占 76%）；`--sort max` 第一名是那条 8.2s 报表（只占 9%）。
**两种排序给出不同结论，这就是为什么要按总耗时排**——按单次最慢去优化，你会修错东西。

### 第 5 步：日志先脱敏，再谈分析（16% 日志）

```bash
python3 03-logs/etl_desensitize.py 03-logs/samples/access.log -o data/access.clean.log
python3 03-logs/etl_desensitize.py data/access.clean.log -o /tmp/x.log   # 应命中 0
```

**验收**：泄漏 0；二次运行命中 0（幂等）；`2026121600012345678` 这个 19 位订单号**原样保留**。

最后一条是重点：脱敏规则写宽了会把订单号切成手机号，业务数据就废了；写窄了会漏身份证。
用 `(?<!\d)` / `(?!\d)` 卡边界，不要用 `\b`（中文和数字相邻时不可靠）。

### 第 6 步：告警要过门禁（20% 可观测）

```bash
python3 04-observe/lint_rules.py 04-observe/alert_rules.json --slo 00-slo/config/slo.json
```

**验收**：退出码 1，抓出 5 个 error —— 缺 runbook、`for=0s`、百分比写成 `80`、缺 owner ×2。
外加 5 个 warn：长尾指标用了静态阈值、page 的 `for` 太短、`/api/cart` 没有任何告警守着。

改成 0 error 之后，退出码变 0，才能进 CI。**这就是"可观测性即代码"的最小闭环。**

### 第 7 步：权限与演练（20% 自动化 + 贯穿）

```bash
python3 05-automation/lint_cam.py 05-automation/cam_policies/
```

**验收**：`over-privileged.json`（`*:*`）判 critical，退出码 1；`ops-minimal.json` 无 critical 也无 high。

然后读一遍 `docs/06-postmortem.md`，把第 2 步那次事故填进去。
**注意根因那一栏**：「张三没看文档」不是根因，「文档不是必经路径」才是。

### 第 8 步：权限不是"想"出来的，是"倒推"出来的（20% 自动化）

```bash
python3 05-automation/derive_policy.py 05-automation/samples/audit-events.jsonl -o data/derived.json
python3 05-automation/lint_cam.py data/derived.json      # 复检：critical 0 / high 0
```

**验收**：只读 10 个 + 写 5 个（写操作各绑一条 `qcs::` 资源）；提权类 2 个只在告警栏出现、**没进策略**；
被拒调用 2 条单独列出；复检零 critical 零 high，可直接进灰度。

这一步是整个自动化域最容易被讲成概念的地方。真实做法只有一条：

```
CloudAudit 导出真实调用 → derive_policy.py 倒推 → lint_cam.py 复检 → 影子策略并跑 7 天 → 切正式
```

凭记忆写 policy 一定往「多给」偏，因为它无法回答"这条到底有没有人用"。

### 零成本演练（没有账号/不想花钱时走这条）

```bash
python3 05-automation/derive_policy.py 05-automation/samples/audit-events-cam.jsonl \
    -o data/derived-cam.json
python3 05-automation/lint_cam.py data/derived-cam.json      # 0 / 0 / 0 / 0
```

这条样本**只含 CAM 自身接口**（`ListPolicies` / `GetPolicy` / `CreatePolicy` / `AttachUserPolicy`…）。
CAM 与 CloudAudit 都永久免费，所以拿它们做演练，账单恒为 0。资源级授权用 `qcs::cam:...:policy/<名>`
演示六段式，动作收敛用 `cam:DescribeUser`（具体 API）而不是 `cam:*`，条件收敛照样加 `ip_equal`。

结论：**"三个抓手"根本不需要买服务器**。它练的是读日志、倒推、复检三件事，不是 CVM 本身。

### 零成本真机实验（要真实 cos:PutObject 事件，但不想花钱）

```bash
sh 05-automation/free_cos_lab.sh --dry-run    # 先验管道，不碰账号
sh 05-automation/free_cos_lab.sh              # 真跑：建桶 → 传 3 个 1KB 对象 → 越权探测 → 等审计 → 倒推 → 删桶
```

为什么账单恒为 0：CAM 与 CloudAudit 永久免费；3 个 1KB 对象的存储费是 1e-6 元量级，被新用户免费额度覆盖；
脚本 `trap EXIT` 里删对象 + 删桶，账号不留资源。要留证据就加 `--keep`，它会把桶名打出来提醒你删。

三个排查用的开关，遇到怪输出时按顺序试：

| 开关 | 作用 | 什么时候用 |
|---|---|---|
| `--user lionc` | 只认这个身份的事件 | 账号里还有 root 在控制台点点点，倒推被污染 |
| `--debug-map` | 打印第一条**原始**审计事件 | 事件认不出服务名、动作名是空的 |
| `--wait 900` | 把等审计的时间放宽 | 官方延迟 5–10 分钟，偶尔更久 |
| `--probe` | 只查最近 30 分钟的原始事件，不碰账号 | 怀疑"审计里根本没有我的调用"时，先看这个 |

倒推窗口只覆盖**本次实验**（起点往前 120 秒容时钟偏差）。这一点必须写死，否则上一轮的旧桶、
旧越权探测会一起被倒推进策略里——第一次真跑就踩了这个坑，`data/derived-real.json` 里混进了
一张已经删掉的桶的 `cos:PutBucket`。

#### 一条线练完六域：`docs/offline-drill.md`

八段带验收数字的离线演练，不需要 tccli / 密钥 / 网络，也不产生费用。每段都有「破坏性练习」——
故意把配置改坏一次，看门禁抓不抓得住，比读十遍文档有用。

#### 账号欠费 / 不想花钱时怎么继续

真机实验只是"真实事件源"，不是项目主线。不充值也能把这条链走完：

| 方式 | 命令 | 说明 |
|---|---|---|
| 离线回放 | `sh 05-automation/free_cos_lab.sh --replay 05-automation/samples/real-20261217.json` | 拿真实抓过的审计响应走完 4–6 段，不联网、不需要密钥、不产生任何费用 |
| 纯夹具 | `sh 05-automation/free_cos_lab.sh --dry-run` | 字段更全的假数据，覆盖边界形状 |
| 只读探测 | `sh 05-automation/free_cos_lab.sh --probe` | 只查最近 30 分钟审计，不建桶不写对象 |

欠费状态下 COS 写操作会被直接拒：`Code: UnavailableForLegalReasons ... arrears`。
注意**建桶仍可能成功**，所以"能建桶"不能用来判断账号是否正常。

**tccli cos 有一个要命的习惯**：操作失败时退出码仍然是 0，只在 stdout 写一行
`FinishWithError: ... OK num: 0(err 1)`。任何 `tccli cos ... && echo 成功` 的写法都是假的。
脚本里统一走 `cos_or_fail`，看输出而不是看退出码——否则会出现"✓ PutObject"但其实一个字节都没上去，
紧接着"审计里没有 PutObject"就会被误判成审计的问题。

**关于 cos:PutObject 到底进不进审计（未验证，别当结论背）**：目前观察到的现象是
「抓得到 `PutBucket`（管理事件），抓不到 `PutObject`」。但这几次真跑的上传其实**全都失败了**
（先是 tccli 静默失败，后来是账户欠费），对象根本没上去，所以那份"审计里没有 PutObject"的记录
不能作为证据。

诚实的说法是：`PutObject` 属于对象级（数据面）操作，很可能不在默认的事件历史里，需要单独开
数据事件或走 COS 自己的日志——这是**待验证的假设**。验证方法很便宜：等账户能写入，上传真的成功一次，
再跑 `--probe` 看有没有 `PutObject`。有，说明假设错了；没有，才算证实。

还有一个更阴的坑：查询窗口的 **END 必须每轮重算**。审计是延迟落库的，如果 END 只在开头算一次，
窗口就冻结在"实验开始那一刻"，5–10 分钟后才落库的 PutObject 正好落在窗口之外——现象是"桶建了、
对象传了、越权也触发了，但等满 15 分钟一条事件都抓不到"。`tests/test_all.py::test_poll_window_moves_forward`
用 stub 把这条钉死了（断言多次轮询的 EndTime 必须递增）。

`cloudaudit:LookUpEvents` 和 `sts:GetCallerIdentity` 会在去重阶段被丢掉：那是对审计工具自己的调用，
把它写进策略等于"我允许我自己查审计"，是自证循环。

真跑需要 **子账号**密钥（`TENCENTCLOUD_SECRET_ID/KEY`）。tccli 是 pip 包，`brew` 里没有：

```bash
brew install pipx && pipx ensurepath && pipx install tccli    # 重开终端后 tccli 才在 PATH
IP=$(curl -s ifconfig.me)
jq --arg ip "$IP/32" '.statement[0].condition.ip_equal["qcs:ip"]=[$ip]' \
   05-automation/cam_policies/cos-free-lab.bootstrap.json > /tmp/cos-lab.json
tccli cam CreatePolicy --policyName cos-free-lab --policyDocument "$(cat /tmp/cos-lab.json)"
```

> **为什么有两个引导策略文件**：`cos-free-lab.bootstrap.json` 是收敛后的形态（带 `qcs::` 前缀 + IP 条件，
> 门禁 `0/0/0/0`），但它要求你事先知道 APPID；`cos-free-lab.wide.json` 是临时宽策略（`resource: ["*"]`），
> 门禁会判 1 high + 1 medium——**这是故意的**：先给它跑出真实审计事件，再用 `derive_policy.py` 倒推成窄策略。
> 宽 → 审计 → 窄，这才是完整闭环；只拿窄策略演示，你永远看不到它是怎么被推出来的。

`cos-free-lab.bootstrap.json` 本身就是个正面样本：动作全是具体 API、资源收敛到 `sysops-lab-*` 前缀、
带 `qcs:ip` 条件，所以门禁给它 `0/0/0/0`。
脚本第 3 步故意调一次 `cvm:DescribeInstances`，被拒才是对的——那是你的第一条
`UnauthorizedOperation` 事件，收敛闭环就靠它。

## 三个抓手怎么落地（对应 CAM 的动作 / 资源 / 条件）

1. **动作收敛**：`*:*` → `cvm:*` → `cvm:StartInstances`。用 `derive_policy.py` 从 `eventSource` 取服务前缀、
   从 `eventName` 取动作名，**不手写**。注意 `cdb:*` 这种服务级通配仍是 high，只有具体 API 才算收敛完成。
2. **资源收敛**：写操作一律 `qcs::<服务>:<地域>:uin/:<类型>/<ID>`；只读的 Describe/List/Get
   多数不支持资源级授权，硬写具体资源会被 403，所以那一段给 `*` 是**正确**的，不是偷懒。
3. **条件收敛**：`ip_equal` + `qcs:ip`（办公网/堡垒机 CIDR）、`numeric_less_equal` + `qcs:current_time`（策略到期）、
   `qcs:mfa`。目的是让「密钥泄露」≠「密钥可用」。

反例警示：`cam:PassRole`、`cam:AttachUserPolicy`、`cam:CreatePolicyVersion`、`sts:AssumeRole`
是提权链的动作，**永远不自动生成**，只能人工加 + 配 MFA + 单独审批。

## 目录

```
00-slo/          SLI/SLO/错误预算/燃烧率（可跑）+ 责任共拥与成熟度
01-infra/        Terraform：VPC/子网/安全组/CVM/CLB/MySQL/COS/CBS + 离线体检
02-db/           慢日志归因（可跑）+ 真格式样本 + 备份策略
03-logs/         ETL 脱敏（可跑）+ CLS 采集配置 + 检索手册
04-observe/      告警规则（埋了 5 个错）+ 规则门禁（可跑）+ 分层看板
05-automation/   CAM 策略（好/坏对照）+ 权限门禁 + 审计反推（可跑）+ 5 份 runbook
06-drill/        流量生成器（可跑）+ 演练与复盘
docs/            责任共拥、成熟度、CLS 手册、可观测分层、复盘模板
tests/           25 个断言，覆盖上面全部可跑部件
```

## 什么时候花钱上真云

只有这段需要账号和钱（约 1 小时，几十元）：

```bash
export TENCENTCLOUD_SECRET_ID=...      # 用子账号，别用主账号
export TENCENTCLOUD_SECRET_KEY=...
cd 01-infra && terraform init && terraform plan     # 先看 plan，重点看有没有 0.0.0.0/0:22
terraform apply -auto-approve
terraform output verify_commands                    # 按输出逐条验证
terraform destroy                                   # 当天销毁
```

**顺序原则**：先本地把门禁跑绿，再上云。上云之后第一件事不是看面板，是跑一遍 `verify_commands`。

## 三个必须记住的结论

1. **告警要从"用户体验层"出，不从"主机指标层"出。** CPU 高不是故障，下单失败才是。
2. **备份策略不是备份。** 恢复了才算。恢复演练写进清单，不是写进愿望。
3. **任何一项优化，如果让可靠/安全/成本之一不可逆地变差，那不是优化，是转移风险。**
4. **权限清单不能凭记忆写。** 从审计日志倒推是唯一能自证"不多给"的方法。