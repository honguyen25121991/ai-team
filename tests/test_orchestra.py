#!/usr/bin/env python3
"""Test tự động cho orchestra.py (chỉ dùng stdlib unittest, chạy không cần mạng/CLI AI).

  python3 -m unittest discover -s ai-team/tests -v
"""
import copy, json, os, shutil, subprocess, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import orchestra as O  # noqa: E402

ORCH = [sys.executable, str(ROOT / "orchestra.py")]


def git(cwd, *args, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"git {' '.join(args)} lỗi: {r.stdout}{r.stderr}")
    return r


def make_repo():
    d = Path(tempfile.mkdtemp(prefix="orch-test-"))
    git(d, "init", "-q", "-b", "main")
    git(d, "config", "user.email", "test@example.com")
    git(d, "config", "user.name", "Test")
    (d / ".git" / "info" / "exclude").write_text(".orchestra\n", encoding="utf-8")
    (d / "README.md").write_text("hello\n", encoding="utf-8")
    git(d, "add", "-A")
    git(d, "commit", "-qm", "init")
    return d


def default_rules(**over):
    rules = copy.deepcopy(O.DEFAULT_RULES)
    for k, v in over.items(): rules[k] = v
    return rules


class TempRepoCase(unittest.TestCase):
    def setUp(self):
        self.repo = make_repo()

    def tearDown(self):
        shutil.rmtree(self.repo, ignore_errors=True)

    def write_plan(self, tasks, **extra):
        for t in tasks: t.setdefault("agent", "mock")   # test không bao giờ gọi CLI thật
        plan = {"goal": "test goal", "max_retries": 0, "tasks": tasks, **extra}
        p = self.repo / "plan.json"
        p.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        git(self.repo, "add", "plan.json"); git(self.repo, "commit", "-qm", "plan")
        return p

    def run_cli(self, *args, env=None, timeout=120):
        e = {**os.environ, **(env or {})}
        return subprocess.run(ORCH + list(args) + ["--repo", str(self.repo)], capture_output=True, text=True, env=e, timeout=timeout)


# ---------- Rule / glob ----------
class TestRules(unittest.TestCase):
    def test_glob_and_gmatch(self):
        self.assertTrue(O.gmatch("src/a.ts", ["src/**"]))
        self.assertTrue(O.gmatch("a/b/c.ts", ["**/*.ts"]))
        self.assertFalse(O.gmatch("src/a.js", ["src/**/*.ts"]))
        self.assertTrue(O.gmatch("deep/x/.env", [".env"]))      # không có '/' → khớp tên file
        self.assertTrue(O.gmatch(".env.local", [".env.*"]))
        self.assertTrue(O.gmatch("android/app/build.gradle", ["android/**"]))

    def test_scope_overlap(self):
        self.assertTrue(O.scopes_overlap(["src/a/**"], ["src/a/b.ts"]))
        self.assertTrue(O.scopes_overlap(["src/**"], ["src/x/**"]))
        self.assertFalse(O.scopes_overlap(["src/a/**"], ["src/b/**"]))
        self.assertTrue(O.scopes_overlap(["**/*.ts"], ["src/x.ts"]))

    def test_deep_merge(self):
        base = O.DEFAULT_RULES
        merged = O.deep_merge(base, {"enforce": {"max_files_changed": 3}, "budget": {"max_tokens": 5}})
        self.assertEqual(merged["enforce"]["max_files_changed"], 3)
        self.assertTrue(merged["enforce"]["require_scope"])           # giữ field khác
        self.assertEqual(merged["budget"]["max_tokens"], 5)
        self.assertEqual(base["enforce"]["max_files_changed"], 15)    # không sửa bản gốc
        self.assertEqual(O.deep_merge(base, {}), base)

    def test_rules_text_mentions_scope_and_cap(self):
        rules = default_rules()
        t = {"id": "t1", "role": "dev", "deps": [], "desc": "x", "scope": ["src/**"], "done_when": ""}
        txt = O.rules_text(rules, t)
        self.assertIn("src/**", txt)
        self.assertIn("Ngân sách token", txt)
        self.assertIn("Tuyệt đối không", txt)


class TestPlanValidation(unittest.TestCase):
    def test_validate_ok_and_warnings(self):
        tasks = {"t1": {"id": "t1", "role": "dev", "deps": [], "desc": "làm việc gì đó đủ dài để không bị cảnh báo ngắn", "scope": ["src/**"], "done_when": "true"},
                 "t2": {"id": "t2", "role": "tester", "deps": ["t1"], "desc": "viết test cho phần việc vừa làm xong", "scope": ["tests/**"], "done_when": "true"}}
        err, warn = O.validate_plan({"goal": "g", "tasks": list(tasks.values())}, tasks, default_rules(), "mock", ROOT)
        self.assertEqual(err, [])
        self.assertEqual(warn, [])

    def test_validate_errors(self):
        rules = default_rules()
        tasks = {"t1": {"id": "t1", "role": "dev", "deps": ["t2"], "desc": "abc", "scope": ["src/**"], "done_when": ""},
                 "t2": {"id": "t2", "role": "dev", "deps": ["t1"], "desc": "abc", "scope": ["src/**"], "done_when": ""}}
        err, _ = O.validate_plan({"goal": "g", "tasks": list(tasks.values())}, tasks, rules, "mock", ROOT)
        self.assertTrue(any("chu trình" in e for e in err))

        bad = {"t1": {"id": "t1", "role": "khongco", "deps": ["missing"], "desc": "", "scope": None, "done_when": ""}}
        err, _ = O.validate_plan({"goal": "g", "tasks": list(bad.values())}, bad, rules, "mock", ROOT)
        joined = "\n".join(err)
        self.assertIn("không tồn tại", joined)
        self.assertIn("thiếu desc", joined)
        self.assertIn("id không tồn tại", joined)
        self.assertIn("thiếu \"scope\"", joined)

    def test_validate_overlapping_parallel_scope_warns(self):
        rules = default_rules()
        tasks = {"a": {"id": "a", "role": "dev", "deps": [], "desc": "sửa một file trong src rất dài dòng", "scope": ["src/**"], "done_when": "true"},
                 "b": {"id": "b", "role": "dev", "deps": [], "desc": "sửa một file khác trong src rất dài", "scope": ["src/a.ts"], "done_when": "true"}}
        err, warn = O.validate_plan({"goal": "g", "tasks": list(tasks.values())}, tasks, rules, "mock", ROOT)
        self.assertEqual(err, [])
        self.assertTrue(any("chồng lấn" in w for w in warn), warn)

    def test_validate_fallback_and_sandbox(self):
        rules = default_rules(fallback={"enabled": True, "agents": ["khong_co"]})
        err, _ = O.validate_plan({"goal": "g", "tasks": []}, {}, rules, "mock", ROOT)
        self.assertTrue(any("fallback" in e for e in err))
        rules = default_rules()
        rules["enforce"]["sandbox"] = {"cmd": "echo 'unterminated"}
        err, _ = O.validate_plan({"goal": "g", "tasks": []}, {}, rules, "mock", ROOT)
        self.assertTrue(any("sandbox" in e for e in err))


# ---------- Rule enforcement trên diff ----------
class TestCheckRules(TempRepoCase):
    def _stage(self, files):
        for name, content in files.items():
            p = self.repo / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        git(self.repo, "add", "-A")

    def test_violations(self):
        rules = default_rules()
        task = {"id": "t1", "role": "dev", "scope": ["src/**"], "desc": "x", "deps": [], "done_when": ""}
        self._stage({"src/a.js": "ok\n", "other.txt": "ngoai scope\n", ".env": "SECRET=1\n"})
        viol, files = O.check_rules(rules, task, self.repo)
        joined = "\n".join(viol)
        self.assertIn(".env", joined)
        self.assertIn("ngoài scope", joined)
        self.assertIn("other.txt", files)

    def test_secret_content_detected(self):
        rules = default_rules()
        task = {"id": "t1", "role": "dev", "scope": ["src/**"], "desc": "x", "deps": [], "done_when": ""}
        self._stage({"src/a.js": 'const ' + 'api' + '_key = "' + 'abcdefghijklmnop123456' + '";\n'})
        viol, _ = O.check_rules(rules, task, self.repo)
        self.assertTrue(any("nội dung nhạy cảm" in v for v in viol), viol)

    def test_tester_role_scope_enforced(self):
        rules = default_rules()
        task = {"id": "t1", "role": "tester", "scope": ["**"], "desc": "x", "deps": [], "done_when": ""}
        self._stage({"src/prod.js": "khong duoc sua\n"})
        viol, _ = O.check_rules(rules, task, self.repo)
        self.assertTrue(any("phạm vi của vai trò tester" in v for v in viol), viol)

    def test_deleted_file_detected(self):
        rules = default_rules()
        git(self.repo, "rm", "-q", "README.md")
        task = {"id": "t1", "role": "dev", "scope": ["**"], "desc": "x", "deps": [], "done_when": ""}
        viol, _ = O.check_rules(rules, task, self.repo)
        self.assertTrue(any("xóa file" in v for v in viol), viol)


class TestScanSecrets(TempRepoCase):
    def test_scan_clean_and_hit(self):
        rules = default_rules()
        self.assertEqual(O.scan_secrets(self.repo, rules=rules), [])
        secret = "AKIA" + "ABCDEFGHIJKLMNOP"
        (self.repo / "conf.py").write_text(f'aws = "{secret}"\n', encoding="utf-8")
        git(self.repo, "add", "-A")
        hits = O.scan_secrets(self.repo, rules=rules)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["file"], "conf.py")
        self.assertIn("conf.py:1", O.format_scan_hits(hits))

    def test_scan_cli_exit_code(self):
        r = subprocess.run(ORCH + ["scan", "--repo", str(self.repo)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (self.repo / "tok.txt").write_text("ghp_" + "a" * 36 + "\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        r = subprocess.run(ORCH + ["scan", "--repo", str(self.repo)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("tok.txt:1", r.stdout)


# ---------- Adapter / token ----------
class TestTokenParsing(unittest.TestCase):
    def test_copilot_jsonl_text(self):
        out = ('{"type":"assistant.message","data":{"content":"XONG: đã sửa a.ts"}}\n'
               '{"type":"result","data":{}}\n')
        self.assertEqual(O.copilot_text(out), "XONG: đã sửa a.ts")

    def test_parse_result_tokens_and_claude_usage(self):
        out = "đã làm\n\ntokens used: 1,234\n"
        text, tok, exact = O.parse_result(out, "p")
        self.assertEqual(tok, 1234); self.assertTrue(exact); self.assertNotIn("tokens used", text)
        c = json.dumps({"result": "done", "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 999}})
        text, tok, exact = O.parse_result(c, "p", count_cache=False)
        self.assertEqual((text, tok, exact), ("done", 120, True))
        _, tok2, _ = O.parse_result(c, "p", count_cache=True)
        self.assertEqual(tok2, 1119)
        est, tok3, exact3 = O.parse_result("x" * 400, "y" * 400)
        self.assertFalse(exact3); self.assertEqual(tok3, 200)
        self.assertEqual(O.usage_split(c), (100, 20))
        self.assertEqual(O.usage_split("plain"), (None, None))

    def test_concise_and_final_line(self):
        self.assertEqual(O.concise("\x1b[31m[INFO] noise\x1b[0m\nhello\n"), "hello")
        self.assertEqual(O.final_line("làm gì đó\nXONG: sửa a.ts"), "XONG: sửa a.ts")
        self.assertEqual(O.final_line(""), "ok")

    def test_quota_detection(self):
        rx = O.compile_quota({})
        self.assertTrue(rx.search("ERROR: usage limit reached"))
        self.assertTrue(rx.search("HTTP 429 Too Many Requests"))
        self.assertIsNone(rx.search("all good"))
        line = O.quota_line(rx, "bắt đầu\nERROR: quota exceeded, try later\n")
        self.assertIn("quota exceeded", line)
        rules = {"quota_patterns": [r"het han"]}
        self.assertTrue(O.compile_quota(rules).search("cli bao het han"))


class TestBudget(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="orch-budget-"))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_thresholds_alerts_and_stop(self):
        cfg = {"max_tokens": 1000, "thresholds": [50, 90], "on_exceed": "stop", "max_tokens_per_task": 300}
        b = O.Budget(cfg, self.dir)
        self.assertFalse(b.over())
        b.add("t1", 400, True)
        self.assertEqual([a["threshold"] for a in b.alerts], [])
        b.add("t1", 200, True)   # 60% → mốc 50
        self.assertEqual([a["threshold"] for a in b.alerts], [50])
        self.assertTrue(b.task_over("t1"))
        self.assertFalse(b.task_over("t2"))
        b.add("t2", 400, False)  # 100% → mốc 90 + hết ngân sách (100)
        self.assertIn(90, [a["threshold"] for a in b.alerts])
        self.assertTrue(b.over())
        snap = b.snapshot()
        self.assertFalse(snap["exact"])
        self.assertEqual(snap["per_task"], {"t1": 600, "t2": 400})
        self.assertTrue((self.dir / "alerts.log").exists())

    def test_remaining_basis(self):
        cfg = {"max_tokens": 1000, "thresholds": [20], "basis": "remaining", "on_exceed": "warn"}
        b = O.Budget(cfg, self.dir)
        b.add("t1", 700, True)   # còn 30% > 20 → chưa báo
        self.assertEqual(b.alerts, [])
        b.add("t1", 100, True)   # còn 20% → báo
        self.assertEqual([a["threshold"] for a in b.alerts], [20])
        self.assertEqual(b.snapshot()["pct_used"], 80.0)

    def test_cost_blended_and_split(self):
        cfg = {"max_tokens": 0, "pricing": {"currency": "USD", "per_mtok_input": 2, "per_mtok_output": 10, "per_mtok_blended": 5}}
        b = O.Budget(cfg, self.dir)
        b.add("t1", 1_000_000, True)                    # không có split → blended 5 USD
        b.add("t1", 1_200_000, True, inp=1_000_000, outp=200_000)  # 2 + 2 = 4 USD
        snap = b.snapshot()
        self.assertAlmostEqual(snap["cost"], 9.0, places=4)
        self.assertEqual(snap["cost_currency"], "USD")
        self.assertEqual(snap["in_tokens"], 1_000_000)
        self.assertEqual(snap["out_tokens"], 200_000)
        self.assertAlmostEqual(snap["cost_per_task"]["t1"], 9.0, places=4)

    def test_cost_zero_by_default(self):
        b = O.Budget({"max_tokens": 100}, self.dir)
        b.add("t1", 100, True)
        snap = b.snapshot()
        self.assertEqual(snap["cost"], 0)
        self.assertFalse(snap["cost_estimated"])


class TestSandboxAndInstall(TempRepoCase):
    def test_sandbox_argv_and_env(self):
        rules = default_rules()
        rules["enforce"]["sandbox"] = {"cmd": "sandbox-exec -p (version 1)", "strip_env": ["MY_SECRET_X"], "set_env": {"ORCH_FLAG": "1"}}
        self.assertEqual(O.sandbox_argv(rules, ["copilot", "-p", "hi"]),
                         ["sandbox-exec", "-p", "(version", "1)", "copilot", "-p", "hi"])
        env = O.worker_env(rules, base={"MY_SECRET_X": "a", "PATH": "/bin"})
        self.assertNotIn("MY_SECRET_X", env)
        self.assertEqual(env["ORCH_FLAG"], "1")
        self.assertEqual(env["PATH"], "/bin")
        self.assertIsNone(O.worker_env(default_rules()))

    def test_fallback_candidates(self):
        rules = default_rules(fallback={"enabled": True, "agents": {"dev": ["opencode", "mock"], "tester": []}})
        plan = {"goal": "g", "tasks": []}
        run_dir = self.repo / ".orchestra" / "rf"
        run_dir.mkdir(parents=True)
        r = O.Runner(plan, {}, "mock", 1, run_dir, self.repo, rules)
        dev = {"id": "t1", "role": "dev"}
        self.assertEqual(r.next_fallback(dev, {"mock"}), "opencode")
        self.assertIsNone(r.next_fallback(dev, {"mock", "opencode"}))
        self.assertIsNone(r.next_fallback({"id": "t2", "role": "tester"}, {"mock"}))
        rules["fallback"]["enabled"] = False
        self.assertEqual(r.fallback_candidates(dev), [])

    def test_detect_rules_python_and_node(self):
        (self.repo / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
        (self.repo / "tests").mkdir()
        rules, meta = O.detect_rules(self.repo)
        self.assertEqual(meta["stack"], "python")
        self.assertIn("pytest", " ".join(rules["enforce"]["must_pass"]))
        self.assertIn("pytest", " ".join(rules["enforce"]["must_pass"]))
        node = Path(tempfile.mkdtemp(prefix="orch-node-"))
        try:
            (node / "package.json").write_text(json.dumps({"scripts": {"test": "jest", "lint": "eslint ."}}), encoding="utf-8")
            (node / "yarn.lock").write_text("", encoding="utf-8")
            rules, meta = O.detect_rules(node)
            self.assertEqual(meta["stack"], "node")
            self.assertEqual(rules["enforce"]["bootstrap"], "yarn install --immutable")
            self.assertIn("yarn test", rules["enforce"]["must_pass"])
        finally:
            shutil.rmtree(node, ignore_errors=True)


# ---------- End-to-end với agent mock ----------
class TestEndToEnd(TempRepoCase):
    def _status(self):
        runs = sorted((self.repo / ".orchestra").glob("20*"))
        return runs[-1], json.loads((runs[-1] / "status.json").read_text(encoding="utf-8"))

    def test_run_mock_timing_cost_lock_report(self):
        (self.repo / "orchestra.rules.json").write_text(json.dumps(
            {"budget": {"max_tokens": 0, "pricing": {"per_mtok_blended": 1.0, "currency": "USD"}}}), encoding="utf-8")
        git(self.repo, "add", "-A"); git(self.repo, "commit", "-qm", "rules")
        p = self.write_plan([
            {"id": "t1", "role": "dev", "desc": "tạo file kết quả cho task một", "deps": [], "scope": ["out_t1.txt"], "done_when": "test -f out_t1.txt"},
            {"id": "t2", "role": "tester", "desc": "tạo file kết quả test cho task hai", "deps": ["t1"], "scope": ["tests/out_t2.txt"],
             "done_when": "test -f out_t1.txt && test -f tests/out_t2.txt"},
        ])
        r = self.run_cli("run", str(p), "--agent", "mock", "--workers", "2", env={"MOCK_TOKENS": "500000"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        run_dir, s = self._status()
        self.assertEqual(s["state"], "done"); self.assertTrue(s["finished"])
        self.assertEqual(s["branch"], f"orch/{run_dir.name}/final")
        self.assertTrue(s["base"])
        self.assertGreaterEqual(s["elapsed_s"], 1.5)
        self.assertIn("finished_at", s)
        for i in ("t1", "t2"):
            t = s["tasks"][i]
            self.assertEqual(t["status"], "done")
            self.assertGreaterEqual(t["duration_s"], 0.9)
            self.assertTrue(t["started_at"])
            self.assertAlmostEqual(t["cost"], 0.5, places=3)
        self.assertAlmostEqual(s["budget"]["cost"], 1.0, places=3)
        self.assertFalse((self.repo / ".orchestra" / "lock").exists())
        html = (run_dir / "report.html").read_text(encoding="utf-8")
        self.assertIn("Giây", html); self.assertIn("Chi phí", html)
        # nhánh final chứa kết quả cả 2 task
        self.assertIn("out_t1.txt", git(self.repo, "ls-tree", "-r", "--name-only", s["branch"]).stdout)
        self.assertIn("tests/out_t2.txt", git(self.repo, "ls-tree", "-r", "--name-only", s["branch"]).stdout)
        # CLI status / runs chạy được và hiển thị thời gian + chi phí
        st = self.run_cli("status", "--run", run_dir.name)
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertIn("chi phí", st.stdout)
        rs = self.run_cli("runs")
        self.assertIn(run_dir.name, rs.stdout)

    def test_quota_blocks_task_and_writes_quota_log(self):
        p = self.write_plan([{"id": "tquota", "role": "dev", "desc": "task giả lập hết quota CLI", "deps": [],
                              "scope": ["out_tquota.txt"], "done_when": "true"}])
        r = self.run_cli("run", str(p), "--agent", "mock", "--workers", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("HẾT QUOTA", r.stdout)
        run_dir, s = self._status()
        self.assertEqual(s["tasks"]["tquota"]["status"], "blocked")
        self.assertEqual(s["tasks"]["tquota"]["attempts"], 1)
        self.assertEqual(len(s["quota_hits"]), 1)
        self.assertIn("quota", s["tasks"]["tquota"])
        self.assertTrue((run_dir / "quota.log").exists())
        self.assertIn("HẾT QUOTA", (run_dir / "report.html").read_text(encoding="utf-8"))

    def test_quota_falls_back_to_next_agent(self):
        rules = default_rules(fallback={"enabled": True, "agents": ["mockfb"]})
        plan = {"goal": "g", "max_retries": 0, "tasks": [
            {"id": "tquota1", "role": "dev", "desc": "task hết quota rồi chuyển agent dự phòng thành công", "deps": [],
             "scope": ["out_tquota1.txt"], "done_when": "test -f out_tquota1.txt", "agent": "mock"}]}
        run_dir = self.repo / ".orchestra" / "20260101-000000"; run_dir.mkdir(parents=True)
        fb = [sys.executable, "-c", "open('out_tquota1.txt','w').write('ok');print('tokens used: 500')"]
        O.ADAPTERS["mockfb"] = lambda p, t, r, role="dev", **kw: fb
        try:
            run = O.Runner(plan, {t["id"]: t for t in plan["tasks"]}, "mock", 1, run_dir, self.repo, rules,
                           budget=O.Budget(rules["budget"], run_dir))
            run.final = run.run(); run.finished = True; run.write_status(); run.report()
        finally:
            O.ADAPTERS.pop("mockfb", None)
        s = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
        t = s["tasks"]["tquota1"]
        self.assertEqual(t["status"], "done")
        self.assertEqual(t["agent"], "mockfb")
        self.assertEqual(len(t["fallbacks"]), 1)
        self.assertEqual(s["quota_hits"][0]["fallback"], "mockfb")
        self.assertEqual(s["state"], "done")

    def test_lock_blocks_concurrent_run(self):
        p = self.write_plan([{"id": "t1", "role": "dev", "desc": "task kiểm tra khóa repo chạy song song", "deps": [],
                              "scope": ["out_t1.txt"], "done_when": "true"}])
        (self.repo / ".orchestra").mkdir(exist_ok=True)
        lock = self.repo / ".orchestra" / "lock"
        lock.write_text(json.dumps({"pid": os.getpid(), "run": "other"}), encoding="utf-8")
        r = self.run_cli("run", str(p), "--agent", "mock")
        self.assertEqual(r.returncode, 1)
        self.assertIn("đang có run other", r.stdout + r.stderr)
        # khóa cũ với pid đã chết thì được phép chạy và tự giải phóng
        dead = subprocess.Popen([sys.executable, "-c", "pass"]); dead.wait(); time.sleep(0.05)
        lock.write_text(json.dumps({"pid": dead.pid, "run": "old"}), encoding="utf-8")
        r = self.run_cli("run", str(p), "--agent", "mock")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(lock.exists())

    def test_resume_keeps_done_and_reruns_failed(self):
        p = self.write_plan([
            {"id": "t1", "role": "dev", "desc": "task một chạy xong ngay lần đầu tiên", "deps": [], "scope": ["out_t1.txt"], "done_when": "test -f out_t1.txt"},
            {"id": "t2", "role": "dev", "desc": "task hai lỗi kiểm chứng lần đầu rồi được resume", "deps": [],
             "scope": ["out_t2.txt"], "done_when": "test -f chua-co.flag"},
        ])
        r = self.run_cli("run", str(p), "--agent", "mock", "--workers", "1")
        self.assertEqual(r.returncode, 1)
        old_dir, s1 = self._status()
        self.assertEqual(s1["tasks"]["t1"]["status"], "done")
        self.assertEqual(s1["tasks"]["t2"]["status"], "failed")
        self.assertEqual(s1["state"], "partial")
        # sửa tiêu chí kiểm chứng sai trong plan rồi resume
        plan_txt = (old_dir / "plan.json").read_text(encoding="utf-8").replace("chua-co.flag", "out_t2.txt")
        (old_dir / "plan.json").write_text(plan_txt, encoding="utf-8")
        r2 = self.run_cli("resume", env={"MOCK_TOKENS": "1000"})
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertIn("giữ 1 task done", r2.stdout)
        new_dir, s2 = self._status()
        self.assertNotEqual(new_dir.name, old_dir.name)
        self.assertEqual(s2["state"], "done")
        self.assertEqual(list(s2["tasks"]), ["t2"])
        self.assertEqual(s2["base"], s1["branch"])
        new_plan = json.loads((new_dir / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual([t["id"] for t in new_plan["tasks"]], ["t2"])
        self.assertEqual(new_plan["tasks"][0]["deps"], [])

    def test_resume_without_final_seeds_done_branches(self):
        p = self.write_plan([
            {"id": "t1", "role": "dev", "desc": "task một chạy xong và còn nhánh riêng", "deps": [], "scope": ["out_t1.txt"], "done_when": "test -f out_t1.txt"},
            {"id": "t2", "role": "dev", "desc": "task hai lỗi kiểm chứng để thử seed branch", "deps": [], "scope": ["out_t2.txt"], "done_when": "test -f chua-co.flag"},
        ])
        r = self.run_cli("run", str(p), "--agent", "mock", "--workers", "1")
        self.assertEqual(r.returncode, 1)
        old_dir, s1 = self._status()
        # xoá nhánh final để mô phỏng run dừng trước bước integrate
        git(self.repo, "branch", "-D", s1["branch"])
        plan_txt = (old_dir / "plan.json").read_text(encoding="utf-8").replace("chua-co.flag", "out_t2.txt")
        (old_dir / "plan.json").write_text(plan_txt, encoding="utf-8")
        r2 = self.run_cli("resume")
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        new_dir, s2 = self._status()
        self.assertEqual(s2["state"], "done")
        self.assertEqual(s2["base"], f"orch/{new_dir.name}/seed")
        files = git(self.repo, "ls-tree", "-r", "--name-only", s2["branch"]).stdout
        self.assertIn("out_t1.txt", files)
        self.assertIn("out_t2.txt", files)


if __name__ == "__main__":
    unittest.main(verbosity=2)
