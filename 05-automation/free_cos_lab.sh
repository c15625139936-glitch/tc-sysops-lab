#!/bin/sh
# 零成本真机实验：用 COS 免费额度产生真实的 cos:PutObject 事件，
# 再从 CloudAudit 把它倒推成最小权限策略。
#
# 为什么这样就够：
#   - CAM / CloudAudit 本身永久免费；
#   - 只传 3 个 ≤1KB 的文本对象，存储费按 GB/月 计，1KB 量级是 1e-6 元；
#   - 建完删完，账号里不留资源，账单不会自己长大。
#
# 用法：
#   sh 05-automation/free_cos_lab.sh --dry-run     # 不碰账号，先验证整条管道通不通
#   sh 05-automation/free_cos_lab.sh               # 真跑，结束自动删桶
#   sh 05-automation/free_cos_lab.sh --keep        # 保留桶和对象（调试用，记得自己删）
#   sh 05-automation/free_cos_lab.sh --replay data/.page.json
#                                                 # 离线：拿真实审计响应回放 4-6 段，不碰账号、不欠费也能练
#
# 前置：装 tccli，且用「只有 COS 权限的子账号」密钥
#   pipx install tccli   # 或 pip install tccli
#   export TENCENTCLOUD_SECRET_ID=...       # 子账号，不是主账号
#   export TENCENTCLOUD_SECRET_KEY=...
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
REGION=${LAB_REGION:-ap-guangzhou}
WAIT_MAX=${LAB_WAIT:-720}          # 审计事件延迟 5-10 分钟，最多等 12 分钟
POLL_INT=${LAB_POLL:-60}           # 轮询间隔，本地测时可调小
DRY=0
KEEP=0
USER_FILTER=""
DEBUG_MAP=0
PROBE=0
REPLAY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --keep) KEEP=1 ;;
    --wait) shift; WAIT_MAX=$1 ;;
    --user) shift; USER_FILTER=$1 ;;          # 只看某个身份的事件，默认全部
    --debug-map) DEBUG_MAP=1 ;;               # 打印第一条原始事件，排查字段对不上
    --probe) PROBE=1 ;;                       # 只查审计、不碰账号：看最近 30 分钟有什么
    --replay) shift; REPLAY=${1:-} ;;         # 离线回放：拿真实抓过的 page.json 走完 4-6 段
    *) echo "未知参数：$1"; exit 2 ;;
  esac
  shift
done

STAMP=$(date +%m%d%H%M)
RUN_START=$(date +%s)              # 本次实验起点：审计只取这之后的事件，否则上一轮的历史会污染倒推
SINCE=$((RUN_START-120))           # 往回 120 秒容时钟偏差；dry-run 时被置 0

BUCKET_FILE="$ROOT/data/.cos-lab-bucket"
BUCKET=""   # 真正的名字在 1/6 段拼：COS 要求 <name>-<APPID>
AUDIT="$ROOT/data/audit-real.jsonl"

# CloudAudit → 我们脚本的 jsonl 格式。字段名做兼容，ClouAudit 各版本略有差异。
JQ_MAP='
def parsed: if type=="string" then (fromjson? // {}) else . end;
def firstres: (.Resources // {}) | if type=="array" then (.[0] // {}) else . end;
.Events[]?
| select($user == "" or ((.Username // "") == $user))
| (.CloudAuditEvent | parsed) as $c
| select($since == 0 or (((.EventTime // $c.eventTime // "0") | tostring | (tonumber? // 0)) >= $since))
| firstres as $r
| ((.EventSource // $c.eventSource // "") | tostring) as $es
# 真实审计里 EventSource 可能是 "cos.ap-guangzhou.api.tencentyun.com/"、也可能只是一个 "/"，
# 所以先切域名再洗掉所有非字母数字，别让它变成 svc="/" 这种鬼东西
| ((if $es == "" then "" else $es | split(".")[0] end) | ascii_downcase | gsub("[^a-z0-9]"; "")) as $svc_a
| (($r.ResourceType // $c.resourceType // "") | tostring | ascii_downcase | gsub("[^a-z0-9]"; "")) as $rt_a
| (if $svc_a != "" then $svc_a
   elif $rt_a != "" then $rt_a
   elif (($r.ResourceName // "") | tostring | startswith("prefix//")) then "cos"
   else "unknown" end) as $svc
| (if $svc == "cos" then "bucket" else (if $rt_a == "" then "unknown" else $rt_a end) end) as $rt
# COS 资源名是 prefix//<APPID>/<桶名>/<key>：策略要绑桶，不是绑单个对象
| (($r.ResourceName // $c.resourceName // "") | tostring) as $rid0
| (if $svc == "cos" and ($rid0 | contains("/"))
   then ($rid0 | sub("/+$"; "") | split("/") | if .[0] == "prefix" then (.[3] // .[-1]) else .[-1] end)
   else $rid0 end) as $rid
| {
    eventName:    ((.EventName // $c.eventName // "") | tostring),
    eventSource:  $svc,
    resourceType: $rt,
    resourceId:   $rid,
    region:       ((.ResourceRegion // $c.eventRegion // "") | tostring),
    errorCode:    (if (($c.apiErrorMessage // "") | tostring) != "" then ($c.apiErrorMessage | tostring)
                   elif ((.ErrorCode // 0) | tostring) != "0" then ("ERR_" + (.ErrorCode | tostring))
                   else "" end),
    eventTime:    ((.EventTime // $c.eventTime // "") | tostring
                   | if test("^[0-9]+$") then (tonumber | todate) else . end),
    isRead:       ((($c.actionType // "") | tostring) == "Read")
  }'

say() { printf '\n\033[1m──── %s ────\033[0m\n' "$1"; }
ok()  { printf '  \033[32m✓\033[0m %s\n' "$1"; }
bad() { printf '  \033[31m✗\033[0m %s\n' "$1"; }

cleanup() {
  # 前置检查就挂了的话，账号里什么都没有，别去删不存在的桶
  [ -n "$BUCKET" ] || return 0
  if [ "$KEEP" = "1" ] || [ "$DRY" = "1" ] || [ -n "$REPLAY" ]; then
    [ "$KEEP" = "1" ] && printf '\n  ⚠ 保留了桶 %s，用完请执行：\n    tccli cos delete_bucket --bucket %s --force true --region %s\n' "$BUCKET" "$BUCKET" "$REGION"
    return 0
  fi
  say "清理（这一步才是「不花钱」的关键）"
  for f in lab-1.txt lab-2.txt lab-3.txt; do
    cos_or_fail "删除对象 $f" tccli cos delete --bucket "$BUCKET" --cos_key "$f" --region "$REGION" \
      && ok "删除对象 $f" || true
  done
  if cos_or_fail "删除桶 $BUCKET" tccli cos delete_bucket --bucket "$BUCKET" --force true --region "$REGION"; then
    ok "删除桶 $BUCKET"
    rm -f "$BUCKET_FILE"
  else
    printf '      残留对象：tccli cos list --bucket %s --region %s\n' "$BUCKET" "$REGION"
    printf '      手动清桶：tccli cos delete_bucket --bucket %s --force true --region %s\n' "$BUCKET" "$REGION"
  fi
}
trap cleanup EXIT INT TERM

# tccli cos 的坑：操作失败时退出码也是 0，只在 stdout 写 FinishWithError / err N。
# 只判 rc 会得到"✓ 成功"的假象，所以统一看输出。
cos_or_fail() {
  _what=$1; shift
  _out=$("$@" 2>&1) && _rc=0 || _rc=$?
  case "$_out" in
    *FinishWithError*|*"err "[1-9]*|*Error:*)
      bad "$_what 失败"
      printf '%s\n' "$_out" | tail -6 | sed 's/^/      /'
      case "$_out" in
        *arrears*|*"欠费"*|*UnavailableForLegalReasons*)
          printf '      → 账号欠费（arrears）。这个脚本一行都跑不动，跟权限无关：\n'
          printf '        费用中心 → 充值/结清欠款，然后原命令重跑即可。\n'
          printf '        顺带看一眼账单明细：本实验只值 1e-6 元，欠费多半是别的按量资源在跑。\n' ;;
      esac
      return 1 ;;
  esac
  [ "$_rc" -eq 0 ] || { bad "$_what 失败（rc=${_rc}）"; printf '%s\n' "$_out" | tail -6 | sed 's/^/      /'; return 1; }
  case "$_out" in
    *"OK num: 0"*) bad "$_what 失败：输出里 OK num 是 0，一个对象都没传上去"
      printf '%s\n' "$_out" | tail -6 | sed 's/^/      /'; return 1 ;;
  esac
  return 0
}

rm -f "$ROOT/data/derived-real.json"   # 防止读到上一次的产物，把旧结果当成这次的结果
say "0/6 前置检查"
mkdir -p "$ROOT/data"
AUDIT_ARGS=""
[ "$DRY" = "1" ] && SINCE=0
if [ -n "$REPLAY" ]; then
  [ -f "$REPLAY" ] || { bad "回放文件不存在：$REPLAY"; exit 1; }
  ok "回放模式：${REPLAY}（不碰账号、不联网、不需要密钥）"
elif [ "$DRY" = "1" ]; then
  ok "dry-run：跳过账号与网络，直接用夹具验证管道"
else
  command -v tccli >/dev/null 2>&1 || { bad "没装 tccli（brew 没这个 formula）：brew install pipx && pipx install tccli"; exit 1; }
  ok "tccli $(tccli --version 2>/dev/null | head -1)"
  [ -n "${TENCENTCLOUD_SECRET_ID:-}" ] || { bad "缺 TENCENTCLOUD_SECRET_ID（务必用子账号）"; exit 1; }
  [ -n "${TENCENTCLOUD_SECRET_KEY:-}" ] || { bad "缺 TENCENTCLOUD_SECRET_KEY"; exit 1; }
  ok "密钥已就位：$(printf %.8s "$TENCENTCLOUD_SECRET_ID")…（子账号？确认一下）"
  ok "地域 $REGION"

  # 审计身份可以独立：真实环境里"干活的账号"通常没有读审计的权限。
  AUDIT_ARGS=""
  if [ -n "${LAB_AUDIT_SECRET_ID:-}" ]; then
    AUDIT_ARGS="--secretId $LAB_AUDIT_SECRET_ID --secretKey $LAB_AUDIT_SECRET_KEY"
    ok "审计用独立身份：$(printf %.8s "$LAB_AUDIT_SECRET_ID")…"
  else
    ok "审计沿用当前身份（若它没有 cloudaudit:LookUpEvents，第 4 步会拉空）"
  fi

  # 提前探一次，别等 12 分钟才发现没权限
  P_START=$(($(date +%s)-600)); P_END=$(date +%s)
  if ! tccli cloudaudit LookUpEvents --StartTime "$P_START" --EndTime "$P_END" \
        --MaxResults 1 --region "$REGION" $AUDIT_ARGS >/dev/null 2>/tmp/lab.probe; then
    bad "审计接口不通，现在停下比等 12 分钟好："
    sed 's/^/      /' /tmp/lab.probe | head -3
    bad "若是 UnauthorizedOperation/AuthFailure：给当前身份补 cloudaudit:LookUpEvents，"
    printf '      或用主账号拉审计：export LAB_AUDIT_SECRET_ID=... LAB_AUDIT_SECRET_KEY=...\n'
    exit 1
  fi
  ok "审计接口可用"
fi

if [ "$PROBE" = "1" ]; then
  P_END=$(date +%s); P_START=$((P_END-1800))
  tccli cloudaudit LookUpEvents --StartTime "$P_START" --EndTime "$P_END" \
    --MaxResults 20 --region "$REGION" $AUDIT_ARGS > "$ROOT/data/.page.json" 2>/tmp/lab.err \
    || { sed 's/^/  /' /tmp/lab.err | head -3; exit 1; }
  printf '最近 30 分钟审计事件（不过滤，最多 20 条）：\n'
  printf '  %-20s %-14s %-34s %-8s %s\n' 时间 身份 事件名 服务 错误码
  jq -r '(.Events // [])[] | [((.EventTime | tostring | (tonumber? // 0) | todate)),
        (.Username // "(空)"), (.EventName // "?"),
        (.EventSource // "(空)"), ((.ErrorCode // 0) | tostring)] | @tsv' "$ROOT/data/.page.json" \
    | awk -F'\t' '{printf "  %-20s %-14s %-34s %-8s %s\n", $1, $2, $3, $4, $5}'
  printf '  合计 %s 条；身份分布：%s\n' "$(jq '.Events | length' "$ROOT/data/.page.json")" \
    "$(jq -r '[.Events[]? | (.Username // "(空)")] | group_by(.) | map("\(.[0])×\(length)") | join(", ")' "$ROOT/data/.page.json")"
  exit 0
fi



[ "$DRY" = "1" ] && SINCE=0
if [ -n "$REPLAY" ]; then
  say "1-3/6 建桶 / 上传 / 越权探测 —— 回放模式跳过"
  ok "用的是已经发生的真实调用，直接进第 4 段映射"
  SINCE=0
  cp "$REPLAY" "$ROOT/data/.page.json"
elif [ "$DRY" = "1" ]; then
  say "1-3/6 建桶 / 上传 / 越权探测 —— dry-run 跳过"
  ok "真实执行时会 PutBucket → PutObject×3 → 一次 cvm:DescribeInstances（应被拒，制造拒绝事件）"
  cp "$ROOT/05-automation/samples/cloudaudit-page.json" "$ROOT/data/.page.json"
else
  say "1/6 建桶（私有读写，不开版本控制、不开静态网站）"
  APPID=${LAB_APPID:-}
  if [ -z "$APPID" ]; then
    # GetCallerIdentity 的 AccountId 是主账号 UIN，不是 APPID，别拿它拼桶名。
    # list_buckets 的输出格式随版本变（表/JSON），用正则从桶名尾巴里抠 APPID 最稳。
    APPID=$(tccli cos list_buckets --region "$REGION" 2>/dev/null \
            | grep -o '[a-z0-9-]*-[0-9]\{8,\}' | head -1 | sed 's/.*-//')
  fi
  case "$APPID" in ''|*[!0-9]*) APPID="" ;; esac
  [ -n "$APPID" ] || {
    bad "拿不到 APPID。账号中心 → 账号信息 → APPID，然后："
    printf '      export LAB_APPID=<那串数字>\n'; exit 1; }
  RAND=$(head -c 3 /dev/urandom | od -An -tx1 | tr -d ' \n')
  BUCKET="sysops-lab-$STAMP-$RAND-$APPID"   # COS 桶名规则：小写字母/数字/-，且必须以 -APPID 结尾
  ok "桶名 ${BUCKET}（APPID=${APPID}）"
  cos_or_fail "建桶 $BUCKET" \
    tccli cos create_bucket --bucket "$BUCKET" --acl private --region "$REGION" \
    || { rm -f "$BUCKET_FILE"; exit 1; }
  printf '%s' "$BUCKET" > "$BUCKET_FILE"
  ok "桶 ${BUCKET}（名已记在 data/.cos-lab-bucket，便于事后核对）"

  say "2/6 上传 3 个 ≤1KB 对象（存储费量级 1e-6 元）"
  i=1
  while [ $i -le 3 ]; do
    printf 'sysops-lab free-tier probe %s %s\n' "$i" "$(date -u +%FT%TZ)" > "$ROOT/data/lab-$i.txt"
    cos_or_fail "PutObject lab-$i.txt" \
      tccli cos upload --bucket "$BUCKET" --local_path "$ROOT/data/lab-$i.txt" \
      --cos_key "lab-$i.txt" --region "$REGION" \
      || { bad "上传失败就不用等审计了：先解决上面那条报错（欠费→充值；权限→补策略），再重跑"; exit 1; }
    ok "PutObject lab-$i.txt（已确认落盘）"
    i=$((i+1))
  done

  say "3/6 制造一次"被拒"调用（这是收敛闭环的入口）"
  if tccli cvm DescribeInstances --region "$REGION" >/dev/null 2>&1; then
    bad "居然成功了 —— 说明这个子账号权限过大，先收敛再练"
  else
    ok "cvm:DescribeInstances 被拒（预期），云审计会记 UnauthorizedOperation"
  fi
fi

# 翻页失败分两种：NextToken 越界（本页拿到就够，继续）vs 其他（权限/网络，说清楚再停）
note_page_err() {
  if grep -q "NextToken" /tmp/lab.err 2>/dev/null; then
    printf '  · 翻页被拒（NextToken 越界），本页已入账，用已抓到的继续\n'
  else
    sed 's/^/      /' /tmp/lab.err | head -3
  fi
}

say "4/6 等审计落库并导出（官方延迟 5–10 分钟，这里最多等 $WAIT_MAX 秒）"
START=$((RUN_START-120))   # 往回 120 秒容时钟偏差，再早的都是旧账；END 每轮重算（见下）
: > "$AUDIT"
waited=0
[ "$DRY" = "1" ] && SINCE=0
if [ "$DRY" = "1" ] || [ -n "$REPLAY" ]; then
  if ! jq -c --arg user "$USER_FILTER" --argjson since "$SINCE" "$JQ_MAP" \
        "$ROOT/data/.page.json" >> "$AUDIT" 2>/tmp/lab.map.err; then
    bad "映射失败（jq 报错）："
    sed 's/^/      /' /tmp/lab.map.err | head -5
    exit 1
  fi
  n=$(wc -l < "$AUDIT" | tr -d ' ')
  ok "从$( [ -n "$REPLAY" ] && echo 回放 || echo 夹具 )映射出 ${n} 条事件"
  if [ "$n" = "0" ]; then
    bad "一条都没映射出来：要么 page.json 结构不对，要么 --user 过滤掉了所有身份"
    printf '      原始事件数：%s，身份分布：%s\n' \
      "$(jq '.Events | length' "$ROOT/data/.page.json" 2>/dev/null || echo '?')" \
      "$(jq -r '[.Events[]? | (.Username // "(空)")] | group_by(.) | map("\(.[0])×\(length)") | join(", ")' "$ROOT/data/.page.json" 2>/dev/null || echo '?')"
    exit 1
  fi
else
  while [ "$waited" -lt "$WAIT_MAX" ]; do
    END=$(date +%s)      # 必须每轮重算：审计是延迟落库的，冻结的 END 会把后到的事件挡在窗口外
    TOKEN=""
    while :; do
      if [ -n "$TOKEN" ]; then
        tccli cloudaudit LookUpEvents --StartTime "$START" --EndTime "$END" \
          --MaxResults 50 --NextToken "$TOKEN" --region "$REGION" $AUDIT_ARGS \
          > "$ROOT/data/.page.json" 2>/tmp/lab.err || { note_page_err; break; }
      else
        tccli cloudaudit LookUpEvents --StartTime "$START" --EndTime "$END" \
          --MaxResults 50 --region "$REGION" $AUDIT_ARGS \
          > "$ROOT/data/.page.json" 2>/tmp/lab.err || { note_page_err; break; }
      fi
      if [ "$DEBUG_MAP" = "1" ] && [ ! -s "$AUDIT" ]; then
        printf '  [debug] 原始首条：%s\n' "$(jq -c '.Events[0] | {EventName, EventSource, Resources, ErrorCode, EventTime}' "$ROOT/data/.page.json" 2>/dev/null | cut -c1-300)"
      fi
      jq -c --arg user "$USER_FILTER" --argjson since "$SINCE" "$JQ_MAP" "$ROOT/data/.page.json" >> "$AUDIT" 2>/dev/null || true
      TOKEN=$(jq -r '.NextToken // empty' "$ROOT/data/.page.json" 2>/dev/null || true)
      [ -z "$TOKEN" ] && break
    done
    if grep -q '"cos"' "$AUDIT" 2>/dev/null; then
      ok "已捕获 cos 事件，共 $(wc -l < "$AUDIT" | tr -d ' ') 条"
      break
    fi
    printf '  … 还没有 cos 事件，等 60 秒（已等 %s 秒）\n' "$waited"
    sleep "$POLL_INT"; waited=$((waited+POLL_INT))
  done
  if [ "$waited" -ge "$WAIT_MAX" ]; then
    bad "等满了还没抓到；审计通常 5-10 分钟，可加大 --wait 秒数重跑"
    if [ -s "$ROOT/data/.page.json" ]; then
      printf '  诊断：窗口 [%s, %s] 内原始事件 %s 条，身份分布 %s\n' \
        "$START" "$END" "$(jq '.Events | length' "$ROOT/data/.page.json" 2>/dev/null || echo '?')" \
        "$(jq -r '[.Events[]? | (.Username // "(空)")] | group_by(.) | map("\(.[0])×\(length)") | join(", ")' "$ROOT/data/.page.json" 2>/dev/null || echo '?')"
      printf '  诊断：若上面能看到 PutObject，说明被 --user %s 挡掉了，去掉 --user 重跑\n' "${USER_FILTER:-（未设置）}"
    fi
    printf '  诊断：不带任何过滤看一眼最近半小时：sh 05-automation/free_cos_lab.sh --probe\n'
  fi
fi

# 轮询会把同一段时间的事件反复拉回来，先去重再倒推，否则"次数"全是假的
if [ -s "$AUDIT" ]; then
  # 顺手丢掉「工具自己」的调用：审计查询和取身份不是业务动作，倒推进策略里就是自证循环
  jq -s 'unique_by([.eventName,.eventTime,.resourceId])
         | map(select((.eventSource + ":" + .eventName) as $a
                      | ["cloudaudit:LookUpEvents", "sts:GetCallerIdentity"] | index($a) | not))
         | .[]' -c "$AUDIT" > "$AUDIT.dedup" \
    && mv "$AUDIT.dedup" "$AUDIT"
  ok "去重后 ${USER_FILTER:-全部身份} 共 $(wc -l < "$AUDIT" | tr -d ' ') 条"
  if ! grep -q '"eventName":"PutObject"' "$AUDIT" 2>/dev/null; then
    printf '  ⚠ 有 cos 事件，但没有一条 PutObject。两种可能，别急着下结论：\n'
    printf '    1) 上传根本没成功（看第 2 段是不是真的落盘了）；\n'
    printf '    2) 对象级操作不在默认事件历史里，需要在跟踪集里开「数据事件」并指定桶。\n'
    printf '    先排 1 再谈 2 —— 上传失败时"审计里没有 PutObject"什么都证明不了。\n'
  fi
  UNK=$(jq -r 'select(.eventSource=="unknown") | .eventName' "$AUDIT" 2>/dev/null | sort -u | tr '\n' ' ')
  [ -n "$UNK" ] && printf '  ⚠ 这些事件认不出服务名（事件里的 EventSource 是空的）：%s\n    加 --debug-map 重跑，把 [debug] 那行贴出来即可定位\n' "$UNK"
fi

say "5/6 倒推 + 门禁"
if [ ! -s "$AUDIT" ]; then
  bad "没有抓到任何事件，跳过倒推（先确认云审计里能看到刚才那次 PutObject）"
  exit 0
fi
python3 "$ROOT/05-automation/derive_policy.py" "$AUDIT" -o "$ROOT/data/derived-real.json"
if python3 "$ROOT/05-automation/lint_cam.py" "$ROOT/data/derived-real.json" >/dev/null 2>&1; then
  ok "反推策略零 critical，可进灰度"
else
  bad "反推结果仍被门禁拦住，看上面的 critical 行"
fi

say "6/6 费用自查（账单延迟 4 小时，别在这个页面下结论）"
cat <<EOF
  控制台：费用中心 → 账单详情 → 筛选 "对象存储 COS"
  预期：本次实验金额 < 0.01 元，通常被新用户免费额度完全覆盖。
  真正会咬人的不是这里，是忘了删的桶 / 忘了停的按量实例。
EOF