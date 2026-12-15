#!/usr/bin/env python3
"""LEAD GIẢ: chạy thử toàn bộ đường ống (nhận task -> phân task -> worker làm -> báo cáo) mà không tốn token.

Không phải lead thật: plan được dựng cố định. Lead thật là LLM đọc agents/lead.md (xem lead.sh).
Dùng: LEAD=mock ./lead.sh "yêu cầu"
"""
import json
import subprocess
import sys
import time
from pathlib import Path

ORCH = [sys.executable, str(Path(__file__).resolve().parent / "orchestra.py")]
req = " ".join(sys.argv[1:]).strip() or "demo"
print(f"[LEAD] Nhận yêu cầu: {req}")

tasks = [
    {"id": "t1", "role": "dev", "agent": "mock",
     "desc": f"Làm phần giao diện cho: {req}",
     "deps": [], "scope": ["out_t1.txt"], "done_when": "test -f out_t1.txt"},
    {"id": "t2", "role": "dev", "agent": "mock",
     "desc": f"Làm phần dữ liệu/API cho: {req}",
     "deps": [], "scope": ["out_t2.txt"], "done_when": "test -f out_t2.txt"},
    {"id": "t3", "role": "tester", "agent": "mock",
     "desc": "Viết và chạy test cho t1 và t2",
     "deps": ["t1", "t2"], "scope": ["tests/out_t3.txt"],
     "done_when": "test -f out_t1.txt && test -f out_t2.txt && test -f tests/out_t3.txt"},
]
print(f"[LEAD] Phân rã thành {len(tasks)} task:")
for t in tasks:
    print(f"  - {t['id']} [{t['role']}] {t['desc']}  (chờ: {', '.join(t['deps']) or 'không'})")

plan = Path(".orchestra/plans") / f"demo-{int(time.time())}.json"
plan.parent.mkdir(parents=True, exist_ok=True)
plan.write_text(json.dumps({"goal": req, "max_retries": 1, "tasks": tasks},
                           ensure_ascii=False, indent=2), encoding="utf-8")

for args in (["graph", str(plan)],
             ["run", str(plan), "--agent", "mock", "--workers", "2", "--detach"]):
    r = subprocess.run(ORCH + args, capture_output=True, text=True)
    print(r.stdout.rstrip())
    if r.returncode:
        sys.exit(f"[LEAD] lỗi khi chạy {args[0]}:\n{r.stdout}{r.stderr}")
print("[LEAD] Đã giao việc cho các agent phụ, đang theo dõi...")

out = ""
for _ in range(15):
    out = subprocess.run(ORCH + ["status", "--wait", "20"], capture_output=True, text=True).stdout
    if "ĐÃ DỪNG" in out:
        break
print("[LEAD] Kết quả:\n" + out)
ok = out.count("  done ")
print(f"[LEAD] BÁO CÁO: {ok}/{len(tasks)} task hoàn thành. "
      f"Hãy xem diff của nhánh kết quả rồi tự merge.")
