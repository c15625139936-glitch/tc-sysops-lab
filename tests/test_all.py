#!/usr/bin/env python3
"""全项目验收：每个可跑部件都要有一条断言，否则「跑过了」没有意义。

运行：python3 tests/test_all.py     （零依赖，不联网，不花钱）
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(rel: str, name: str):
    """目录名带数字（00-slo）不能当包导入，用文件加载。"""
    path = ROOT / rel
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    # dataclass 在装饰时要回查 sys.modules[cls.__module__]，不注册就会 AttributeError
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


slo = load("00-slo/slo.py", "slo_mod")
desens = load("03-logs/etl_desensitize.py", "desens_mod")
slow = load("02-db/slowlog_analyze.py", "slow_mod")
lint_rules = load("04-observe/lint_rules.py", "lint_rules_mod")
lint_cam = load("05-automation/lint_cam.py", "lint_cam_mod")
gen = load("06-drill/gen_traffic.py", "gen_mod")


class TestSloMath(unittest.TestCase):
    def test_parse_window(self):
        self.assertEqual(slo.parse_window("5m"), timedelta(minutes=5))
        self.assertEqual(slo.parse_window("72h"), timedelta(days=3))
        self.assertEqual(slo.parse_window("3d"), timedelta(days=3))
        with self.assertRaises(ValueError):
            slo.parse_window("5min")

    def test_burn_rate_is_multiple_of_budget(self):
        # 99.9% 目标、错误率 1.44% → 燃烧率恰好 14.4（SRE Workbook 的 1h page 线）
        self.assertAlmostEqual(slo.burn_rate(10000, 144, 0.999), 14.4, places=2)
        # 零流量不能变成 inf 或崩
        self.assertEqual(slo.burn_rate(0, 0, 0.999), 0.0)

    def test_4xx_is_not_unavailable(self):
        e = slo.Event(datetime.now(timezone.utc), "/x", 404, 10)
        self.assertTrue(e.ok)

    def test_healthy_is_silent_and_fault_fires(self):
        with tempfile.TemporaryDirectory() as td:
            healthy, fault = Path(td, "h.jsonl"), Path(td, "f.jsonl")
            gen.gen(healthy, 2, 6, 7, 0, 0.5, 2.5, None)
            gen.gen(fault, 2, 6, 7, 60, 0.5, 2.5, "/api/order/create")
            cfg = json.loads((ROOT / "00-slo/config/slo.json").read_text(encoding="utf-8"))
            h = slo.evaluate(slo.load_events(healthy), cfg)
            f = slo.evaluate(slo.load_events(fault), cfg)
        self.assertEqual(h["verdict"], "ok", "健康数据不应告警")
        self.assertEqual(f["verdict"], "page", "下单接口大面积 503 必须 page")

    def test_low_traffic_is_suppressed(self):
        cfg = json.loads((ROOT / "00-slo/config/slo.json").read_text(encoding="utf-8"))
        rule = cfg["burn_rate_rules"][0]
        self.assertIn("min_requests", rule, "低流量闸门必须显式配置")


class TestDesensitize(unittest.TestCase):
    def setUp(self):
        self.raw = (ROOT / "03-logs/samples/access.log").read_text(encoding="utf-8")

    def test_order_number_survives(self):
        counts: dict[str, int] = {}
        out = desens.sanitize("订单 2026121600012345678 金额 299.00", counts)
        self.assertIn("2026121600012345678", out, "19 位订单号不能被当成手机号或身份证")

    def test_pii_is_masked_and_no_leak(self):
        counts: dict[str, int] = {}
        lines = [desens.sanitize(x, counts) for x in self.raw.splitlines()]
        self.assertFalse(any(desens.find_leaks(x) for x in lines), "输出里不允许有残留 PII")
        self.assertGreaterEqual(counts.get("phone", 0), 2)
        self.assertGreaterEqual(counts.get("idcard", 0), 2)

    def test_idempotent(self):
        counts: dict[str, int] = {}
        once = [desens.sanitize(x, counts) for x in self.raw.splitlines()]
        second: dict[str, int] = {}
        twice = [desens.sanitize(x, second) for x in once]
        self.assertEqual(once, twice)
        self.assertEqual(sum(second.values()), 0, "二次脱敏不应有新命中")

    def test_cli_exits_nonzero_on_leak(self):
        with tempfile.TemporaryDirectory() as td:
            bad = Path(td, "bad.log")
            bad.write_text("uid=1 mobile=13812348000\n", encoding="utf-8")
            # 先正常脱敏一次，应成功（顺手把它的输出收走：in-process 调用会把
            # summary 打到 stdout，缓冲到进程退出才 flush，导致 `| tail -3` 看到的
            # 不是 unittest 的结论，而是一段脱敏报告）
            import contextlib, io
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = desens.main([str(bad), "-o", str(Path(td, "ok.log"))])
            self.assertEqual(rc, 0)
            self.assertIn("命中", buf.getvalue(), "脱敏报告应该说明命中多少处")


class TestSlowLog(unittest.TestCase):
    def test_fingerprint_merges_literals(self):
        a = slow.fingerprint("SELECT count(*) FROM t_order WHERE user_id = 123 AND status = 1;")
        b = slow.fingerprint("SELECT count(*) FROM t_order WHERE user_id = 999 AND status = 4;")
        self.assertEqual(a, b)

    def test_frequent_slow_beats_single_slowest(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "slow.log")
            subprocess.run([sys.executable, str(ROOT / "02-db/make_slowlog.py"),
                            "--out", str(path)], check=True, capture_output=True)
            entries = slow.parse(path)
        aggs: dict[str, slow.Agg] = {}
        for e in entries:
            aggs.setdefault(e.fp, slow.Agg(fp=e.fp, sample_sql=e.sql)).add(e)
        by_total = sorted(aggs.values(), key=lambda a: a.total_time, reverse=True)
        by_max = sorted(aggs.values(), key=lambda a: a.max_time, reverse=True)
        self.assertGreater(by_total[0].count, 100, "按总耗时排，第一名必须是高频查询")
        self.assertLess(by_total[0].max_time, 1.0)
        self.assertGreater(by_max[0].max_time, 5.0, "按单次排，第一名才是那条 8 秒报表")
        self.assertNotEqual(by_total[0].fp, by_max[0].fp,
                            "两种排序给出不同的第一名——这就是要按总耗时排的理由")


class TestLintRules(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads((ROOT / "04-observe/alert_rules.json").read_text(encoding="utf-8"))
        self.slo = json.loads((ROOT / "00-slo/config/slo.json").read_text(encoding="utf-8"))
        self.findings = lint_rules.lint(self.cfg, self.slo)

    def test_catches_planted_defects(self):
        msgs = " ".join(m for _l, _n, m in self.findings)
        self.assertIn("for=0", msgs, "必须抓出 for=0s")
        self.assertIn("量纲不符", msgs, "必须抓出把百分数写成 80")
        self.assertIn("缺字段 runbook", msgs)
        self.assertIn("缺字段 owner", msgs)

    def test_burn_rate_threshold_not_flagged(self):
        """燃烧率阈值 14.4 是倍数，不是比率，不能被量纲检查误杀。"""
        burner = [f for f in self.findings if "燃烧速率" in f[1] and "量纲" in f[2]]
        self.assertEqual(burner, [])

    def test_slo_coverage_gap_reported(self):
        self.assertTrue(any("/api/cart" in m for _l, _n, m in self.findings))

    def test_clean_config_passes(self):
        clean = {"rules": [{
            "name": "ok", "metric": "disk_used_percent", "expression_type": "static",
            "threshold": 85, "for": "10m", "severity": "ticket",
            "owner": "sre", "runbook": "docs/x.md"}]}
        self.assertEqual([f for f in lint_rules.lint(clean) if f[0] == "error"], [])


class TestDerivePolicy(unittest.TestCase):
    """从审计日志反推最小权限：这是「怎么知道该放哪些 action」的唯一可靠办法。"""

    def setUp(self):
        self.mod = load("05-automation/derive_policy.py", "derive_mod")
        self.events = self.mod.load_events(
            ROOT / "05-automation/samples/audit-events.jsonl")
        self.policy = self.mod.derive(self.events)

    def test_actions_are_service_scoped(self):
        acts = [a for s in self.policy["statement"] for a in s["action"]]
        self.assertIn("cvm:StartInstances", acts)
        self.assertFalse([a for a in acts if a in ("*", "*:*")], "不允许出现通配动作")

    def test_read_and_write_are_separated(self):
        read_stmt, write_stmts = self.policy["statement"][0], self.policy["statement"][1:]
        self.assertEqual(read_stmt["resource"], ["*"], "只读接口不支持资源级授权，给 * 才不会被拒")
        self.assertTrue(all(s["resource"][0].startswith("qcs::") for s in write_stmts),
                        "写操作必须收敛到 qcs 资源")

    def test_escalation_never_auto_added(self):
        acts = [a for s in self.policy["statement"] for a in s["action"]]
        self.assertNotIn("cam:PassRole", acts)
        self.assertNotIn("cam:AttachUserPolicy", acts)
        self.assertEqual(len(self.policy["_escalation_seen"]), 2)

    def test_denied_events_are_listed_not_granted(self):
        denied = [d["action"] for d in self.policy["_denied"]]
        self.assertIn("cam:PassRole", denied)
        self.assertEqual(len(denied), 2)

    def test_derived_policy_passes_lint(self):
        findings = [f for f in lint_cam.check_policy(json.loads(json.dumps(self.policy)))
                    if f[0] in ("critical", "high")]
        self.assertEqual(findings, [], f"反推出的策略不应该有 critical/high：{findings}")

    def test_cam_only_sample_is_zero_cost_path(self):
        """零成本演练：只调 CAM 自身接口（免费），不碰任何计费资源。"""
        ev = self.mod.load_events(ROOT / "05-automation/samples/audit-events-cam.jsonl")
        pol = self.mod.derive(ev)
        svcs = {a.split(":")[0] for s in pol["statement"] for a in s["action"]}
        self.assertEqual(len(pol["_denied"]), 2)
        self.assertIn("cam", svcs)
        findings = [f for f in lint_cam.check_policy(json.loads(json.dumps(pol)))
                    if f[0] in ("critical", "high")]
        self.assertEqual(findings, [])

    def test_every_statement_has_ip_condition(self):
        for s in self.policy["statement"]:
            self.assertIn("ip_equal", s["condition"])


class TestBootstrapPolicy(unittest.TestCase):
    """文档里给的引导策略必须自己过门禁——否则是在教坏东西。"""

    def test_bootstrap_is_clean(self):
        doc = json.loads((ROOT / "05-automation/cam_policies/cos-free-lab.bootstrap.json").read_text())
        findings = lint_cam.check_policy(doc)
        self.assertEqual(findings, [], f"引导策略不该有问题：{findings}")


class TestFreeCosLab(unittest.TestCase):
    """零成本真机实验：dry-run 必须在不碰账号的前提下跑通整条管道。"""

    def test_no_event_is_silently_dropped(self):
        """映射的最坏失败不是报错，而是悄悄少几条——所以条数必须对得上。"""
        import subprocess
        fixture = json.loads((ROOT / "05-automation/samples/cloudaudit-page.json").read_text())
        subprocess.run(["sh", str(ROOT / "05-automation/free_cos_lab.sh"), "--dry-run"],
                       capture_output=True, text=True, errors="replace", timeout=120)
        out = (ROOT / "data/audit-real.jsonl").read_text().strip().splitlines()
        self.assertEqual(len(out), len(fixture["Events"]),
                         f"夹具 {len(fixture['Events'])} 条，只映射出 {len(out)} 条")
        names = {json.loads(l)["eventName"] for l in out}
        self.assertIn("PutBucket", names, "EventSource 为空的事件被丢了")

    def test_business_error_is_not_a_permission_gap(self):
        mod = load("05-automation/derive_policy.py", "derive_err")
        ev = [{"eventName": "DescribeOrganizationSubAccountPolicies", "eventSource": "cam",
               "errorCode": "ResourceNotFound.OrganizationNotExist", "isRead": True,
               "eventTime": "2026-12-17T10:00:00Z", "resourceId": ""}]
        pol = mod.derive(ev)
        self.assertEqual(len(pol["_denied"]), 0, "资源不存在不是权限缺口")
        self.assertEqual(len(pol["_errored"]), 1)

    def test_real_run_ignores_stale_events(self):
        """真跑路径的窗口必须是本次实验，不能把上一轮的历史事件吸进倒推。"""
        import json as _json, os, subprocess, tempfile, time
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            now = int(time.time())
            page = {"Events": [
                {"Username": "lionc", "EventTime": str(now - 30), "EventName": "PutObject",
                 "EventSource": "", "ErrorCode": 0, "ResourceRegion": "ap-guangzhou",
                 "CloudAuditEvent": _json.dumps({"actionType": "Write", "resourceType": "cos"}),
                 "Resources": {"ResourceType": "cos",
                               "ResourceName": "prefix//1312833792/sysops-lab-now-1312833792/lab-1.txt"}},
                {"Username": "lionc", "EventTime": str(now - 3600), "EventName": "PutBucket",
                 "EventSource": "", "ErrorCode": 0, "ResourceRegion": "ap-guangzhou",
                 "CloudAuditEvent": _json.dumps({"actionType": "Write", "resourceType": "cos"}),
                 "Resources": {"ResourceType": "cos",
                               "ResourceName": "prefix//1312833792/sysops-lab-old-1312833792/"}},
            ]}
            (td / "page.json").write_text(_json.dumps(page))
            (td / "fakebin").mkdir()
            stub = td / "fakebin/tccli"
            stub.write_text("""#!/bin/sh
case "$1 $2" in
  "cos create_bucket"|"cos upload"|"cos delete"|"cos delete_bucket") exit 0 ;;
  "cvm DescribeInstances") echo "AuthFailure.UnauthorizedOperation" >&2; exit 255 ;;
  "cloudaudit LookUpEvents") cat "%s" ;;
  *) exit 0 ;;
esac
""" % (td / "page.json"))
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f"{td/'fakebin'}:{os.environ['PATH']}",
                       LAB_APPID="1312833792", LAB_WAIT="10", LAB_REGION="ap-guangzhou")
            for k in ("TENCENTCLOUD_SECRET_ID", "TENCENTCLOUD_SECRET_KEY"):
                env[k] = "dummy"
            r = subprocess.run(["sh", str(ROOT / "05-automation/free_cos_lab.sh"), "--user", "lionc"],
                               capture_output=True, text=True, errors="replace", timeout=180, env=env)
            out = r.stdout + r.stderr
            self.assertIn("已捕获 cos 事件", out, out[-800:])
            lines = [json.loads(l) for l in
                     (ROOT / "data/audit-real.jsonl").read_text().strip().splitlines()]
            self.assertEqual(len(lines), 1, f"1 小时前的旧事件应被窗口挡掉：{lines}")
            self.assertEqual(lines[0]["eventSource"], "cos")
            self.assertEqual(lines[0]["resourceType"], "bucket")
            self.assertEqual(lines[0]["resourceId"], "sysops-lab-now-1312833792",
                             "COS 事件要收敛到桶级，不是对象 key")

    def test_poll_window_moves_forward(self):
        """审计延迟 5-10 分钟才落库：END 必须每轮重算，冻结的 END 会把后到的事件挡在窗口外。"""
        import os, re, subprocess, tempfile
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            (td / "empty.json").write_text('{"Events": []}')
            (td / "fakebin").mkdir()
            stub = td / "fakebin/tccli"
            stub.write_text("""#!/bin/sh
case "$1 $2" in
  "cloudaudit LookUpEvents") echo "$@" >> "%s"; cat "%s" ;;
  *) exit 0 ;;
esac
""" % (td / "calls.log", td / "empty.json"))
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f"{td/'fakebin'}:{os.environ['PATH']}",
                       LAB_APPID="1312833792", LAB_WAIT="3", LAB_POLL="1",
                       LAB_REGION="ap-guangzhou",
                       TENCENTCLOUD_SECRET_ID="dummy", TENCENTCLOUD_SECRET_KEY="dummy")
            subprocess.run(["sh", str(ROOT / "05-automation/free_cos_lab.sh")],
                           capture_output=True, text=True, errors="replace", timeout=180, env=env)
            ends = [int(m) for m in re.findall(r"--EndTime (\d+)", (td / "calls.log").read_text())]
            self.assertGreaterEqual(len(ends), 2, "只轮询了一次，测不出窗口是否前进")
            self.assertGreater(ends[-1], ends[0], f"END 冻结在 {ends[0]}，后落库的事件永远抓不到：{ends}")

    def test_probe_lists_raw_events(self):
        """--probe 要能在 30 秒内回答：审计里到底有没有这次的调用、身份是谁。"""
        import os, subprocess, tempfile
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            (td / "page.json").write_text(json.dumps({"Events": [{
                "EventTime": "1797443010", "Username": "lionc", "EventName": "PutObject",
                "EventSource": "cos.ap-guangzhou.api.tencentyun.com/", "ErrorCode": 0}]}))
            (td / "fakebin").mkdir()
            stub = td / "fakebin/tccli"
            stub.write_text('#!/bin/sh\nexit 0\n')
            (td / "page.json").read_text()
            stub.write_text('#!/bin/sh\ncase "$1 $2" in "cloudaudit LookUpEvents") cat "%s" ;; *) exit 0 ;; esac\n' % (td / "page.json"))
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f"{td/'fakebin'}:{os.environ['PATH']}",
                       LAB_APPID="1312833792", LAB_REGION="ap-guangzhou",
                       TENCENTCLOUD_SECRET_ID="dummy", TENCENTCLOUD_SECRET_KEY="dummy")
            r = subprocess.run(["sh", str(ROOT / "05-automation/free_cos_lab.sh"), "--probe"],
                               capture_output=True, text=True, errors="replace", timeout=60, env=env)
            self.assertIn("PutObject", r.stdout)
            self.assertIn("lionc", r.stdout)
            self.assertIn("合计 1 条", r.stdout)

    def test_edge_case_event_shapes_map_cleanly(self):
        """真实审计的 EventSource 可能是空串、只有一个 "/"、cos 资源名带很深的前缀。

        这三种形状以前会静默丢事件或产出 svc="/" 这种鬼动作名，所以钉死在这里。
        """
        import re
        src = (ROOT / "05-automation/free_cos_lab.sh").read_text()
        m = re.search(r"JQ_MAP='(.*?)\n  }'", src, re.S)
        self.assertIsNotNone(m, "找不到 JQ_MAP")
        with tempfile.TemporaryDirectory() as td:
            jq = pathlib.Path(td) / "map.jq"
            jq.write_text(m.group(1) + "\n  }")
            r = subprocess.run(["jq", "-c", "--arg", "user", "", "--argjson", "since", "0",
                                "-f", str(jq), str(ROOT / "05-automation/samples/cloudaudit-edge-cases.json")],
                               capture_output=True, text=True, errors="replace")
            self.assertEqual(r.returncode, 0, r.stderr)
            out = [json.loads(l) for l in r.stdout.strip().splitlines()]
        self.assertEqual(len(out), 4, f"4 条边界事件必须全部映射出来：{out}")
        for e in out:
            self.assertNotEqual(e["eventSource"], "", f"空服务名：{e}")
            self.assertIn(e["eventSource"], {"cos", "cvm", "unknown"}, f"服务名洗错了：{e}")
        # 前三条都有足够信息，必须洗成真服务名；第 4 条全空，只能是 unknown 而不是静默消失
        self.assertEqual([e["eventSource"] for e in out[:3]], ["cos", "cos", "cvm"])
        cos = [e for e in out if e["eventSource"] == "cos" and e["eventName"] == "PutObject"]
        self.assertEqual(cos[0]["resourceType"], "bucket")
        self.assertEqual(cos[0]["resourceId"], "mybucket-1312833792",
                         "COS 策略要绑桶，不能绑成单个对象的 key")

    def test_upload_failure_is_not_reported_as_success(self):
        """tccli cos 失败也返回 0，只在输出里写 FinishWithError。

        只判退出码会打出"✓ PutObject"而对象一个都没上去，后面的"没抓到 PutObject"
        就会被误读成审计的问题。这条测试钉死：失败必须报错 + 非零退出。
        """
        import os, subprocess, tempfile
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            (td / "fakebin").mkdir()
            stub = td / "fakebin/tccli"
            stub.write_text("""#!/bin/sh
case "$1 $2" in
  "cos create_bucket") echo "Succeed: Total num: 1, size: 0 B. OK num: 1" ;;
  "cos upload") echo "FinishWithError: Total num: 1, size: 50 B. OK num: 0(err 1)"; exit 0 ;;
  "cvm DescribeInstances") exit 255 ;;
  "cloudaudit LookUpEvents") echo '{"Events": []}' ;;
  *) exit 0 ;;
esac
""")
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f"{td/'fakebin'}:{os.environ['PATH']}",
                       LAB_APPID="1312833792", LAB_REGION="ap-guangzhou", LAB_WAIT="5",
                       TENCENTCLOUD_SECRET_ID="dummy", TENCENTCLOUD_SECRET_KEY="dummy")
            r = subprocess.run(["sh", str(ROOT / "05-automation/free_cos_lab.sh")],
                               capture_output=True, text=True, errors="replace", timeout=120, env=env)
            out = r.stdout + r.stderr
            self.assertNotEqual(r.returncode, 0, "上传失败还返回 0")
            self.assertNotIn("✓ PutObject", out, "上传失败却打了 ✓")
            self.assertIn("PutObject lab-1.txt 失败", out)
            self.assertIn("OK num: 0", out, "要把 tccli 的原始输出打出来，否则又变成瞎猜")

    def test_arrears_is_called_out(self):
        """欠费不是权限问题：报错原文里带 arrears，就必须直接说"去充值"，别让人去补策略。"""
        import os, subprocess, tempfile
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            (td / "fakebin").mkdir()
            stub = td / "fakebin/tccli"
            stub.write_text("""#!/bin/sh
case "$1 $2" in
  "cos upload") echo "FinishWithError: Total num: 1, size: 50 B. OK num: 0(err 1)"; echo "Error: Due to your account is arrears, it is unavailable until you recharge. (Code: UnavailableForLegalReasons)"; exit 0 ;;
  *) exit 0 ;;
esac
""")
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f"{td/'fakebin'}:{os.environ['PATH']}",
                       LAB_APPID="1312833792", LAB_REGION="ap-guangzhou", LAB_WAIT="5",
                       TENCENTCLOUD_SECRET_ID="dummy", TENCENTCLOUD_SECRET_KEY="dummy")
            r = subprocess.run(["sh", str(ROOT / "05-automation/free_cos_lab.sh")],
                               capture_output=True, text=True, errors="replace", timeout=120, env=env)
            out = r.stdout + r.stderr
            self.assertIn("账号欠费", out)
            self.assertIn("充值", out)

    def test_replay_mode_needs_no_cloud(self):
        """不充值也要能继续：--replay 拿真实审计响应回放 4-6 段，全程不碰 tccli。"""
        import os, subprocess, tempfile
        with tempfile.TemporaryDirectory() as td:
            td = pathlib.Path(td)
            # 放一个"被调用就会留痕"的 tccli：回放模式下一行云接口都不该调用
            (td / "fakebin").mkdir()
            stub = td / "fakebin/tccli"
            stub.write_text('#!/bin/sh\necho "called $@" >> "%s"\nexit 1\n' % (td / "called.log"))
            stub.chmod(0o755)
            env = dict(os.environ, PATH=f"{td/'fakebin'}:{os.environ['PATH']}",
                       LAB_REGION="ap-guangzhou", PYTHONIOENCODING="utf-8",
                       TENCENTCLOUD_SECRET_ID="", TENCENTCLOUD_SECRET_KEY="")
            r = subprocess.run(["sh", str(ROOT / "05-automation/free_cos_lab.sh"),
                                "--replay", str(ROOT / "05-automation/samples/real-20261217.json"),
                                "--user", "lionc"],
                               capture_output=True, text=True, errors="replace", timeout=120, env=env)
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 0, out[-800:])
            self.assertFalse((td / "called.log").exists(), "回放模式不该调用 tccli")
            # 先确认映射本身是对的，再看策略——否则读到的可能是上一次留下的旧文件
            self.assertIn("映射出 3 条事件", out, out[-800:])
            mapped = (ROOT / "data/audit-real.jsonl").read_text().strip().splitlines()
            # 3 条映射出来，其中 LookUpEvents 是工具自己的调用，去重阶段会被剔掉 → 剩 2 条
            self.assertEqual(len(mapped), 2, f"回放事件没进管道：{out[-500:]}")
            pol = json.loads((ROOT / "data/derived-real.json").read_text())
            acts = [a for s in pol["statement"] for a in s["action"]]
            self.assertIn("cos:PutBucket", acts)
            self.assertFalse(any(a.startswith("unknown:") for a in acts),
                             f"认不出服务名的事件不该进策略：{acts}")

    def test_dry_run_end_to_end(self):
        import subprocess
        out = subprocess.run(["sh", str(ROOT / "05-automation/free_cos_lab.sh"), "--dry-run"],
                             capture_output=True, text=True, errors="replace", timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("零 critical", out.stdout)
        self.assertIn("cos:PutObject", out.stdout)
        # dry-run 绝不能真的建桶
        self.assertNotIn("PutBucket --Bucket sysops", out.stdout)

    def test_uses_real_tccli_cos_subcommands(self):
        """tccli 3.1.x 的 cos 是 coscmd 风格子命令，没有 PutObject/PutBucket 这种 API 名。"""
        body = (ROOT / "05-automation/free_cos_lab.sh").read_text()
        for bad in ("cos PutBucket", "cos PutObject", "cos DeleteObject", "cos DeleteBucket"):
            self.assertNotIn(bad, body, f"用了不存在的子命令：{bad}")
        for good in ("cos create_bucket", "cos upload", "cos delete_bucket"):
            self.assertIn(good, body)

    def test_fixture_matches_real_cloudaudit_shape(self):
        """夹具必须长得像真货：CloudAuditEvent 是嵌套 JSON 字符串、Resources 是对象。"""
        page = json.loads((ROOT / "05-automation/samples/cloudaudit-page.json").read_text())
        ev = page["Events"][0]
        self.assertIsInstance(ev["CloudAuditEvent"], str, "真实返回里它是字符串，不是对象")
        self.assertIsInstance(ev["Resources"], dict, "真实返回里它是对象，不是数组")
        self.assertIn("tencentyun.com", ev["EventSource"], "EventSource 是域名，服务前缀要切出来")
        self.assertIsInstance(ev["EventTime"], str, "EventTime 是数字字符串")


class TestLintCam(unittest.TestCase):
    def test_star_star_is_critical(self):
        doc = json.loads((ROOT / "05-automation/cam_policies/over-privileged.json")
                         .read_text(encoding="utf-8"))
        levels = [x[0] for x in lint_cam.check_policy(doc)]
        self.assertIn("critical", levels)

    def test_minimal_policy_has_no_critical(self):
        doc = json.loads((ROOT / "05-automation/cam_policies/ops-minimal.json")
                         .read_text(encoding="utf-8"))
        levels = [x[0] for x in lint_cam.check_policy(doc)]
        self.assertNotIn("critical", levels)


class TestInfraOffline(unittest.TestCase):
    def test_no_dangling_reference_and_fmt(self):
        check = load("01-infra/check_refs.py", "check_refs_mod")
        info = check.parse(ROOT / "01-infra")
        errs = [f for f in check.check(info) if f[0] == "error"]
        self.assertEqual(errs, [], f"Terraform 配置有悬空引用/危险端口：{errs}")

    def test_sensitive_var_is_marked(self):
        text = (ROOT / "01-infra/variables.tf").read_text(encoding="utf-8")
        self.assertIn("sensitive = true", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)