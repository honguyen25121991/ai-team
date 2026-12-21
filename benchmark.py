#!/usr/bin/env python3
"""Benchmark 1 agent (một task lớn) vs multi-agent (chia task theo vai trò) trên cùng một fixture.

  python3 ai-team/benchmark.py                 # mặc định --mode mock (đo overhead scheduler, 0 token)
  python3 ai-team/benchmark.py --mode real     # gọi CLI AI thật (tốn token/quota), cần copilot/opencode/kiro-cli
  python3 ai-team/benchmark.py --json out.json

Mỗi "arm" chạy trong một bản copy git repo riêng (cùng commit gốc, cùng fixture) để so sánh công bằng.
Chỉ số: thời gian tường, task done, token, chi phí ước tính, kết quả kiểm tra fixture.
"""
import argparse, json, shutil, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORCH = HERE / "orchestra.py"
TEST_CMD = "python3 -m unittest discover -s tests -t . -q"

CALC_PY = '''"""Fixture: các phép tính còn để trống."""


def add(a, b):
    raise NotImplementedError("add")


def sub(a, b):
    raise NotImplementedError("sub")


def mul(a, b):
    raise NotImplementedError("mul")


def div(a, b):
    raise NotImplementedError("div")
'''

TEST_CALC_PY = '''import unittest
import calc


class CalcTest(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)

    def test_sub(self):
        self.assertEqual(calc.sub(5, 2), 3)

    def test_mul(self):
        self.assertEqual(calc.mul(3, 4), 12)

    def test_div(self):
        self.assertEqual(calc.div(8, 2), 4.0)


if __name__ == "__main__":
    unittest.main()
'''


def git(cwd, *args):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stdout}{r.stderr}")
    return r.stdout


def make_fixture():
    d = Path(tempfile.mkdtemp(prefix="bench-fixture-"))
    git(d, "init", "-q", "-b", "main")
    git(d, "config", "user.email", "bench@example.com")
    git(d, "config", "user.name", "Benchmark")
    (d / ".git" / "info" / "exclude").write_text(".orchestra\n", encoding="utf-8")
    (d / "calc.py").write_text(CALC_PY, encoding="utf-8")
    (d / "tests").mkdir()
    (d / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (d / "tests" / "test_calc.py").write_text(TEST_CALC_PY, encoding="utf-8")
    git(d, "add", "-A")
    git(d, "commit", "-qm", "fixture: calc stubs + failing tests")
    return d


def copy_fixture(fixture, name):
    d = Path(tempfile.mkdtemp(prefix=f"bench-{name}-"))
    dst = d / "repo"
    shutil.copytree(fixture, dst)
    return dst


def plans(mode):
    """Trả về {arm: (plan, metadata)} cho cùng một công việc (cài đặt calc.py + test)."""
    if mode == "real":
        single = {"goal": "Hoàn thiện calc.py để toàn bộ test đơn vị pass", "max_retries": 1, "tasks": [
            {"id": "all", "role": "dev",
             "desc": "Cài đặt add, sub, mul, div trong calc.py đúng theo tests/test_calc.py; được phép sửa tests nếu cần. "
                     "Chạy toàn bộ test cho tới khi pass.",
             "deps": [], "scope": ["calc.py", "tests/**"], "done_when": TEST_CMD}]}
        multi = {"goal": "Hoàn thiện calc.py để toàn bộ test đơn vị pass (chia vai trò)", "max_retries": 1, "tasks": [
            {"id": "t1", "role": "dev",
             "desc": "Cài đặt add, sub, mul, div trong calc.py đúng theo tests/test_calc.py. Chạy test cho tới khi pass.",
             "deps": [], "scope": ["calc.py"], "done_when": TEST_CMD},
            {"id": "t2", "role": "tester",
             "desc": "Thêm tests/test_edge.py kiểm thử trường hợp biên (số âm, chia hết, chia cho 0 nếu phù hợp) cho calc.py.",
             "deps": ["t1"], "scope": ["tests/test_edge.py"], "done_when": TEST_CMD},
            {"id": "t3", "role": "reviewer",
             "desc": "Đọc diff của t1,t2 đối chiếu tiêu chí và báo lỗi/thiếu sót; không sửa file nào.",
             "deps": ["t2"], "done_when": "", "allow_empty": True}]}
        return {"single": single, "multi": multi}
    single = {"goal": "Mock: 1 agent làm toàn bộ công việc", "max_retries": 0, "tasks": [
        {"id": "all", "role": "dev", "agent": "mock", "desc": "mock làm toàn bộ việc trong một task",
         "deps": [], "scope": ["out_all.txt"], "done_when": "test -f out_all.txt"}]}
    multi = {"goal": "Mock: chia 3 task theo vai trò nối tiếp", "max_retries": 0, "tasks": [
        {"id": "t1", "role": "dev", "agent": "mock", "desc": "mock việc dev phần một",
         "deps": [], "scope": ["out_t1.txt"], "done_when": "test -f out_t1.txt"},
        {"id": "t2", "role": "tester", "agent": "mock", "desc": "mock việc tester sau dev",
         "deps": ["t1"], "scope": ["tests/out_t2.txt"], "done_when": "test -f out_t1.txt && test -f tests/out_t2.txt"},
        {"id": "t3", "role": "dev", "agent": "mock", "desc": "mock việc dev hoàn thiện sau test",
         "deps": ["t2"], "scope": ["out_t3.txt"], "done_when": "test -f out_t3.txt"}]}
    return {"single": single, "multi": multi}


def run_arm(fixture, arm, plan, mode, workers, keep):
    work = copy_fixture(fixture, arm)
    plan_file = work.parent / "plan.json"
    plan_file.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    cmd = [sys.executable, str(ORCH), "run", str(plan_file), "--repo", str(work),
           "--agent", "mock" if mode == "mock" else "copilot", "--workers", str(workers)]
    if keep: cmd.append("--keep-worktrees")
    t0 = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True)
    wall = round(time.time() - t0, 1)
    runs = sorted((work / ".orchestra").glob("20*"))
    st = json.loads((runs[-1] / "status.json").read_text(encoding="utf-8")) if runs and (runs[-1] / "status.json").exists() else None
    tests_ok = None
    if mode == "real":
        w = work / ".orchestra" / "wt" / "verify"
        br = (st or {}).get("branch")
        if br:
            subprocess.run(["git", "worktree", "add", "--detach", str(w), br], cwd=work, capture_output=True, text=True)
            tests_ok = subprocess.run(TEST_CMD, cwd=w, shell=True, capture_output=True, text=True).returncode == 0
            subprocess.run(["git", "worktree", "remove", "--force", str(w)], cwd=work, capture_output=True)
    out = {"arm": arm, "mode": mode, "exit": r.returncode, "wall_s": wall,
           "state": (st or {}).get("state"), "tasks_total": len((st or {}).get("tasks", {})),
           "tasks_done": sum(1 for t in (st or {}).get("tasks", {}).values() if t.get("status") == "done"),
           "tokens": ((st or {}).get("budget") or {}).get("used", 0),
           "cost": ((st or {}).get("budget") or {}).get("cost", 0),
           "elapsed_s": (st or {}).get("elapsed_s"), "tests_pass": tests_ok}
    shutil.rmtree(work, ignore_errors=True)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--mode", choices=["mock", "real"], default="mock")
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--json", dest="json_out", help="ghi kết quả JSON vào file")
    p.add_argument("--keep", action="store_true", help="giữ worktree trong repo tạm (để debug)")
    a = p.parse_args()
    fixture = make_fixture()
    results = []
    try:
        for arm, plan in plans(a.mode).items():
            print(f"\n=== arm={arm} mode={a.mode} ({len(plan['tasks'])} task) ===", flush=True)
            res = run_arm(fixture, arm, plan, a.mode, a.workers, a.keep); results.append(res)
            print(f"  → {res}", flush=True)
    finally:
        shutil.rmtree(fixture, ignore_errors=True)
    print("\n| Arm | Task done | Thời gian (s) | Token | Chi phí | Tests pass |")
    print("|---|---:|---:|---:|---:|---|")
    for x in results:
        print(f"| {x['arm']} | {x['tasks_done']}/{x['tasks_total']} | {x['elapsed_s'] or x['wall_s']} | "
              f"{x['tokens']:,} | {x['cost']} | {'có' if x['tests_pass'] else ('không' if x['tests_pass'] is False else 'n/a')} |")
    if a.mode == "mock":
        print("\nLưu ý: mode mock chỉ đo overhead của scheduler/worktree/merge (0 token, worker giả), KHÔNG đo chất lượng model. "
              "Chạy `--mode real` để đo 1 agent vs multi-agent thật (tốn token/quota).")
    if a.json_out:
        Path(a.json_out).write_text(json.dumps({"mode": a.mode, "results": results}, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Đã ghi {a.json_out}")


if __name__ == "__main__":
    main()
