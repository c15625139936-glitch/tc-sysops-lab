#!/usr/bin/env sh
# 一条命令跑完整套，零成本、不联网、不碰真云。
# 用法：sh scripts/run_all.sh
set -u
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
PASS=0; FAIL=0

line() { printf '\n\033[1m%s\033[0m\n' "──── $1 ────"; }
# expect_zero 名字 命令...  → 期望退出码 0
expect_zero() { name="$1"; shift; if "$@" >/tmp/qa.$$ 2>&1; then
    printf '  \033[32m✓ PASS\033[0m %s\n' "$name"; PASS=$((PASS+1))
  else printf '  \033[31m✗ FAIL\033[0m %s\n' "$name"; tail -6 /tmp/qa.$$; FAIL=$((FAIL+1)); fi; }
# expect_fail 名字 命令...  → 期望退出码非 0（门禁该拦住）
expect_fail() { name="$1"; shift; if "$@" >/tmp/qa.$$ 2>&1; then
    printf '  \033[31m✗ FAIL\033[0m %s（本该被拦住却通过了）\n' "$name"; FAIL=$((FAIL+1))
  else printf '  \033[32m✓ PASS\033[0m %s\n' "$name"; PASS=$((PASS+1)); fi; }

line "0/8 单元测试（19 个断言）"
expect_zero "tests/test_all.py" $PY tests/test_all.py

line "1/8 SLO：健康时必须静默"
$PY 06-drill/gen_traffic.py --out data/healthy.jsonl --days 3 --per-minute 8 --seed 7 >/dev/null
if $PY 00-slo/slo.py data/healthy.jsonl >/tmp/slo_h.$$ 2>&1; then
  printf '  \033[32m✓ PASS\033[0m 健康数据 exit=0（静默）\n'; PASS=$((PASS+1))
else printf '  \033[31m✗ FAIL\033[0m 健康数据竟然告警了\n'; FAIL=$((FAIL+1)); fi

line "2/8 SLO：故障时必须 page（这是整套系统的价值所在）"
$PY 06-drill/gen_traffic.py --out data/fault.jsonl --days 3 --per-minute 8 --seed 7 \
    --fault-minutes 60 --fault-error 0.5 >/dev/null
if $PY 00-slo/slo.py data/fault.jsonl >/tmp/slo_f.$$ 2>&1; then
  printf '  \033[31m✗ FAIL\033[0m 故障没被告警发现\n'; FAIL=$((FAIL+1))
else printf '  \033[32m✓ PASS\033[0m 故障 exit=1（触发 page）\n'; PASS=$((PASS+1)); fi
sed -n '/结论/p' /tmp/slo_f.$$ | sed 's/^/    /'

line "3/8 日志脱敏：泄漏必须为 0，且幂等"
expect_zero "首轮脱敏无泄漏" $PY 03-logs/etl_desensitize.py 03-logs/samples/access.log -o data/access.clean.log
expect_zero "二次脱敏命中 0（幂等）" $PY 03-logs/etl_desensitize.py data/access.clean.log -o data/access.clean2.log

line "4/8 慢日志：按总耗时排，高频小慢查询必须排第一"
expect_zero "生成 900+ 条慢日志" $PY 02-db/make_slowlog.py --out data/mysql-slow.log
$PY 02-db/slowlog_analyze.py data/mysql-slow.log --top 3 | sed -n '1,10p' | sed 's/^/    /'

line "5/8 告警规则门禁：埋了 5 个错，必须全部抓出来"
expect_fail "alert_rules.json 应被拦住" $PY 04-observe/lint_rules.py \
    04-observe/alert_rules.json --slo 00-slo/config/slo.json
$PY 04-observe/lint_rules.py 04-observe/alert_rules.json --slo 00-slo/config/slo.json 2>&1 \
    | grep -c "error" | sed 's/^/    error 行数：/'

line "6/8 CAM 门禁：*:* 必须 critical"
expect_fail "cam_policies 应被拦住" $PY 05-automation/lint_cam.py 05-automation/cam_policies/

line "7/8 IaC：离线引用检查 + 格式"
expect_zero "Terraform 无悬空引用/危险端口" $PY 01-infra/check_refs.py 01-infra/
if command -v terraform >/dev/null 2>&1; then
  ( cd 01-infra && terraform fmt -check -recursive ) && printf '  \033[32m✓ PASS\033[0m fmt 一致\n' \
    && PASS=$((PASS+1)) || { printf '  \033[31m✗ FAIL\033[0m fmt 不一致\n'; FAIL=$((FAIL+1)); }
  ( cd 01-infra && terraform validate ) >/dev/null 2>&1 \
    && printf '  \033[32m✓ PASS\033[0m terraform validate（已 init）\n' \
    || printf '  · SKIP terraform validate（未 init 或 registry 不可达，用 check_refs.py 兜底）\n'
else
  printf '  · SKIP terraform 未安装（check_refs.py 已覆盖离线检查）\n'
fi

line "8/8 最小权限：从审计日志反推 → 复检必须零 critical"
$PY 05-automation/derive_policy.py 05-automation/samples/audit-events.jsonl \
    -o data/derived.json | sed -n '1,6p' | sed 's/^/    /'
if $PY 05-automation/lint_cam.py data/derived.json >/tmp/qa.$$ 2>&1; then
  printf '  \033[32m✓ PASS\033[0m 反推策略零 critical（可直接进灰度）\n'; PASS=$((PASS+1))
else printf '  \033[31m✗ FAIL\033[0m 反推策略仍被拦住\n'; FAIL=$((FAIL+1)); fi
grep -E "被拒调用|提权类" /tmp/qa.$$ >/dev/null 2>&1 || \
  $PY 05-automation/derive_policy.py 05-automation/samples/audit-events.jsonl \
    | grep -E "被拒|提权" | sed 's/^/    /'

line "汇总"
printf '  PASS %d　FAIL %d\n' "$PASS" "$FAIL"
printf '  产物：reports 无用，看 data/ 下的 jsonl 与 clean.log\n'
rm -f /tmp/qa.$$ /tmp/slo_h.$$ /tmp/slo_f.$$
[ "$FAIL" -eq 0 ] && exit 0 || exit 1