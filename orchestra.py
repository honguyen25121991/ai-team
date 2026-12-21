#!/usr/bin/env python3
"""Orchestra - DAG scheduler cho multi-agent chạy qua terminal, có rule cưỡng chế.

  orchestra.py init-rules [-o file]
  orchestra.py install  [--repo .] [--force]    # setup tool vào repo: rules, exclude, AGENTS.md
  orchestra.py plan   "mục tiêu" [--planner copilot] -o plan.json
  orchestra.py graph  plan.json
  orchestra.py check  plan.json [--strict]       # kiểm tra plan: lỗi chặn chạy, cảnh báo chất lượng
  orchestra.py run    plan.json [--agent copilot] [--workers 3] [--detach] [--keep-worktrees]
                      [--budget-total N] [--per-task-max N] [--base REF] [--rules file]
  orchestra.py status [--run ID] [--wait 60]     # trạng thái lần chạy (mặc định: mới nhất)
  orchestra.py runs                              # liệt kê các lần chạy
  orchestra.py resume [RUN] [--repo .] [--workers 3] [--agent X]  # chạy tiếp các task chưa xong
  orchestra.py report [--run ID]                 # dựng lại report.html từ status.json
  orchestra.py prune  [--run ID] [--branches] [--yes]   # dọn worktree cũ (mặc định chỉ liệt kê)
  orchestra.py scan   [--repo .] [paths...]      # quét secret trong file track bởi git
"""
import argparse, concurrent.futures as cf, copy, html, json, os, re, shlex, shutil, subprocess, sys, threading, time, traceback
from pathlib import Path

TOOL_DIR = Path(__file__).resolve().parent      # thư mục ai-team (chứa agents/, orchestra.py)
VALID_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
LOCKFILES = ["package-lock.json", "yarn.lock", "pnpm-lock.yaml"]
STATE_VI = {"running": "ĐANG CHẠY", "done": "HOÀN THÀNH", "partial": "MỘT PHẦN (có task lỗi/bị chặn/bỏ qua)",
            "failed": "THẤT BẠI", "crashed": "CRASH"}

# ---------- Rule mặc định (orchestra.rules.json được GỘP SÂU lên trên bộ này) ----------
DEFAULT_RULES = {
    "global": [
        "Chỉ làm đúng nhiệm vụ được giao. Không refactor, không đổi format, không dọn dẹp code ngoài phạm vi.",
        "Không đọc, in, ghi hay hardcode secret (API key, token, mật khẩu, keystore, file .env).",
        "Không thêm/nâng cấp/xóa dependency và không sửa file lock, trừ khi nhiệm vụ yêu cầu rõ.",
        "Không đổi package name, bundle id, version, cấu hình ký (signing), cấu hình CI.",
        "Không xóa file. Không chạy git push, git reset --hard, git checkout sang nhánh khác, rm -rf.",
        "Không xóa hay nới lỏng test/assertion có sẵn, không tắt lint để làm cho kiểm tra pass; hãy sửa code.",
        "Nếu không chạy được lệnh vì thiếu quyền thì đừng cố vượt quyền: scheduler sẽ tự chạy kiểm tra sau khi bạn xong.",
        "Nếu bị chặn (thiếu thông tin, cần quyết định thiết kế, cần sửa ngoài phạm vi cho phép) thì DỪNG, không đoán, và để dòng cuối cùng là: BLOCKED: <lý do + câu hỏi cho lead>.",
        "Khi hoàn thành, dòng cuối cùng là một dòng tóm tắt: đã làm gì, sửa những file nào.",
    ],
    "roles": {
        "dev": ["Giữ nguyên style, cấu trúc thư mục và cách đặt tên hiện có của dự án."],
        "tester": ["Chỉ thêm hoặc sửa file test. Không sửa code production."],
        "reviewer": ["Chỉ đọc và báo cáo. Không sửa bất kỳ file nào."],
    },
    # Mỗi vai trò chạy bằng một CLI agent riêng (task có "agent" thì task thắng map này).
    # `install` sẽ tự chọn theo CLI có trong PATH; đây chỉ là mặc định.
    "role_agents": {
        "dev": "copilot",
        "tester": "opencode",
        "reviewer": "kiro-cli",
    },
    "enforce": {
        "forbidden_paths": [
            ".env", ".env.*", "*.pem", "*.p12", "*.jks", "*.keystore", "key.properties",
            "google-services.json", "GoogleService-Info.plist", ".github/**", "ios/Pods/**",
            ".agents/**", "orchestra.rules.json", "AGENTS.md", "CLAUDE.md", "GEMINI.md", "ai-team/**",
        ],
        "forbidden_content_regex": [
            r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----",
            r"(?i)(api[_-]?key|secret|token|password)\s*[:=]\s*['\"][A-Za-z0-9_\-]{16,}['\"]",
            r"AKIA[0-9A-Z]{16}",
            r"\bgh[pousr]_[A-Za-z0-9]{36}\b",
            r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b",
            r"\bAIza[0-9A-Za-z_-]{35}\b",
            r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b",
            r"(?i)aws_secret_access_key\s*[:=]\s*['\"]?[A-Za-z0-9/+=]{40}",
        ],
        # Vai trò GIỚI HẠN thêm scope của task (cả hai cùng phải thỏa, vai trò không bị scope ghi đè)
        "allowed_paths_by_role": {"tester": ["test/**", "tests/**", "**/__tests__/**", "**/*.test.*", "**/*_test.*"], "reviewer": []},
        "require_scope": True,        # task của vai trò không có allowlist (vd dev) bắt buộc khai "scope"; muốn toàn quyền thì ghi ["**"]
        "max_files_changed": 15,
        "max_diff_lines": 800,
        "max_deleted_files": 0,
        "ignore_for_limits": LOCKFILES,   # file không tính vào giới hạn số file / số dòng (task có thể ghi đè max_files_changed, max_diff_lines)
        "bootstrap": "",              # chạy trong worktree mới TRƯỚC khi agent làm việc, vd "yarn install --immutable" (chuỗi hoặc danh sách)
        "must_pass": [],              # chạy SAU agent (và trên nhánh final). Phải là lệnh chạy test THẬT, đừng dùng --passWithNoTests/--onlyChanged
        "verify_final": True,         # chạy bootstrap + must_pass trên nhánh final sau khi merge
        "ignore_globs": [],           # (tùy chọn) glob bỏ qua khi `scan` secret toàn repo
        # Sandbox cho worker (mặc định tắt): "cmd" được ghép trước argv của CLI agent,
        # vd "sandbox-exec -p ..." hoặc "bwrap ...". "strip_env" xóa biến môi trường khỏi tiến trình con.
        "sandbox": {"cmd": "", "strip_env": [], "set_env": {}},
    },
    # Agent dự phòng khi CLI hết quota: thử lần lượt, không thử lại chính agent đã hết quota.
    # agents: danh sách dùng chung, hoặc {"dev": [...], "tester": [...], "reviewer": [...]}. [] = tắt.
    "fallback": {"enabled": True, "agents": []},
    # Ngân sách token của MỖI lần chạy (cộng dồn mọi worker; token của lead KHÔNG được tính)
    "budget": {
        "max_tokens": 1000000,
        "thresholds": [50, 70, 90],
        "basis": "used",              # "used": báo khi ĐÃ DÙNG chạm mốc % | "remaining": báo khi CÒN LẠI xuống dưới mốc %
        "on_exceed": "warn",          # "warn": chỉ cảnh báo, không bỏ dở task | "stop": hết ngân sách thì không khởi chạy thêm task
        "max_tokens_per_task": 300000,
        "count_cache_read": False,
        "notify_cmd": "",             # chạy khi có cảnh báo; biến môi trường: TOKEN_MESSAGE, TOKEN_PCT, TOKEN_USED, TOKEN_MAX
        "quota_cmd": "",              # (tùy chọn) lệnh in ra % quota ngoài đã dùng (0-100)
        # Giá ước tính để quy đổi token → tiền (mọi trường mặc định 0 = không tính).
        # per_mtok_input/per_mtok_output dùng khi CLI trả usage tách input/output (vd claude JSON);
        # per_mtok_blended dùng cho phần token chỉ có tổng (copilot/opencode/kiro...).
        "pricing": {"currency": "USD", "per_mtok_input": 0, "per_mtok_output": 0, "per_mtok_blended": 0},
    },
    # Nhận diện CLI hết quota/giới hạn sử dụng (regex, không phân biệt hoa thường). [] = dùng bộ mặc định trong code.
    "quota_patterns": [],
    # Claude Code: chặn/cho phép lệnh ngay ở tầng CLI (kiểm tra tên cờ bằng `claude --help`)
    "claude_tools": {
        "allowed": ["Bash(git status:*)", "Bash(git diff:*)", "Bash(yarn lint:*)", "Bash(yarn typecheck:*)", "Bash(yarn test:*)", "Bash(yarn jest:*)"],
        "disallowed": ["Bash(git push:*)", "Bash(rm -rf:*)", "Bash(git reset --hard:*)", "Read(./.env)", "Read(./.env.*)"],
    },
    # GitHub Copilot CLI (`copilot -p`): deny luôn thắng allow
    "copilot": {
        "allow_all_tools": True,      # worker chạy trong worktree riêng; rule được kiểm trên diff trước khi merge
        "deny": ["shell(rm)", "shell(sudo)", "shell(git push)", "shell(git reset)", "shell(git checkout)", "shell(git clean)", "shell(env)", "shell(printenv)"],
        "model": "",
    },
    # OpenCode CLI (`opencode run`). model/agent để trống = dùng cấu hình mặc định của máy.
    "opencode": {"model": "", "agent": "", "extra_args": []},
    # Kiro CLI (`kiro-cli chat --no-interactive`). model/agent để trống = dùng cấu hình mặc định.
    "kiro_cli": {"model": "", "agent": "", "trust_all_tools": True, "trust_workspace": True, "extra_args": []},
}

# ---------- Adapter: (prompt, task_id, rules, role=...) -> argv ----------
def _claude(p, t, r, **kw):
    c = r.get("claude_tools", {})
    a = ["claude", "--permission-mode", "acceptEdits", "--output-format", "json"]
    if c.get("allowed"): a += ["--allowedTools", ",".join(c["allowed"])]
    if c.get("disallowed"): a += ["--disallowedTools", ",".join(c["disallowed"])]
    return a + ["-p", p]

def _copilot(p, t, r, role="dev", **kw):
    c = r.get("copilot", {})
    a = ["copilot", "-p", p, "--no-ask-user", "--output-format", "json"]
    if c.get("model"): a.append(f"--model={c['model']}")
    if c.get("allow_all_tools", True): a.append("--allow-all-tools")
    deny = list(c.get("deny", [])) + (["write"] if role == "reviewer" else [])
    return a + [f"--deny-tool={d}" for d in deny]

def _opencode(p, t, r, **kw):
    c = r.get("opencode", {})
    a = ["opencode", "run", "--auto"]          # --auto: tự duyệt quyền, worker chạy trong worktree riêng
    if c.get("model"): a += ["-m", c["model"]]
    if c.get("agent"): a += ["--agent", c["agent"]]
    return a + list(c.get("extra_args") or []) + [p]

def _kiro(p, t, r, **kw):
    c = r.get("kiro_cli", {})
    a = ["kiro-cli", "chat", "--no-interactive"]   # không hỏi user; chạy một lượt rồi thoát
    if c.get("trust_all_tools", True): a.append("--trust-all-tools")
    if c.get("trust_workspace", True): a.append("--trust-workspace")
    if c.get("model"): a += ["--model", c["model"]]
    if c.get("agent"): a += ["--agent", c["agent"]]
    return a + list(c.get("extra_args") or []) + [p]

ADAPTERS = {
    "copilot": _copilot,
    "claude": _claude,
    "codex":  lambda p, t, r, **kw: ["codex", "exec", "--full-auto", p],
    "gemini": lambda p, t, r, **kw: ["gemini", "--yolo", "-p", p],
    "opencode": _opencode,
    "kiro-cli": _kiro,
    # agent giả để thử scheduler và rule mà không tốn token (MOCK_FILE: ghi vào file chỉ định thay vì out_<id>.txt)
    # task có "quota" trong id sẽ giả lập CLI hết quota (exit 2, in thông báo quota)
    "mock":   lambda p, t, r, role="dev", **kw: [sys.executable, "-c",
                f"import time,os,sys;time.sleep(1);"
                f"target=os.environ.get('MOCK_FILE') or ('tests/out_{t}.txt' if '{role}'=='tester' else 'out_{t}.txt');"
                f"os.makedirs(os.path.dirname(target) or '.',exist_ok=True);"
                f"print('ERROR: usage limit reached (quota exceeded)') if 'quota' in '{t}' else open(target,'w').write('done {t}');"
                f"print('tokens used: '+os.environ.get('MOCK_TOKENS','1000'));"
                f"print('BLOCKED: can quyet dinh tu lead' if 'blk' in '{t}' else 'mock ok {t}');"
                f"sys.exit(2 if 'quota' in '{t}' else 0)"],
}

# ---------- Nhận diện CLI hết quota / giới hạn sử dụng ----------
QUOTA_PATTERNS = [
    r"exceeded your current quota", r"insufficient[_ ]quota", r"quota (?:exceeded|exhausted|reached)",
    r"out of (?:credits|quota)", r"credit balance", r"usage limit",
    r"rate limit", r"too many requests", r"status[ :]?429|429 too many",
    r"hết (?:quota|hạn mức)", r"vượt (?:quota|hạn mức)",
]

def compile_quota(rules):
    pats = (rules or {}).get("quota_patterns") or QUOTA_PATTERNS
    return re.compile("|".join(f"(?:{p})" for p in pats), re.I)

def quota_line(rx, out):
    """Dòng đầu tiên (từ cuối lên) khớp dấu hiệu hết quota, để báo cho Lead."""
    for l in reversed((out or "").splitlines()):
        if rx.search(l): return l.strip()[:300]
    return "CLI báo hết quota / giới hạn sử dụng"

def sh(cmd, cwd=None, shell=False, timeout=None, env=None):
    r = subprocess.run(cmd, cwd=cwd, shell=shell, capture_output=True, text=True, errors="replace", timeout=timeout, env=env)
    return r.returncode, (r.stdout + r.stderr)

# ---------- Sandbox tùy chọn: bọc argv worker + lọc biến môi trường ----------
def sandbox_cfg(rules):
    return (rules or {}).get("enforce", {}).get("sandbox") or {}

def sandbox_argv(rules, argv):
    """Ghép enforce.sandbox.cmd trước argv của CLI worker (nếu có cấu hình)."""
    cmd = sandbox_cfg(rules).get("cmd")
    return shlex.split(cmd) + list(argv) if cmd else list(argv)

def worker_env(rules, base=None):
    """Môi trường cho tiến trình worker: bỏ các biến trong strip_env, thêm set_env."""
    c = sandbox_cfg(rules)
    env = dict(os.environ if base is None else base)
    for k in c.get("strip_env") or []:
        env.pop(k, None)
    for k, v in (c.get("set_env") or {}).items():
        env[str(k)] = str(v)
    return env if (c.get("strip_env") or c.get("set_env") or c.get("cmd")) else None

# ---------- Quét secret trong file đã track ----------
SECRET_SCAN_SKIP = re.compile(r"(^|/)(node_modules|\.git|\.yarn|vendor|Pods|build|dist)/|\.(lock|png|jpg|jpeg|gif|webp|pdf|zip|gz|tgz|jar|keystore|jks|p12|pem|so|dylib|dll|exe|ttf|woff2?)$", re.I)

def secret_patterns(rules):
    return [re.compile(p) for p in (rules or {}).get("enforce", {}).get("forbidden_content_regex", [])]

def scan_secrets(repo, paths=None, rules=None):
    """Quét nội dung các file track bởi git tìm secret. Trả về list {file, line, pattern}."""
    repo = Path(repo)
    if paths:
        names = []
        for p in paths:
            pp = Path(p)
            full = pp if pp.is_absolute() else repo / pp
            if full.is_dir(): names += [str(f.relative_to(repo)) for f in full.rglob("*") if f.is_file()]
            elif full.exists():
                try: names.append(str(full.relative_to(repo)))
                except ValueError: names.append(str(full))
    else:
        names = [x for x in sh(["git", "ls-files", "-z"], cwd=repo)[1].split("\0") if x]
    ignore = (rules or {}).get("enforce", {}).get("ignore_globs", [])
    pats = secret_patterns(rules)
    hits = []
    for n in names:
        if SECRET_SCAN_SKIP.search(n) or (ignore and gmatch(n, ignore)): continue
        f = repo / n
        try:
            data = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if "\x00" in data: continue
        for ln, line in enumerate(data.splitlines(), 1):
            for p in pats:
                if p.search(line):
                    hits.append({"file": n, "line": ln, "pattern": p.pattern[:60], "text": line.strip()[:160]})
                    break
    return hits

def format_scan_hits(hits):
    return "\n".join(f"{h['file']}:{h['line']}: secret (khớp /{h['pattern']}.../) {h['text']}" for h in hits)

# ---------- Rules ----------
def glob_re(pat):
    i, out = 0, ""
    while i < len(pat):
        if pat.startswith("**/", i): out += "(?:.*/)?"; i += 3
        elif pat.startswith("**", i): out += ".*"; i += 2
        elif pat[i] == "*": out += "[^/]*"; i += 1
        elif pat[i] == "?": out += "[^/]"; i += 1
        else: out += re.escape(pat[i]); i += 1
    return re.compile("^" + out + "$")

def gmatch(path, pats):
    for p in pats:
        target = path if "/" in p else path.rsplit("/", 1)[-1]  # không có "/" thì khớp theo tên file, kiểu .gitignore
        if glob_re(p).match(target): return True
    return False

def _prefix(p):
    if "/" not in p and re.search(r"[*?]", p): return ""      # khớp theo tên file ở mọi thư mục
    m = re.search(r"[*?]", p)
    return p[:m.start()] if m else p

def patterns_overlap(a, b):
    pa, pb = _prefix(a), _prefix(b)
    if pa == a and pb == b: return a == b
    return pa.startswith(pb) or pb.startswith(pa)

def scopes_overlap(sa, sb): return any(patterns_overlap(x, y) for x in sa for y in sb)

def deep_merge(base, over):
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out

def load_rules(path, repo):
    p = Path(path) if path else repo / "orchestra.rules.json"
    if not p.exists():
        print("[rules] không có orchestra.rules.json, dùng bộ rule mặc định (chạy init-rules để chỉnh)")
        return copy.deepcopy(DEFAULT_RULES)
    try: r = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e: sys.exit(f"{p} không phải JSON hợp lệ: {e}")
    print(f"[rules] dùng {p} (gộp sâu lên bộ mặc định)")
    return deep_merge(DEFAULT_RULES, r)

def get_bootstrap(rules):
    en = rules.get("enforce", {}); b = en.get("bootstrap") or en.get("setup_cmd")  # setup_cmd: tên cũ
    return [b] if isinstance(b, str) else list(b or [])

def rule_warnings(rules, repo):
    en = rules.get("enforce", {}); w = []
    boot = get_bootstrap(rules); bs = " ".join(boot)
    if (repo / "package.json").exists() and not boot:
        w.append("repo có package.json nhưng chưa đặt enforce.bootstrap: worktree mới không có node_modules, lint/test sẽ lỗi")
    if "npm ci" in bs and not (repo / "package-lock.json").exists():
        w.append("bootstrap dùng `npm ci` nhưng không có package-lock.json (npm ci sẽ lỗi)"
                 + ("; repo có yarn.lock, hãy dùng `yarn install --frozen-lockfile`" if (repo / "yarn.lock").exists() else ""))
    if "yarn" in bs and (repo / "package-lock.json").exists() and not (repo / "yarn.lock").exists():
        w.append("bootstrap dùng yarn nhưng repo chỉ có package-lock.json: hãy chốt MỘT trình quản lý gói")
    if en.get("must_pass") and not boot:
        w.append("có must_pass nhưng không có bootstrap")
    for c in en.get("must_pass", []):
        if "--passWithNoTests" in c or "--onlyChanged" in c:
            w.append(f"must_pass `{c}` có thể không chạy test nào (--passWithNoTests/--onlyChanged); dùng lệnh chạy test thật")
    for r_, ag_ in (rules.get("role_agents") or {}).items():
        if ag_ in ADAPTERS and ag_ != "mock" and not shutil.which(ag_):
            w.append(f"role_agents: '{ag_}' (vai trò {r_}) không có trong PATH")
    return w

def fail_summary(feedback, viol):
    """Tóm tắt lỗi dễ đọc: vi phạm rule thì liệt kê, còn lại thì dòng đầu + dòng lỗi đáng chú ý nhất (thay vì 200 ký tự cuối của log)."""
    if viol: return "VI PHẠM RULE: " + "; ".join(viol)[:200]
    lines = [l.strip() for l in feedback.strip().splitlines() if l.strip()]
    if not lines: return "thất bại (không có thông tin)"
    key = next((l for l in reversed(lines[1:]) if re.search(r"Tests:|[Ee]rror|FAIL|failed|✕|✖", l)), None) \
          or next((l for l in reversed(lines[1:]) if re.search(r"[A-Za-zÀ-ỹ]{3}", l)), "")
    return lines[0][:110] + (f" … {key[:90]}" if key else "")

def role_scope(rules, role): return rules.get("enforce", {}).get("allowed_paths_by_role", {}).get(role)

def resolve_agent(t, rules, default_agent):
    """Agent của task: ưu tiên "agent" trong task → map role_agents theo vai trò → --agent của lần chạy."""
    return t.get("agent") or (rules.get("role_agents") or {}).get(t.get("role")) or default_agent

def role_doc(repo, role):
    """File hướng dẫn vai trò: repo/.agents/roles/<role>.md (override) → ai-team/agents/roles/<role>.md."""
    for p in (Path(repo) / ".agents" / "roles" / f"{role}.md", TOOL_DIR / "agents" / "roles" / f"{role}.md"):
        if p.exists(): return p
    return None

def rules_text(rules, t):
    en = rules.get("enforce", {})
    lines = list(rules.get("global", [])) + list(rules.get("roles", {}).get(t["role"], []))
    ts, rs = t.get("scope"), role_scope(rules, t["role"])
    if ts is not None: lines.append("Chỉ được sửa file khớp scope của task: " + (", ".join(ts) if ts else "(không file nào, chỉ đọc)"))
    if rs is not None: lines.append(f"Vai trò {t['role']} chỉ được sửa: " + (", ".join(rs) if rs else "(không file nào, chỉ đọc)"))
    if en.get("forbidden_paths"): lines.append("Tuyệt đối không đụng tới: " + ", ".join(en["forbidden_paths"]))
    cap = t.get("max_tokens") or rules.get("budget", {}).get("max_tokens_per_task")
    if cap: lines.append(f"Ngân sách token của task này khoảng {cap:,}: chỉ đọc file cần thiết, không quét cả repo, không lặp lại thao tác thừa.")
    lines.append(f"Giới hạn thay đổi: tối đa {t.get('max_files_changed', en.get('max_files_changed', 'không giới hạn'))} file, "
                 f"{t.get('max_diff_lines', en.get('max_diff_lines', 'không giới hạn'))} dòng (không tính file lock).")
    return "\n".join(f"{n}. {x}" for n, x in enumerate(lines, 1))

def check_rules(rules, t, w):
    """Kiểm tra diff của agent so với rule. Trả về (danh sách vi phạm, danh sách file đã đổi)."""
    en, v = rules.get("enforce", {}), []
    sh(["git", "add", "-A"], cwd=w)
    files = [f for f in sh(["git", "diff", "--cached", "--name-only"], cwd=w)[1].splitlines() if f]
    deleted = [f for f in sh(["git", "diff", "--cached", "--name-only", "--diff-filter=D"], cwd=w)[1].splitlines() if f]
    ignore = en.get("ignore_for_limits", LOCKFILES)
    counted = [f for f in files if not gmatch(f, ignore)]
    lines = 0
    for l in sh(["git", "diff", "--cached", "--numstat"], cwd=w)[1].splitlines():
        n = l.split("\t", 2)
        if len(n) == 3 and n[0].isdigit() and n[1].isdigit() and not gmatch(n[2], ignore): lines += int(n[0]) + int(n[1])
    bad = [f for f in files if gmatch(f, en.get("forbidden_paths", []))]
    if bad: v.append("đụng file bị cấm: " + ", ".join(bad))
    ts, rs = t.get("scope"), role_scope(rules, t["role"])
    if ts is not None:
        out = [f for f in files if not gmatch(f, ts)]
        if out: v.append("sửa ngoài scope của task: " + ", ".join(out))
    if rs is not None:
        out = [f for f in files if not gmatch(f, rs)]
        if out: v.append(f"sửa ngoài phạm vi của vai trò {t['role']}: " + ", ".join(out))
    mf, ml = t.get("max_files_changed", en.get("max_files_changed", 10**9)), t.get("max_diff_lines", en.get("max_diff_lines", 10**9))
    if len(counted) > mf: v.append(f"sửa {len(counted)} file, vượt giới hạn {mf}")
    if lines > ml: v.append(f"thay đổi {lines} dòng, vượt giới hạn {ml}")
    if len(deleted) > en.get("max_deleted_files", 10**9): v.append("xóa file: " + ", ".join(deleted))
    cur = ""
    for l in sh(["git", "diff", "--cached", "-U0"], cwd=w)[1].splitlines():
        if l.startswith("+++ b/"): cur = l[6:]
        elif l.startswith("+") and not l.startswith("+++"):
            for rx in en.get("forbidden_content_regex", []):
                if re.search(rx, l): v.append(f"nội dung nhạy cảm trong {cur} (khớp /{rx[:30]}.../)"); break
    return v, files

# ---------- Token: đọc usage từ output của CLI, theo dõi ngân sách, cảnh báo theo mốc ----------
_TOK_LINE = re.compile(r"^\s*tokens used\b[ \t:]*([\d,]+)?\s*$", re.I)

def copilot_text(out):
    """Copilot CLI --output-format json (JSONL): lấy nội dung assistant.message cuối cùng."""
    last = None
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith("{"): continue
        try: ev = json.loads(line)
        except ValueError: continue
        if ev.get("type") == "assistant.message":
            c = (ev.get("data") or {}).get("content")
            if isinstance(c, str) and c.strip(): last = c
    return last if last is not None else out

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
TOOL_NOISE = re.compile(r"^(?:\[tool\]|\[INFO\]|\[KRS\]|\[WARN\]|\[DEBUG\]|> build|\$ |Created file successfully|Wrote file successfully)")

def concise(out):
    """Bỏ mã ANSI và log tiến trình của CLI (opencode/kiro-cli), giữ phần agent trả lời."""
    ls = [ANSI_RE.sub("", l).strip() for l in (out or "").splitlines()]
    return "\n".join(l for l in ls if l and not TOOL_NOISE.match(l))

FINAL_RE = re.compile(r"^(?:xong|done|hoàn thành|tóm tắt|summary)\b", re.I)

def final_line(out):
    """Dòng tóm tắt cuối của agent; ưu tiên dòng có nhãn XONG/DONE/HOÀN THÀNH."""
    ls = [l.strip() for l in (out or "").splitlines() if l.strip()]
    for l in reversed(ls):
        if FINAL_RE.match(l): return l[:200]
    return (ls[-1] if ls else "ok")[:200]

def parse_result(out, prompt, count_cache=False):
    """Trả về (văn bản trả lời, số token, chính xác?). Claude: JSON `result`/`usage`; dòng 'tokens used'; còn lại ước lượng ~4 ký tự/token."""
    m = re.search(r"\{.*\}", out, re.S)
    if m:
        try:
            d = json.loads(m.group(0))
            if isinstance(d, dict) and "result" in d:
                u = d.get("usage") or {}
                keys = ["input_tokens", "output_tokens", "cache_creation_input_tokens"] + (["cache_read_input_tokens"] if count_cache else [])
                return str(d["result"]), sum(int(u.get(k) or 0) for k in keys), True
        except (ValueError, TypeError):
            pass
    lines, keep, tok, i = out.splitlines(), [], None, 0
    while i < len(lines):
        mm = _TOK_LINE.match(lines[i])
        if mm:
            if mm.group(1): tok = int(mm.group(1).replace(",", ""))
            elif i + 1 < len(lines) and re.fullmatch(r"\s*[\d,]+\s*", lines[i + 1]): tok = int(lines[i + 1].replace(",", "").strip()); i += 1
            i += 1; continue
        keep.append(lines[i]); i += 1
    if tok is not None: return "\n".join(keep), tok, True
    return out, (len(prompt) + len(out)) // 4, False

def usage_split(out):
    """Lấy (input_tokens, output_tokens) nếu CLI trả usage tách (vd claude JSON), ngược lại (None, None)."""
    m = re.search(r"\{.*\}", out or "", re.S)
    if m:
        try: d = json.loads(m.group(0))
        except ValueError: d = None
        if isinstance(d, dict) and isinstance(d.get("usage"), dict):
            u = d["usage"]
            if "input_tokens" in u or "output_tokens" in u:
                inp = int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
                return inp, int(u.get("output_tokens") or 0)
    return None, None

def token_cost(cfg, tokens, inp=None, outp=None):
    """Quy đổi token → tiền theo budget.pricing. Trả về (cost, dùng_giá_tách?)."""
    p = (cfg or {}).get("pricing") or {}
    if inp is not None and outp is not None and (p.get("per_mtok_input") or p.get("per_mtok_output")):
        return (inp * float(p.get("per_mtok_input") or 0) + outp * float(p.get("per_mtok_output") or 0)) / 1e6, True
    rate = float(p.get("per_mtok_blended") or 0)
    return (tokens * rate / 1e6, False) if rate else (0.0, False)

class Budget:
    def __init__(self, cfg, run_dir):
        self.cfg, self.dir = cfg, run_dir
        self.max = int(cfg.get("max_tokens") or 0)
        self.used, self.exact, self.quota_pct = 0, True, 0.0
        self.per_task, self.alerts, self.fired = {}, [], set()
        self.cost, self.cost_exact, self.cost_per_task = 0.0, True, {}
        self.in_tok, self.out_tok = 0, 0
        self.lock = threading.RLock()

    def pct_used(self): return 100.0 * self.used / self.max if self.max else 0.0

    def add(self, task, tokens, exact, inp=None, outp=None):
        with self.lock:
            self.used += tokens; self.per_task[task] = self.per_task.get(task, 0) + tokens
            self.exact = self.exact and exact
            if inp is not None: self.in_tok += inp
            if outp is not None: self.out_tok += outp
            c, split = token_cost(self.cfg, tokens, inp, outp)
            self.cost += c; self.cost_per_task[task] = self.cost_per_task.get(task, 0.0) + c
            self.cost_exact = self.cost_exact and (split or exact)
            if self.max: self._check("run", self.pct_used())

    def poll_quota(self):
        cmd = self.cfg.get("quota_cmd")
        if not cmd: return
        try:
            m = re.search(r"\d+(?:\.\d+)?", sh(cmd, shell=True, timeout=20)[1])
            if m:
                with self.lock: self.quota_pct = float(m.group(0)); self._check("quota", self.quota_pct)
        except Exception: pass

    def over(self):
        if self.cfg.get("on_exceed", "warn") != "stop": return False
        with self.lock: return max(self.pct_used(), self.quota_pct) >= 100

    def task_over(self, task, cap=None):
        cap = cap or self.cfg.get("max_tokens_per_task")
        with self.lock: return bool(cap) and self.per_task.get(task, 0) >= cap

    def _check(self, source, pct):
        ub = self.cfg.get("basis", "used") != "remaining"
        ths = sorted(set(self.cfg.get("thresholds", [50, 70, 90])), reverse=not ub) + [100 if ub else 0]
        for th in ths:
            hit = pct >= th if ub else (100 - pct) <= th
            if hit and (source, th) not in self.fired:
                self.fired.add((source, th)); self._alert(source, th, pct, ub)

    def _alert(self, source, th, pct, ub):
        what = "ngân sách token của lần chạy" if source == "run" else "quota ngoài (quota_cmd)"
        msg = f"{what}: ĐÃ DÙNG {pct:.0f}% (chạm mốc {th}%)" if ub else f"{what}: CÒN {100 - pct:.0f}% (xuống dưới mốc {th}%)"
        if source == "run": msg += f" - {self.used:,}/{self.max:,} token" + ("" if self.exact else " (một phần là ước lượng)")
        if (ub and th >= 100) or (not ub and th <= 0):
            msg += " - HẾT NGÂN SÁCH" + (": không khởi chạy thêm task" if self.cfg.get("on_exceed", "warn") == "stop" else " (chỉ cảnh báo, task vẫn chạy tiếp)")
        rec = {"time": time.strftime("%H:%M:%S"), "source": source, "threshold": th, "pct_used": round(pct, 1), "message": msg}
        self.alerts.append(rec); print(f"[TOKEN] ⚠ {msg}", flush=True)
        with open(self.dir / "alerts.log", "a", encoding="utf-8") as f: f.write(f"{rec['time']} {msg}\n")
        if self.cfg.get("notify_cmd"):
            env = {**os.environ, "TOKEN_MESSAGE": msg, "TOKEN_PCT": f"{pct:.0f}", "TOKEN_USED": str(self.used), "TOKEN_MAX": str(self.max)}
            subprocess.Popen(self.cfg["notify_cmd"], shell=True, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def snapshot(self):
        with self.lock:
            p = self.cfg.get("pricing") or {}
            has_price = any(float(p.get(k) or 0) for k in ("per_mtok_input", "per_mtok_output", "per_mtok_blended"))
            return {"max_tokens": self.max, "used": self.used, "pct_used": round(self.pct_used(), 1), "exact": self.exact,
                    "quota_pct": self.quota_pct, "per_task": dict(self.per_task), "alerts": list(self.alerts),
                    "cost": round(self.cost, 4), "cost_currency": p.get("currency") or "USD",
                    "cost_estimated": bool(has_price and not self.cost_exact), "cost_per_task": {k: round(v, 4) for k, v in self.cost_per_task.items()},
                    **({"in_tokens": self.in_tok, "out_tokens": self.out_tok} if (self.in_tok or self.out_tok) else {})}

# ---------- Plan: nạp, kiểm tra ----------
def load_plan(path):
    try: plan = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e: sys.exit(f"không đọc được plan {path}: {e}")
    if not isinstance(plan, dict) or not isinstance(plan.get("tasks"), list) or not plan["tasks"]:
        sys.exit('plan lỗi: cần {"goal": "...", "tasks": [...]} với ít nhất 1 task')
    plan.setdefault("goal", "(không có goal)")
    tasks = {}
    for t in plan["tasks"]:
        if not isinstance(t, dict) or "id" not in t: sys.exit('plan lỗi: mỗi task phải là object có "id"')
        if t["id"] in tasks: sys.exit(f"plan lỗi: id task bị trùng: {t['id']}")
        t.setdefault("deps", []); t.setdefault("role", "dev"); t.setdefault("done_when", ""); t.setdefault("desc", "")
        tasks[t["id"]] = t
    return plan, tasks

def find_cycle(tasks):
    indeg = {i: len(t["deps"]) for i, t in tasks.items()}
    ready = [i for i, n in indeg.items() if n == 0]; seen = 0
    while ready:
        i = ready.pop(); seen += 1
        for j, t in tasks.items():
            if i in t["deps"]:
                indeg[j] -= 1
                if indeg[j] == 0: ready.append(j)
    return [i for i, n in indeg.items() if n > 0] if seen != len(tasks) else []

def topo_order(tasks):
    indeg = {i: len(t["deps"]) for i, t in tasks.items()}
    ready = [i for i, n in indeg.items() if n == 0]; order = []
    while ready:
        i = ready.pop(0); order.append(i)
        for j, t in tasks.items():
            if i in t["deps"]:
                indeg[j] -= 1
                if indeg[j] == 0: ready.append(j)
    if len(order) != len(tasks): raise ValueError("DAG có chu trình")
    return order

def validate_plan(plan, tasks, rules, default_agent, repo):
    """Trả về (lỗi, cảnh báo). Lỗi chặn `run`; cảnh báo chỉ in (và thành lỗi với `check --strict`)."""
    err, warn = [], []
    en = rules.get("enforce", {}); roles = set(rules.get("roles", {})) | {"dev", "tester", "reviewer"}
    for r_, ag_ in (rules.get("role_agents") or {}).items():
        if r_ not in roles: err.append(f"role_agents: vai trò '{r_}' không tồn tại (có: {', '.join(sorted(roles))})")
        if ag_ not in ADAPTERS: err.append(f"role_agents: agent '{ag_}' của vai trò '{r_}' không tồn tại (có: {', '.join(ADAPTERS)})")
    fb = (rules.get("fallback") or {}).get("agents")
    fb_list = list(fb.values()) if isinstance(fb, dict) else (list(fb) if isinstance(fb, list) else [])
    for grp in fb_list:
        for a_ in (grp if isinstance(grp, list) else [grp]):
            if a_ not in ADAPTERS: err.append(f"fallback: agent '{a_}' không tồn tại (có: {', '.join(ADAPTERS)})")
    sb = (rules.get("enforce") or {}).get("sandbox") or {}
    if sb.get("cmd"):
        try: shlex.split(sb["cmd"])
        except ValueError as e: err.append(f"enforce.sandbox.cmd không hợp lệ: {e}")
    for i, t in tasks.items():
        if not isinstance(i, str) or not VALID_ID.match(i):
            err.append(f"id '{i}' không hợp lệ (chỉ chữ, số, _ và -, bắt đầu bằng chữ/số)"); continue
        if not isinstance(t["deps"], list) or not all(isinstance(d, str) for d in t["deps"]):
            err.append(f"task {i}: deps phải là danh sách id"); continue
        for d in t["deps"]:
            if d == i: err.append(f"task {i} phụ thuộc chính nó")
            elif d not in tasks: err.append(f"task {i} phụ thuộc id không tồn tại '{d}'")
        if t["role"] not in roles: err.append(f"task {i}: vai trò '{t['role']}' không tồn tại (có: {', '.join(sorted(roles))})")
        ag = resolve_agent(t, rules, default_agent)
        if ag not in ADAPTERS: err.append(f"task {i}: agent '{ag}' (vai trò {t['role']}) không tồn tại (có: {', '.join(ADAPTERS)})")
        elif ag != "mock" and not shutil.which(ag): warn.append(f"task {i}: CLI `{ag}` không có trong PATH")
        sc = t.get("scope")
        if sc is not None and (not isinstance(sc, list) or not all(isinstance(x, str) for x in sc)):
            err.append(f"task {i}: scope phải là danh sách glob")
        elif sc is None and en.get("require_scope", True) and role_scope(rules, t["role"]) is None:
            err.append(f'task {i} [{t["role"]}] thiếu "scope" (danh sách glob file được sửa; ghi ["**"] nếu thật sự cần toàn quyền)')
        if not str(t.get("desc", "")).strip(): err.append(f"task {i}: thiếu desc")
    cyc = find_cycle(tasks) if not err else []
    if cyc: err.append("DAG có chu trình qua: " + ", ".join(cyc))
    if err: return err, warn
    anc = {}
    def ancestors(i):
        if i not in anc: anc[i] = set(tasks[i]["deps"]).union(*[ancestors(d) for d in tasks[i]["deps"]]) if tasks[i]["deps"] else set()
        return anc[i]
    ids = list(tasks)
    for x in range(len(ids)):
        for y in range(x + 1, len(ids)):
            a, b = ids[x], ids[y]
            if a in ancestors(b) or b in ancestors(a): continue
            sa, sb = tasks[a].get("scope"), tasks[b].get("scope")
            if sa and sb and scopes_overlap(sa, sb): warn.append(f"task {a} và {b} chạy song song nhưng scope chồng lấn: dễ xung đột merge, hãy thêm deps hoặc tách scope")
    for i, t in tasks.items():
        if t["role"] != "reviewer" and not t["done_when"].strip(): warn.append(f"task {i} [{t['role']}] không có done_when (không có tiêu chí kiểm chứng riêng)")
        if any(p in ("**", "*", "**/*") for p in (t.get("scope") or [])): warn.append(f"task {i} có scope quá rộng ({t.get('scope')}): task có nguy cơ quá lớn")
        if len(t["desc"].strip()) < 25: warn.append(f"task {i}: desc quá ngắn, worker không nhớ gì ngoài những gì bạn ghi")
        if role_doc(repo, t["role"]) is None: warn.append(f"thiếu hướng dẫn vai trò '{t['role']}' (ai-team/agents/roles/{t['role']}.md)")
    if len(tasks) > 8: warn.append(f"plan có {len(tasks)} task (>8): nên chia thành nhiều plan")
    return err, list(dict.fromkeys(warn))

def mermaid(tasks, status=None):
    out = ["graph TD"]
    for i, t in tasks.items():
        out.append(f'  {i}["{i} [{t["role"]}]<br/>{t["desc"][:40]}"]')
        for d in t["deps"]: out.append(f"  {d} --> {i}")
    for i, s in (status or {}).items():
        color = {"done": "#2e7d32", "failed": "#c62828", "blocked": "#ef6c00"}.get(s)
        if color: out.append(f"  style {i} fill:{color},color:#fff")
    return "\n".join(out)

# ---------- Trạng thái ----------
def pid_alive(pid):
    try: os.kill(int(pid), 0); return True
    except ProcessLookupError: return False
    except (PermissionError, ValueError, OSError): return True

def effective_state(s):
    """(state, ghi chú). Phát hiện tiến trình đã chết hoặc treo khi status.json vẫn ghi 'running'."""
    st = s.get("state") or ("running" if not s.get("finished") else "done")
    if not s.get("finished") and st == "running":
        if s.get("pid") and not pid_alive(s["pid"]): return "crashed", f"tiến trình (pid {s['pid']}) không còn chạy mà run chưa kết thúc"
        if time.time() - s.get("updated", time.time()) > 120: return "running", "NGHI TREO: không cập nhật > 120s"
    return st, ""

def render_report(run_dir):
    run_dir = Path(run_dir); e = html.escape
    s = json.loads((run_dir / "status.json").read_text(encoding="utf-8"))
    plan = json.loads((run_dir / "plan.json").read_text(encoding="utf-8")) if (run_dir / "plan.json").exists() else {"tasks": []}
    tasks = {t["id"]: {"role": "dev", "deps": [], "desc": "", **t} for t in plan["tasks"]}
    b = s.get("budget") or {}; st, note = effective_state(s)
    stmap = {i: t["status"] for i, t in s["tasks"].items()}
    show_cost = bool((b.get("cost") or 0) > 0)
    def agent_cell(t):
        ags = [t.get("agent", "")] + [f.get("to", "") for f in t.get("fallbacks", [])]
        return " → ".join(dict.fromkeys(a for a in ags if a))
    rows = "".join(f"<tr><td>{i}</td><td>{e(t['role'])}</td><td>{e(agent_cell(t))}</td><td class={t['status']}>{t['status']}</td><td>{t.get('attempts','')}</td>"
                   f"<td>{t.get('tokens', 0):,}</td><td>{t.get('duration_s', '')}</td>"
                   + (f"<td>{t.get('cost', 0):.2f}</td>" if show_cost else "")
                   + f"<td>{e('; '.join(t.get('violations', [])))}</td><td>{e(t.get('summary',''))}</td></tr>"
                   for i, t in s["tasks"].items())
    alerts = "".join(f"<li>{e(x['time'])} {e(x['message'])}</li>" for x in b.get("alerts", [])) or "<li>(không có cảnh báo)</li>"
    probs = "".join(f"<li>{e(x)}</li>" for x in s.get("final_problems", []))
    hits = s.get("quota_hits") or []
    blocked_hits = [h for h in hits if not h.get("fallback")]
    if blocked_hits:
        quota = (f"<p class=quota><b>⚠ HẾT QUOTA — báo Lead:</b> agent hết hạn mức: {e(', '.join(sorted({h['agent'] for h in blocked_hits})))}."
                 f" Đổi agent trong <code>role_agents</code>/task rồi chạy lại các task bị chặn.</p><ul>"
                 + "".join(f"<li>{e(h['task'])} → <code>{e(h['agent'])}</code>: {e(h['line'])}</li>" for h in hits) + "</ul>")
    elif hits:
        quota = ("<p><b>Quota:</b> có CLI hết hạn mức nhưng đã tự chuyển agent dự phòng:</p><ul>"
                 + "".join(f"<li>{e(h['task'])}: <code>{e(h['agent'])}</code> → <code>{e(h['fallback'])}</code>: {e(h['line'])}</li>" for h in hits) + "</ul>")
    else:
        quota = ""
    cap = f"/{b['max_tokens']:,} ({b['pct_used']}%)" if b.get("max_tokens") else ""
    cost_txt = (f" · Chi phí ước tính: {b.get('cost', 0):.2f} {e(b.get('cost_currency', 'USD'))}"
                + (" (một phần là ước lượng)" if b.get("cost_estimated") else "")) if show_cost else ""
    dur = f" · Thời gian: {s.get('elapsed_s', 0):.0f}s" if s.get("elapsed_s") is not None else ""
    (run_dir / "report.html").write_text(f"""<meta charset=utf-8><title>Orchestra</title>
<style>body{{font:15px system-ui;max-width:1000px;margin:2em auto}}td,th{{border:1px solid #ccc;padding:6px;vertical-align:top}}
table{{border-collapse:collapse;width:100%}}.done{{color:#2e7d32}}.failed{{color:#c62828}}.skipped{{color:#888}}.blocked{{color:#ef6c00}}
p.quota{{color:#c62828;border:1px solid #c62828;padding:8px}}</style>
<h2>{e(s['goal'])}</h2>{quota}<p><b>Kết quả:</b> {e(STATE_VI.get(st, st))} {e(note)}<br>Nhánh kết quả: <code>{e(str(s.get('branch') or '(không có)'))}</code></p>
{('<p><b>Vấn đề khi gộp/kiểm tra nhánh final:</b></p><ul>' + probs + '</ul>') if probs else ''}
<p><b>Token:</b> {b.get('used', 0):,}{cap}{'' if b.get('exact', True) else ' (một phần là ước lượng)'}{cost_txt}{dur}</p><ul>{alerts}</ul>
<pre class=mermaid>{mermaid(tasks, stmap)}</pre>
<table><tr><th>Task<th>Vai trò<th>Agent<th>Trạng thái<th>Số lần<th>Token<th>Giây{'<th>Chi phí' if show_cost else ''}<th>Vi phạm rule (lần cuối)<th>Tóm tắt</tr>{rows}</table>
<script type=module>import m from 'https://cdn.jsdelivr.net/npm/mermaid@10.9.1/dist/mermaid.esm.min.mjs';m.initialize({{startOnLoad:true}})</script>""", encoding="utf-8")

# ---------- Run ----------
class Runner:
    def __init__(self, plan, tasks, agent, workers, run_dir, repo, rules, base="HEAD", budget=None, keep=False):
        self.base, self.keep = base, keep
        self.budget = budget or Budget({}, run_dir)
        self.plan, self.tasks, self.agent, self.rules = plan, tasks, agent, rules
        self.workers, self.dir, self.repo = workers, run_dir, repo
        self.status = {i: "pending" for i in tasks}; self.info = {}
        self.lock = threading.RLock(); self.glock = threading.Lock()   # glock: tuần tự hóa thao tác git worktree/branch
        self.tag = run_dir.name; self.max_retries = plan.get("max_retries", 2)
        self.final = None; self.final_problems = []; self.final_verify_failed = False
        self.finished = False; self.crashed = None; self.pid = os.getpid(); self.started = time.time()
        self.quota_rx = compile_quota(rules); self.quota_hits = []   # CLI báo hết quota → chặn task, báo Lead
        self.t0 = {}                                                  # thời điểm bắt đầu từng task (đo duration)

    def branch(self, i): return f"orch/{self.tag}/{i}"
    def wt(self, i): return self.dir / "wt" / i

    def fallback_candidates(self, t):
        fb = self.rules.get("fallback") or {}
        if fb.get("enabled") is False: return []
        ags = fb.get("agents")
        if isinstance(ags, dict): ags = ags.get(t["role"]) or []
        return [a for a in (ags or []) if a in ADAPTERS]

    def next_fallback(self, t, tried):
        """Agent dự phòng kế tiếp khi CLI hiện tại hết quota (bỏ qua agent đã thử)."""
        return next((a for a in self.fallback_candidates(t) if a not in tried), None)

    def prompt(self, t, feedback=""):
        deps = "\n".join(f"- {d}: {self.info[d]['summary']}" for d in t["deps"] if d in self.info) or "(không có)"
        rf = role_doc(self.repo, t["role"])
        role_doc_txt = f"=== HƯỚNG DẪN VAI TRÒ {t['role']} ===\n{rf.read_text(encoding='utf-8').strip()}\n\n" if rf else ""
        p = (f"=== LUẬT BẮT BUỘC (vi phạm thì kết quả bị loại, không được merge) ===\n{rules_text(self.rules, t)}\n\n{role_doc_txt}"
             f"Mục tiêu chung: {self.plan['goal']}\n"
             f"Vai trò của bạn: {t['role']}. Nhiệm vụ: {t['desc']}\n"
             f"Kết quả các task trước đã được merge sẵn vào thư mục này:\n{deps}\n")
        if t["done_when"]: p += f"Tiêu chí hoàn thành (lệnh này phải thoát mã 0): {t['done_when']}\n"
        if feedback: p += f"\nLần trước thất bại, chi tiết:\n{feedback[-1500:]}\nHãy sửa.\n"
        return p

    def bootstrap(self, w):
        for cmd in get_bootstrap(self.rules):
            code, out = sh(cmd, cwd=w, shell=True, timeout=1800)
            if code: raise RuntimeError(f"bootstrap `{cmd}` thất bại:\n{out[-800:]}")
        # Bootstrap có thể sửa file (vd Yarn tự chuẩn hoá package.json). Đó là hạ tầng, không phải
        # việc của agent: commit baseline để check_rules chỉ thấy thay đổi do agent tạo.
        if sh(["git", "status", "--porcelain"], cwd=w)[1].strip():
            sh(["git", "add", "-A"], cwd=w)
            code, out = sh(["git", "commit", "-qm", "orchestra: bootstrap", "--no-verify"], cwd=w)
            if code: raise RuntimeError(f"không commit được thay đổi của bootstrap:\n{out[-400:]}")

    def prepare(self, t):
        i = t["id"]; w = self.wt(i)
        with self.glock:
            code, out = sh(["git", "worktree", "add", "-b", self.branch(i), str(w), self.base], cwd=self.repo)
        if code: raise RuntimeError("worktree: " + out)
        for d in t["deps"]:
            code, out = sh(["git", "merge", "--no-edit", self.branch(d)], cwd=w)
            if code: raise RuntimeError(f"merge {d} xung đột:\n{out}")
        self.bootstrap(w)
        return w

    def rm_worktree(self, w):
        with self.glock:
            sh(["git", "worktree", "remove", "--force", str(w)], cwd=self.repo)
            if Path(w).exists(): shutil.rmtree(w, ignore_errors=True)
            sh(["git", "worktree", "prune"], cwd=self.repo)

    def dispose(self, i, st, viol):
        """Dọn worktree (~300MB mỗi task với node_modules). done: nhánh đã có commit. failed/blocked: lưu WIP vào nhánh (nếu không vi phạm rule) rồi dọn."""
        w = self.wt(i)
        if self.keep or not w.exists(): return
        if st in ("failed", "blocked") and not viol:
            sh(["git", "add", "-A"], cwd=w)
            n = len([f for f in sh(["git", "diff", "--cached", "--name-only"], cwd=w)[1].splitlines() if f])
            if 0 < n <= 500: sh(["git", "commit", "-qm", f"orchestra: WIP {i} ({st})", "--no-verify"], cwd=w)
        self.rm_worktree(w)

    def execute(self, t):
        i = t["id"]
        with self.lock: self.t0[i] = time.time()
        try: st = self._execute(t)
        except Exception as e:  # mọi lỗi bất ngờ biến thành task failed, không làm sập cả run
            (self.dir / f"log-{i}.txt").open("a", encoding="utf-8").write("\n" + traceback.format_exc())
            st = self.finish(i, "failed", 0, f"lỗi nội bộ: {type(e).__name__}: {e}")
        try: self.dispose(i, st, self.info.get(i, {}).get("violations"))
        except Exception as e: print(f"[WARN] dọn worktree {i} lỗi: {e}", flush=True)
        return st

    def record_quota(self, i, agent, line, attempt, fallback=None):
        """CLI hết quota/hạn mức: không retry cùng agent, ghi lại để `status` báo Lead."""
        rec = {"task": i, "agent": agent, "attempt": attempt, "line": line, "time": time.strftime("%H:%M:%S")}
        if fallback: rec["fallback"] = fallback
        with self.lock: self.quota_hits.append(rec)
        print(f"[QUOTA] ⚠ {i}: `{agent}` hết quota — {line[:120]}" + (f" → chuyển agent dự phòng `{fallback}`" if fallback else ""), flush=True)
        if not fallback:
            print(f"        BÁO LEAD: đổi agent cho task/vai trò này (`role_agents` trong orchestra.rules.json "
                  f"hoặc \"agent\" trong task), nạp thêm quota/đăng nhập lại rồi chạy lại task {i}.", flush=True)
        with open(self.dir / "quota.log", "a", encoding="utf-8") as f:
            f.write(f"{rec['time']} {i} agent={agent} attempt={attempt} {line}"
                    + (f" fallback={fallback}\n" if fallback else "\n"))
        return rec

    def _execute(self, t):
        i = t["id"]; log = []; feedback = ""; viol = []
        agent = resolve_agent(t, self.rules, self.agent)
        self.info.setdefault(i, {})["agent"] = agent
        self.budget.poll_quota()
        if self.budget.over(): return self.finish(i, "skipped", 0, "bỏ qua: hết ngân sách token")
        try: w = self.prepare(t)
        except Exception as e: return self.finish(i, "failed", 0, str(e))
        must = self.rules.get("enforce", {}).get("must_pass", [])
        tried, n_fb = {agent}, len(self.fallback_candidates(t))
        for attempt in range(1, self.max_retries + 2 + n_fb):
            if attempt > 1 and (self.budget.task_over(i, t.get("max_tokens")) or self.budget.over()):
                (self.dir / f"log-{i}.txt").write_text("\n".join(log), encoding="utf-8")
                return self.finish(i, "failed", attempt - 1, "dừng retry vì vượt ngân sách token. Lỗi lần trước: " + feedback.strip()[-120:], viol)
            pr = self.prompt(t, feedback)
            argv = sandbox_argv(self.rules, ADAPTERS[agent](pr, i, self.rules, role=t["role"]))
            try: code, out = sh(argv, cwd=w, timeout=t.get("timeout", 1800), env=worker_env(self.rules))
            except subprocess.TimeoutExpired: code, out = 124, "timeout"
            except FileNotFoundError: return self.finish(i, "failed", attempt, f"không tìm thấy CLI: {argv[0]}")
            if agent == "copilot": text, tok, exact = copilot_text(out), (len(pr) + len(out)) // 4, False
            else: text, tok, exact = parse_result(out, pr, self.rules.get("budget", {}).get("count_cache_read", False))
            inp, outp = usage_split(out)
            self.budget.add(i, tok, exact, inp, outp); self.budget.poll_quota()
            log.append(f"--- attempt {attempt} agent={agent} exit={code} tokens={tok}{'' if exact else ' (ước lượng)'}\n{out}")
            if code != 0 and self.quota_rx.search(out or ""):
                # Hết quota/hạn mức: không thử lại cùng agent. Có agent dự phòng thì chuyển tiếp, không thì chặn & báo Lead.
                line = quota_line(self.quota_rx, out)
                nxt = self.next_fallback(t, tried)
                q = self.record_quota(i, agent, line, attempt, fallback=nxt)
                if nxt:
                    with self.lock:
                        self.info.setdefault(i, {}).setdefault("fallbacks", []).append(
                            {"from": agent, "to": nxt, "attempt": attempt, "time": q["time"], "line": line[:160]})
                    log.append(f"--- hết quota với `{agent}`, chuyển agent dự phòng `{nxt}`")
                    tried.add(nxt); agent = nxt; self.info[i]["agent"] = agent
                    continue
                (self.dir / f"log-{i}.txt").write_text("\n".join(log), encoding="utf-8")
                return self.finish(i, "blocked", attempt, f"HẾT QUOTA ({agent}): {q['line']}",
                                   quota={"agent": agent, "line": q["line"]})
            out = concise(out) if agent in ("opencode", "kiro-cli") else text
            last = (out.strip().splitlines() or [""])[-1].strip()
            if code == 0 and last.startswith("BLOCKED:"):
                (self.dir / f"log-{i}.txt").write_text("\n".join(log), encoding="utf-8")
                return self.finish(i, "blocked", attempt, last[8:].strip())
            ok, viol, files = code == 0, [], []
            if ok:  # 1) rule cưỡng chế trên diff
                viol, files = check_rules(self.rules, t, w)
                if not files and t["role"] != "reviewer" and not t.get("allow_empty"):
                    viol = viol + ["agent không tạo thay đổi nào (nếu cố ý, ghi \"allow_empty\": true trong task)"]
                if viol:
                    ok = False; out = "VI PHẠM RULE:\n- " + "\n- ".join(viol) + "\nHãy hoàn tác phần vi phạm, chỉ làm trong phạm vi cho phép."
                    log.append("--- " + out)
            if ok:  # 2) done_when của task, 3) must_pass toàn cục (chỉ khi có thay đổi để kiểm)
                for cmd in ([t["done_when"]] if t["done_when"] else []) + (must if files else []):
                    vc, vout = sh(cmd, cwd=w, shell=True, timeout=900)
                    log.append(f"--- verify `{cmd}` exit={vc}\n{vout}")
                    if vc: ok, out = False, f"`{cmd}` thất bại:\n{vout}"; break
            if ok:
                sh(["git", "commit", "-qm", f"orchestra: {i}", "--allow-empty"], cwd=w)
                (self.dir / f"log-{i}.txt").write_text("\n".join(log), encoding="utf-8")
                return self.finish(i, "done", attempt, final_line(out))
            feedback = out
        (self.dir / f"log-{i}.txt").write_text("\n".join(log), encoding="utf-8")
        return self.finish(i, "failed", attempt, fail_summary(feedback, viol), viol)

    def finish(self, i, st, attempts, summary, viol=None, quota=None):
        with self.lock:
            self.status[i] = st; prev = self.info.get(i, {})
            t0 = self.t0.get(i)
            self.info[i] = {**prev, "attempts": attempts, "summary": summary, "violations": viol or [], "tokens": self.budget.per_task.get(i, 0),
                            "duration_s": round(time.time() - t0, 1) if t0 else 0.0,
                            "started_at": time.strftime("%H:%M:%S", time.localtime(t0)) if t0 else None}
            if self.budget.cost_per_task.get(i): self.info[i]["cost"] = round(self.budget.cost_per_task[i], 4)
            if quota: self.info[i]["quota"] = quota
        print(f"[{ {'done': 'OK ', 'blocked': 'BLK', 'skipped': 'SKP'}.get(st, 'ERR') }] {i} ({attempts} lần, {self.info[i]['duration_s']}s) {summary[:80]}", flush=True)
        self.write_status()
        return st

    def compute_state(self):
        if self.crashed: return "crashed"
        if not self.finished: return "running"
        done = sum(s == "done" for s in self.status.values())
        if done == 0 or self.final_verify_failed: return "failed"
        return "done" if done == len(self.status) and not self.final_problems else "partial"

    def write_status(self):
        """status.json: kênh để lead (hoặc người) theo dõi tiến độ. `finished` chỉ nghĩa là tiến trình đã dừng; kết quả nằm ở `state`."""
        with self.lock:
            data = {"goal": self.plan["goal"], "run": self.tag, "finished": self.finished, "state": self.compute_state(), "crashed": self.crashed,
                    "pid": self.pid, "started": self.started, "updated": time.time(), "elapsed_s": round(time.time() - self.started, 1),
                    "base": self.base, "branch": self.final,
                    "final_problems": self.final_problems, "budget": self.budget.snapshot(), "quota_hits": list(self.quota_hits),
                    "tasks": {i: {"status": self.status[i], "role": t["role"], "log": str(self.dir / f"log-{i}.txt"), **self.info.get(i, {})}
                              for i, t in self.tasks.items()}}
            if self.finished: data["finished_at"] = data["updated"]
            tmp = self.dir / "status.json.tmp"; tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.dir / "status.json")

    def run(self):
        running, last_hb = {}, time.time()
        with cf.ThreadPoolExecutor(self.workers) as ex:
            while True:
                with self.lock:
                    for i, t in self.tasks.items():
                        if self.status[i] != "pending": continue
                        if any(self.status[d] in ("failed", "skipped", "blocked") for d in t["deps"]):
                            bad = [d for d in t["deps"] if self.status[d] in ("failed", "skipped", "blocked")]
                            qd = [d for d in bad if self.info.get(d, {}).get("quota")]
                            summ = (f"bỏ qua: phụ thuộc {', '.join(qd)} bị hết quota — báo Lead đổi agent"
                                    if qd else "bỏ qua do task phụ thuộc lỗi hoặc bị chặn")
                            self.status[i] = "skipped"
                            self.info[i] = {"attempts": 0, "agent": resolve_agent(t, self.rules, self.agent),
                                            "summary": summ, "violations": [], "tokens": 0}
                            self.write_status()
                        elif all(self.status[d] == "done" for d in t["deps"]) and len(running) < self.workers:
                            self.status[i] = "running"; running[i] = ex.submit(self.execute, t)
                            print(f"[RUN] {i}: {t['desc'][:60]}", flush=True); self.write_status()
                for i in [k for k, f in running.items() if f.done()]: running.pop(i).result()
                if not running and all(s in ("done", "failed", "skipped", "blocked") for s in self.status.values()): break
                if time.time() - last_hb > 10: self.write_status(); last_hb = time.time()   # heartbeat
                time.sleep(0.3)
        return self.integrate()

    def integrate(self):
        """Gộp các task done vào nhánh final theo thứ tự topo. Xung đột => task đó bị đánh failed. Sau đó chạy bootstrap + must_pass trên final."""
        done = [i for i in topo_order(self.tasks) if self.status[i] == "done"]
        if not done: return None
        w = self.dir / "wt" / "_final"; br = f"orch/{self.tag}/final"
        with self.glock:
            code, out = sh(["git", "worktree", "add", "-b", br, str(w), self.base], cwd=self.repo)
        if code: self.final_problems.append("không tạo được worktree final: " + out.strip()[-200:]); return None
        merged = []
        for i in done:
            code, out = sh(["git", "merge", "--no-edit", self.branch(i)], cwd=w)
            if code:
                files = sh(["git", "diff", "--name-only", "--diff-filter=U"], cwd=w)[1].split()
                sh(["git", "merge", "--abort"], cwd=w)
                msg = f"merge vào final xung đột ở: {', '.join(files) or '(không rõ file)'}"
                self.final_problems.append(f"task {i}: {msg}")
                self.finish(i, "failed", self.info[i]["attempts"], msg, self.info[i].get("violations"))
            else: merged.append(i)
        if merged and self.rules.get("enforce", {}).get("verify_final", True):
            vlog = []
            try:
                self.bootstrap(w)
                for cmd in self.rules.get("enforce", {}).get("must_pass", []):
                    vc, vout = sh(cmd, cwd=w, shell=True, timeout=900)
                    vlog.append(f"--- final verify `{cmd}` exit={vc}\n{vout}")
                    if vc: self.final_verify_failed = True; self.final_problems.append(f"nhánh final không qua must_pass `{cmd}`"); break
            except RuntimeError as e:
                self.final_verify_failed = True; self.final_problems.append(f"bootstrap trên nhánh final thất bại: {str(e)[:200]}")
            (self.dir / "log-_final.txt").write_text("\n".join(vlog), encoding="utf-8")
        if not self.keep: self.rm_worktree(w)
        return br if merged else None

    def cleanup_all(self):
        if self.keep: return
        base = self.dir / "wt"
        if base.exists():
            for p in list(base.iterdir()): self.rm_worktree(p)
            try: base.rmdir()
            except OSError: pass

    def report(self): render_report(self.dir)

# ---------- Lệnh ----------
PLAN_PROMPT = """Bạn là orchestrator. Phân rã mục tiêu sau thành DAG các task cho agent con.
Mục tiêu: {goal}
Quy tắc phân rã: task độc lập thì deps rỗng để chạy song song; mỗi task nhỏ; các task chạy song song KHÔNG được có scope chồng nhau;
mỗi task phải có "scope" (danh sách glob file được phép sửa); done_when là lệnh shell kiểm chứng được, để "" nếu không có.
Luật agent con phải tuân thủ (scope của bạn không được mâu thuẫn): {rules}
CHỈ trả về JSON thuần, không markdown, theo dạng:
{{"goal": "...", "max_retries": 2, "tasks": [{{"id":"t1","role":"dev|tester|reviewer","desc":"...","deps":[],"scope":["lib/login/**"],"done_when":"..."}}]}}"""

# ---------- install: đưa tool vào một repo khác ----------
AGENT_PREF = ["copilot", "opencode", "kiro-cli", "claude", "codex", "gemini"]

def pick_role_agents():
    """Chọn CLI có trong PATH cho 3 vai trò; máy chỉ có 1 CLI thì cả 3 dùng CLI đó."""
    have = [c for c in AGENT_PREF if shutil.which(c)]
    if not have: return dict(DEFAULT_RULES["role_agents"]), []
    return {"dev": have[0], "tester": have[1 % len(have)], "reviewer": have[2 % len(have)]}, have

def detect_rules(repo):
    """Sinh rules theo stack của repo: bootstrap + must_pass + forbidden_paths + role_agents."""
    repo = Path(repo); rules = copy.deepcopy(DEFAULT_RULES); en = rules["enforce"]
    boot, must, extra, stack = "", [], [], "unknown"
    pkg = repo / "package.json"
    if pkg.exists():
        stack = "node"
        try: data = json.loads(pkg.read_text(encoding="utf-8")); scripts = data.get("scripts") or {}
        except Exception: data, scripts = {}, {}
        if (repo / "pnpm-lock.yaml").exists():
            boot = "pnpm install --frozen-lockfile"
            must = [f"pnpm {s}" if s == "test" else f"pnpm run {s}" for s in ("typecheck", "lint", "test") if s in scripts]
        elif (repo / "yarn.lock").exists() or (repo / ".yarnrc.yml").exists():
            boot = "yarn install --immutable"
            must = [f"yarn {s}" for s in ("typecheck", "lint", "test") if s in scripts]
        else:
            boot = "npm ci" if (repo / "package-lock.json").exists() else "npm install"
            must = [f"npm run {s}" if s != "test" else "npm test" for s in ("typecheck", "lint", "test") if s in scripts]
        extra = ["package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", ".yarnrc.yml", ".pnp.*",
                 "node_modules/**", "dist/**", "build/**", "coverage/**", ".next/**", ".turbo/**"]
        deps = {**(data.get("dependencies") or {}), **(data.get("devDependencies") or {})}
        if "react-native" in deps or (repo / "android").is_dir() or ((repo / "ios").is_dir() and (repo / "ios" / "Podfile").exists()):
            stack = "react-native"
            extra += ["android/**", "ios/**", "Gemfile", "ios/Pods/**", "*.keystore", "*.jks", "key.properties",
                      "google-services.json", "GoogleService-Info.plist"]
    elif (repo / "pubspec.yaml").exists():
        stack = "flutter"; boot = "flutter pub get"; must = ["flutter analyze", "flutter test"]
        extra = ["pubspec.lock", ".dart_tool/**", "build/**"]
    elif any((repo / f).exists() for f in ("pyproject.toml", "requirements.txt", "setup.py")):
        stack = "python"
        blob = ""
        for f in ("pyproject.toml", "requirements.txt", "setup.cfg", "tox.ini"):
            if (repo / f).exists(): blob += (repo / f).read_text(encoding="utf-8", errors="ignore")
        if (repo / "uv.lock").exists(): boot = "uv sync"
        elif (repo / "poetry.lock").exists(): boot = "poetry install"
        elif (repo / "requirements.txt").exists(): boot = "python3 -m pip install -r requirements.txt"
        else: boot = "python3 -m pip install -e ."
        if any((repo / p).exists() for p in ("tests", "test")) or "pytest" in blob.lower(): must = ["python3 -m pytest"]
        extra = ["__pycache__/**", "*.pyc", ".venv/**", "venv/**", "poetry.lock", "uv.lock", "Pipfile.lock", "dist/**", "build/**"]
    elif (repo / "go.mod").exists():
        stack = "go"; boot = "go mod download"; must = ["go vet ./...", "go test ./..."]
        extra = ["go.sum", "vendor/**"]
    en["bootstrap"], en["must_pass"] = boot, must
    en["forbidden_paths"] = list(dict.fromkeys(en["forbidden_paths"] + extra))
    agents, have = pick_role_agents(); rules["role_agents"] = agents
    return rules, {"stack": stack, "agents": have}

def ensure_exclude(repo):
    ex = Path(sh(["git", "rev-parse", "--git-path", "info/exclude"], cwd=repo)[1].strip())
    ex = ex if ex.is_absolute() else repo / ex
    txt = ex.read_text(encoding="utf-8") if ex.exists() else ""
    if ".orchestra" not in txt.split():
        ex.parent.mkdir(parents=True, exist_ok=True)
        with ex.open("a", encoding="utf-8") as f: f.write("\n.orchestra\n")

def write_agents_md(repo, rules):
    p = Path(repo) / "AGENTS.md"
    if p.exists(): return False
    boot = get_bootstrap(rules); must = rules.get("enforce", {}).get("must_pass") or []
    rows = "\n".join(f"| `{c}` |" for c in must) or "| (chưa cấu hình) |"
    p.write_text(f"""# AGENTS.md

## Stack
- {Path(repo).name}

## Lệnh hay dùng
| Mục đích | Lệnh |
|---|---|
| Cài dependency | `{' & '.join(boot) or '(chưa cấu hình)'}` |
| Kiểm tra | {rows.strip() or '`(chưa cấu hình)`'} |

## Vùng cấm sửa
- `ai-team/**`, `orchestra.rules.json`, `.agents/**`, `.orchestra/**`
- lockfile, `.env*`, file khoá/chứng chỉ

## Quy ước
- Mọi thay đổi đi qua plan của orchestra; không sửa file bằng tay ngoài luồng task.
- Không xoá/nới assertion có sẵn; sửa code cho pass thay vì tắt kiểm tra.
""", encoding="utf-8")
    return True

def cmd_install(a):
    repo = Path(a.repo).resolve()
    if sh(["git", "rev-parse", "--git-dir"], cwd=repo)[0]:
        sys.exit(f"{repo} không phải git repo — chạy `git init` trước")
    rules, meta = detect_rules(repo)
    rp = repo / "orchestra.rules.json"
    if rp.exists() and not a.force:
        print(f"Đã có {rp} — giữ nguyên (dùng --force để ghi đè).")
        rules = load_rules(rp, repo)
    else:
        rp.write_text(json.dumps(rules, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Đã tạo {rp}")
    ensure_exclude(repo)
    if a.agents_md and write_agents_md(repo, rules): print(f"Đã tạo {repo/'AGENTS.md'}")
    ag = rules.get("role_agents") or {}
    print(f"Stack: {meta['stack']}")
    print("CLI có trong PATH: " + (", ".join(meta["agents"]) or "(không có — cài ít nhất copilot)"))
    print("role_agents: " + ", ".join(f"{r} → {c}" for r, c in ag.items()))
    print("bootstrap: " + (" & ".join(get_bootstrap(rules)) or "(chưa cấu hình)"))
    print("must_pass: " + (", ".join(rules.get("enforce", {}).get("must_pass") or []) or "(chưa cấu hình)"))
    if not (rules.get("enforce", {}).get("must_pass")):
        print("⚠ Chưa phát hiện lệnh kiểm tra — điền enforce.must_pass trong orchestra.rules.json trước khi chạy.")
    tool_rel = "ai-team"
    try: tool_rel = TOOL_DIR.relative_to(repo).as_posix()
    except ValueError: pass
    print(f"\nBước tiếp:\n  1. Xem lại {rp.name} (must_pass, forbidden_paths, role_agents)"
          f"\n  2. git add {tool_rel} orchestra.rules.json AGENTS.md lead.sh && git commit -m 'chore: add ai-team'"
          f"\n  3. ./{tool_rel}/lead.sh \"yêu cầu\"   (hoặc ./lead.sh nếu đã symlink)")

def cmd_init_rules(a):
    p = Path(a.output)
    if p.exists(): sys.exit(f"{p} đã tồn tại, không ghi đè")
    p.write_text(json.dumps(DEFAULT_RULES, ensure_ascii=False, indent=2), encoding="utf-8"); print(f"Đã tạo {p}. Sửa cho khớp dự án rồi commit vào repo.")

def cmd_plan(a):
    rules = load_rules(a.rules, Path(".").resolve())
    p = PLAN_PROMPT.format(goal=a.goal, rules=" | ".join(rules.get("global", [])))
    code, out = sh(ADAPTERS[a.planner](p, "plan", {}, role="reviewer"))
    if code != 0 and compile_quota(rules).search(out or ""):
        sys.exit(f"planner `{a.planner}` HẾT QUOTA: {quota_line(compile_quota(rules), out)}\n"
                 f"BÁO LEAD: dùng `--planner` khác còn quota, hoặc nạp thêm quota/đăng nhập lại rồi chạy lại.")
    out = copilot_text(out) if a.planner == "copilot" else parse_result(out, p, False)[0]
    m = re.search(r"\{.*\}", out, re.S)
    if code or not m: sys.exit("planner không trả JSON hợp lệ:\n" + out[-800:])
    Path(a.output).write_text(json.dumps(json.loads(m.group(0)), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Đã ghi {a.output}. Chạy `check {a.output} --strict` trước khi run.")

def _check_common(a, strict=False):
    plan, tasks = load_plan(a.plan); repo = Path(a.repo).resolve()
    rules = load_rules(a.rules, repo)
    err, warn = validate_plan(plan, tasks, rules, a.agent, repo)
    return plan, tasks, repo, rules, err, warn

def cmd_graph(a):
    plan, tasks, repo, rules, err, warn = _check_common(a)
    if err: sys.exit("plan lỗi:\n" + "\n".join(f"  - {e}" for e in err))
    print(mermaid(tasks))

def cmd_check(a):
    plan, tasks, repo, rules, err, warn = _check_common(a)
    for e in err: print(f"[LỖI] {e}")
    for w in warn + rule_warnings(rules, repo): print(f"[CẢNH BÁO] {w}")
    bad = bool(err) or (a.strict and bool(warn))
    print(f"Plan {'KHÔNG đạt' if bad else 'đạt'}{' (strict)' if a.strict else ''}: {len(tasks)} task, {len(err)} lỗi, {len(warn)} cảnh báo.")
    sys.exit(1 if bad else 0)

# ---------- Khoá repo (một run một lúc) + chạy ----------
def _lock_path(repo): return Path(repo) / ".orchestra" / "lock"

def _lock_owner(repo):
    try: d = json.loads(_lock_path(repo).read_text(encoding="utf-8"))
    except Exception: return None
    return d if isinstance(d, dict) and d.get("pid") and pid_alive(d["pid"]) and d.get("pid") != os.getpid() else None

def _lock_check(repo):
    cur = _lock_owner(repo)
    if cur:
        sys.exit(f"repo đang có run {cur.get('run')} (pid {cur['pid']}) — đợi xong hoặc dùng `status` trước khi chạy lần khác")
    return cur

def _lock_acquire(repo, tag):
    (Path(repo) / ".orchestra").mkdir(exist_ok=True)
    p = _lock_path(repo); p.write_text(json.dumps({"pid": os.getpid(), "run": tag, "started": time.time()}), encoding="utf-8")
    return p

def _lock_release(p, tag):
    try:
        d = json.loads(Path(p).read_text(encoding="utf-8"))
        if d.get("run") == tag and d.get("pid") == os.getpid(): Path(p).unlink()
    except Exception: pass

def _new_run_dir(repo):
    stamp = time.strftime("%Y%m%d-%H%M%S"); run_dir = Path(repo) / ".orchestra" / stamp; n = 1
    while run_dir.exists(): n += 1; run_dir = Path(repo) / ".orchestra" / f"{stamp}-{n}"
    run_dir.mkdir(parents=True)
    return run_dir

def _sanitize_exclude(repo):
    ex = Path(sh(["git", "rev-parse", "--git-path", "info/exclude"], cwd=repo)[1].strip())
    ex = ex if ex.is_absolute() else Path(repo) / ex
    if ".orchestra" not in (ex.read_text(encoding="utf-8") if ex.exists() else ""):
        ex.parent.mkdir(parents=True, exist_ok=True); ex.open("a", encoding="utf-8").write("\n.orchestra\n")

def _run_runner(run_dir, plan, tasks, rules, agent, workers, repo, base, keep):
    """Ghi rules/plan, chạy Runner tới hết, in báo cáo và exit theo kết quả."""
    (run_dir / "rules.json").write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")  # lưu lại để audit
    (run_dir / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    bud = Budget(rules.get("budget", {}), run_dir)
    r = Runner(plan, tasks, agent, workers, run_dir, repo, rules, base, bud, keep)
    t0 = time.time()
    try:
        r.write_status(); r.final = r.run()
    except BaseException as e:   # crash/Ctrl-C: ghi trạng thái để `status` không treo ở "đang chạy"
        r.crashed = f"{type(e).__name__}: {e}"; r.finished = True
        try: r.cleanup_all()
        finally: r.write_status(); r.report()
        raise
    r.cleanup_all(); r.finished = True; r.write_status(); r.report()
    st = r.compute_state(); ok = sum(s == "done" for s in r.status.values())
    nv = sum(1 for x in r.info.values() if x.get("violations")); nb = sum(s == "blocked" for s in r.status.values())
    print(f"\nKết quả: {STATE_VI[st]} - {ok}/{len(tasks)} task trong {time.time()-t0:.0f}s, {nv} task vi phạm rule, {nb} task BLOCKED. Nhánh: {r.final}\nBáo cáo: {run_dir/'report.html'}")
    for p_ in r.final_problems: print(f"  ⚠ {p_}")
    blocked_q = [q for q in r.quota_hits if not q.get("fallback")]
    if blocked_q:
        ags = ", ".join(sorted({q["agent"] for q in blocked_q}))
        print(f"\n⚠ HẾT QUOTA — BÁO LEAD: {len(blocked_q)} task không chạy được vì agent hết hạn mức ({ags})")
        for q in r.quota_hits: print(f"  - {q['task']} [{q['agent']}]"
                                    + (f" → dự phòng `{q['fallback']}`" if q.get("fallback") else "") + f": {q['line'][:160]}")
        print(f"  → Lead: đổi `role_agents` (hoặc ghi \"agent\" trong task) sang CLI còn quota, hoặc nạp thêm quota/"
              f"đăng nhập lại; rồi `resume {run_dir.name}` (hoặc chạy lại plan với --base {r.final or r.base}).")
    elif r.quota_hits:
        print(f"\nℹ {len(r.quota_hits)} lần CLI hết quota đã được agent dự phòng xử lý tiếp.")
    sn = bud.snapshot(); print("Token: " + f"{sn['used']:,}" + (f"/{sn['max_tokens']:,} ({sn['pct_used']}%)" if sn["max_tokens"] else "") + ("" if sn["exact"] else " (một phần là ước lượng)")
                               + (f" · chi phí ~{sn['cost']:.2f} {sn['cost_currency']}" if sn.get("cost") else ""))
    sys.exit(0 if st == "done" else 1)

def cmd_run(a):
    plan, tasks, repo, rules, err, warn = _check_common(a)
    if sh(["git", "rev-parse", "--git-dir"], cwd=repo)[0]: sys.exit(f"{repo} không phải git repo")
    if a.budget_total: rules["budget"]["max_tokens"] = a.budget_total
    if a.per_task_max: rules["budget"]["max_tokens_per_task"] = a.per_task_max
    for w_ in warn + rule_warnings(rules, repo): print(f"[rules] ⚠ {w_}")
    if err: sys.exit("plan lỗi, không chạy:\n" + "\n".join(f"  - {e}" for e in err))
    if sh(["git", "rev-parse", "--verify", "-q", a.base + "^{commit}"], cwd=repo)[0]: sys.exit(f"--base không hợp lệ: {a.base}")
    _sanitize_exclude(repo)
    if sh(["git", "status", "--porcelain"], cwd=repo)[1].strip(): sys.exit("repo còn thay đổi chưa commit, hãy commit trước")
    if a.detach:  # chạy nền để agent gọi lệnh không bị timeout; theo dõi bằng `status`
        (repo / ".orchestra").mkdir(exist_ok=True)
        log = open(repo / ".orchestra" / "last.log", "w")
        subprocess.Popen([sys.executable, str(Path(__file__).resolve())] + [x for x in sys.argv[1:] if x != "--detach"],
                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        rel = Path(os.path.relpath(TOOL_DIR, repo)).as_posix()
        print(f"Đã chạy nền. Theo dõi: {rel}/orchestra.py status --wait 60   (log: .orchestra/last.log)"); return
    _lock_check(repo)
    base_sha = sh(["git", "rev-parse", "--verify", a.base + "^{commit}"], cwd=repo)[1].strip()
    run_dir = _new_run_dir(repo)
    lp = _lock_acquire(repo, run_dir.name)
    try: _run_runner(run_dir, plan, tasks, rules, a.agent, a.workers, repo, base_sha, a.keep_worktrees)
    finally: _lock_release(lp, run_dir.name)

def _seed_base(repo, old_tag, done_ids, base, run_dir, tasks):
    """Gộp các nhánh done của run cũ (khi chưa có nhánh final) thành base mới. Trả về (base_mới, done_cần_chạy_lại)."""
    w = run_dir / "wt" / "_seed"; branch = f"orch/{run_dir.name}/seed"
    code, out = sh(["git", "worktree", "add", "-b", branch, str(w), base], cwd=repo)
    if code: return base, list(done_ids)
    ok = []
    for i in done_ids:
        br = f"orch/{old_tag}/{i}"
        if sh(["git", "rev-parse", "--verify", "-q", br], cwd=repo)[0]: continue
        c2, _ = sh(["git", "merge", "--no-edit", br], cwd=w)
        if c2:
            sh(["git", "merge", "--abort"], cwd=w)
            print(f"[resume] không gộp được {br} (task {i}), sẽ chạy lại")
            continue
        ok.append(i)
    sh(["git", "worktree", "remove", "--force", str(w)], cwd=repo)
    if w.exists(): shutil.rmtree(w, ignore_errors=True)
    sh(["git", "worktree", "prune"], cwd=repo)
    if not ok: return base, list(done_ids)
    return branch, [i for i in done_ids if i not in ok]

def cmd_resume(a):
    repo = Path(a.repo).resolve()
    if sh(["git", "rev-parse", "--git-dir"], cwd=repo)[0]: sys.exit(f"{repo} không phải git repo")
    _lock_check(repo)
    runs = [d for d in _runs(repo) if (d / "status.json").exists() and (d / "plan.json").exists()]
    if a.run: runs = [d for d in runs if d.name == a.run]
    else:
        runs = [d for d in runs if effective_state(json.loads((d / "status.json").read_text(encoding="utf-8")))[0] != "done"]
    if not runs: sys.exit("không có run nào cần resume" + (f" (tên {a.run})" if a.run else ""))
    old = runs[-1]; s = json.loads((old / "status.json").read_text(encoding="utf-8"))
    st, note = effective_state(s)
    if not s.get("finished") and st == "running":
        sys.exit(f"run {old.name} vẫn đang chạy (pid {s.get('pid')}) — chờ xong rồi hãy resume ({note})" if note else f"run {old.name} vẫn đang chạy")
    rules = load_rules(a.rules, repo)
    for w_ in rule_warnings(rules, repo): print(f"[rules] ⚠ {w_}")
    plan_old = json.loads((old / "plan.json").read_text(encoding="utf-8"))
    tasks_old = {t["id"]: t for t in plan_old["tasks"]}
    s_tasks = s.get("tasks") or {}
    done_ids = [i for i in topo_order(tasks_old) if s_tasks.get(i, {}).get("status") == "done"]
    base, final_br = s.get("base"), s.get("branch")
    have_final = bool(final_br) and sh(["git", "rev-parse", "--verify", "-q", final_br], cwd=repo)[0] == 0
    if have_final: base = final_br
    elif not base: sys.exit(f"run {old.name} không lưu `base` và chưa có nhánh final — không resume được; chạy lại plan với --base HEAD")
    if sh(["git", "status", "--porcelain"], cwd=repo)[1].strip(): sys.exit("repo còn thay đổi chưa commit, hãy commit trước")
    run_dir = _new_run_dir(repo); lp = _lock_acquire(repo, run_dir.name)
    try:
        rerun_done = []
        if not have_final and done_ids:
            base, rerun_done = _seed_base(repo, old.name, done_ids, base, run_dir, tasks_old)
        kept = set(done_ids) - set(rerun_done)
        remaining = [copy.deepcopy(t) for t in plan_old["tasks"] if t["id"] not in kept]
        rem_ids = {t["id"] for t in remaining}
        for t in remaining: t["deps"] = [d for d in t.get("deps", []) if d in rem_ids]
        if not remaining:
            print(f"Run {old.name}: tất cả task đã done, không còn gì để resume."); sys.exit(0)
        plan = {"goal": plan_old.get("goal", ""), "max_retries": plan_old.get("max_retries", 2), "tasks": remaining}
        tasks = {t["id"]: t for t in remaining}
        agent = a.agent or os.environ.get("ORCHESTRA_AGENT", "copilot")
        err, warn = validate_plan(plan, tasks, rules, agent, repo)
        for w_ in warn: print(f"[rules] ⚠ {w_}")
        if err: sys.exit("plan resume lỗi:\n" + "\n".join(f"  - {e}" for e in err))
        print(f"[resume] từ run {old.name} ({STATE_VI.get(st, st)}) → run {run_dir.name}: giữ {len(kept)} task done, "
              f"chạy tiếp {len(remaining)} task ({', '.join(t['id'] for t in remaining)}), base={base}")
        _run_runner(run_dir, plan, tasks, rules, agent, a.workers, repo, base, a.keep_worktrees)
    finally: _lock_release(lp, run_dir.name)

def _runs(repo): return sorted(d for d in (Path(repo).resolve() / ".orchestra").glob("20*") if d.is_dir())

def cmd_status(a):
    runs = [d for d in _runs(a.repo) if (d / "status.json").exists()]
    if a.run: runs = [d for d in runs if d.name == a.run]
    if not runs: sys.exit("chưa có lần chạy nào" + (f" tên {a.run}" if a.run else " (nếu vừa chạy nền, đợi vài giây rồi gọi lại)"))
    end = time.time() + a.wait
    while True:
        s = json.loads((runs[-1] / "status.json").read_text(encoding="utf-8")); st, note = effective_state(s)
        if s.get("finished") or st == "crashed" or time.time() >= end: break
        time.sleep(2)
    stopped = s.get("finished") or st == "crashed"
    te = f" | thời gian: {s.get('elapsed_s', 0):.0f}s" if s.get("elapsed_s") is not None else ""
    print(f"Run {s['run']}: {'ĐÃ DỪNG' if stopped else 'ĐANG CHẠY'} | kết quả: {STATE_VI.get(st, st)} | nhánh kết quả: {s['branch']}{te}")
    if note: print(f"  ⚠ {note}")
    if s.get("crashed"): print(f"  ⚠ crash: {s['crashed']}")
    for p_ in s.get("final_problems", []): print(f"  ⚠ {p_}")
    hits = s.get("quota_hits") or []
    blocked_hits = [h for h in hits if not h.get("fallback")]
    if blocked_hits:
        print(f"  ⚠ HẾT QUOTA ({len(blocked_hits)} task) — BÁO LEAD: agent hết hạn mức: {', '.join(sorted({h['agent'] for h in blocked_hits}))}")
        for h in hits: print(f"     - {h['task']} → `{h['agent']}`"
                             + (f" (→ dự phòng `{h['fallback']}`)" if h.get("fallback") else "") + f": {h['line'][:140]}")
        print("     → đổi agent trong `role_agents`/task rồi `resume` (không retry cùng agent).")
    elif hits:
        print(f"  ℹ Quota: {len(hits)} lần hết hạn mức đã được agent dự phòng xử lý tiếp: "
              + ", ".join(f"{h['task']} {h['agent']}→{h['fallback']}" for h in hits))
    bg = s.get("budget") or {}
    if bg:
        cap = f"/{bg['max_tokens']:,} ({bg['pct_used']}%)" if bg.get("max_tokens") else ""
        q = f" | quota ngoài: {bg['quota_pct']:.0f}%" if bg.get("quota_pct") else ""
        cost = f" | chi phí ~{bg['cost']:.2f} {bg.get('cost_currency','USD')}" if bg.get("cost") else ""
        print(f"Token: {bg['used']:,}{cap}{'' if bg.get('exact', True) else ' (một phần là ước lượng)'}{q}{cost}")
        for al in bg.get("alerts", []): print(f"  ⚠ {al['time']} {al['message']}")
    for i, t in s["tasks"].items():
        v = f" | VI PHẠM: {'; '.join(t['violations'])}" if t.get("violations") else ""
        fb = "".join(f" → dự phòng `{x['to']}`" for x in t.get("fallbacks", []))
        dur = f" | {t.get('duration_s', 0)}s" if t.get("duration_s") is not None else ""
        cost = f" | {t['cost']:.2f} {bg.get('cost_currency', 'USD')}" if t.get("cost") else ""
        print(f"  {t['status']:8} {i} [{t['role']}/{t.get('agent','?')}]{fb} {t.get('summary','')[:120]}{v} | {t.get('tokens', 0):,} tok{cost}{dur} | log: {t['log']}")

def cmd_runs(a):
    rs = _runs(a.repo)
    if not rs: sys.exit("chưa có lần chạy nào")
    for d in rs:
        sf = d / "status.json"
        if not sf.exists(): print(f"{d.name}  (không có status.json)"); continue
        s = json.loads(sf.read_text(encoding="utf-8")); st, note = effective_state(s)
        done = sum(1 for t in s["tasks"].values() if t["status"] == "done"); wt = d / "wt"
        left = " | còn worktree (dùng prune)" if wt.exists() and any(wt.iterdir()) else ""
        q = " | HẾT QUOTA: " + ", ".join(sorted({h["agent"] for h in s.get("quota_hits") or []})) if s.get("quota_hits") else ""
        te = f" | {s.get('elapsed_s', 0):.0f}s" if s.get("elapsed_s") is not None else ""
        print(f"{d.name}  {STATE_VI.get(st, st):<12} {done}/{len(s['tasks'])} task | token {s.get('budget', {}).get('used', 0):,}{te} | nhánh {s.get('branch')}{left}{q}{' | ' + note if note else ''}")

def cmd_report(a):
    runs = [d for d in _runs(a.repo) if (d / "status.json").exists()]
    if a.run: runs = [d for d in runs if d.name == a.run]
    if not runs: sys.exit("không có lần chạy nào để dựng báo cáo")
    render_report(runs[-1]); print(f"Đã dựng {runs[-1] / 'report.html'}")

def cmd_prune(a):
    repo = Path(a.repo).resolve(); runs = _runs(repo)
    if a.run: runs = [d for d in runs if d.name == a.run]
    if not runs: sys.exit("không có lần chạy nào khớp")
    freed = 0
    for d in runs:
        sf = d / "status.json"; st = effective_state(json.loads(sf.read_text(encoding="utf-8")))[0] if sf.exists() else "crashed"
        if st == "running": print(f"bỏ qua {d.name}: đang chạy"); continue
        wt = d / "wt"; items = list(wt.iterdir()) if wt.exists() else []
        kb = sum(int(sh(["du", "-sk", str(p)])[1].split()[0] or 0) for p in items) if items else 0; freed += kb
        branches = sh(["git", "branch", "--list", f"orch/{d.name}/*", "--format=%(refname:short)"], cwd=repo)[1].split()
        print(f"{d.name}: {len(items)} worktree ({kb/1024:.0f} MB), {len(branches)} nhánh orch/{d.name}/*  [log và báo cáo được giữ nguyên]")
        if not a.yes: continue
        for p in items:
            sh(["git", "worktree", "remove", "--force", str(p)], cwd=repo); shutil.rmtree(p, ignore_errors=True)
        if wt.exists() and not any(wt.iterdir()): wt.rmdir()
        if a.branches:
            for b in branches:  # -d: chỉ xóa nhánh đã merge vào HEAD; --force-branches mới dùng -D
                c, o = sh(["git", "branch", "-D" if a.force_branches else "-d", b], cwd=repo)
                print(f"    {'đã xóa' if not c else 'giữ lại (chưa merge)'} {b}")
    if a.yes: sh(["git", "worktree", "prune"], cwd=repo); print(f"Đã dọn ~{freed/1024:.0f} MB.")
    else: print(f"(xem trước ~{freed/1024:.0f} MB; thêm --yes để thực sự dọn)")

def cmd_scan(a):
    repo = Path(a.repo).resolve()
    rules = load_rules(a.rules, repo)
    hits = scan_secrets(repo, a.paths or None, rules)
    if hits:
        print(format_scan_hits(hits))
        print(f"⚠ Tìm thấy {len(hits)} dòng có secret — hãy xoá/đổi khoá và thêm file vào .gitignore trước khi commit.")
        sys.exit(1)
    print("Không phát hiện secret" + (" trong các đường dẫn đã chỉ định." if a.paths else " trong file git track."))

def main():
    dflt = os.environ.get("ORCHESTRA_AGENT", "copilot")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = p.add_subparsers(dest="cmd", required=True)
    x = s.add_parser("init-rules"); x.add_argument("-o", "--output", default="orchestra.rules.json"); x.set_defaults(f=cmd_init_rules)
    x = s.add_parser("install"); x.add_argument("--repo", default="."); x.add_argument("--force", action="store_true", help="ghi đè orchestra.rules.json đã có")
    x.add_argument("--no-agents-md", dest="agents_md", action="store_false", help="không tạo AGENTS.md nếu repo chưa có")
    x.set_defaults(f=cmd_install, agents_md=True)
    x = s.add_parser("plan"); x.add_argument("goal"); x.add_argument("--planner", default=dflt, choices=ADAPTERS)
    x.add_argument("-o", "--output", default="plan.json"); x.add_argument("--rules"); x.set_defaults(f=cmd_plan)
    for name, fn in (("graph", cmd_graph), ("check", cmd_check), ("run", cmd_run)):
        x = s.add_parser(name); x.add_argument("plan"); x.add_argument("--agent", default=dflt, choices=ADAPTERS, help="agent mặc định cho task không ghi agent")
        x.add_argument("--repo", default="."); x.add_argument("--rules"); x.set_defaults(f=fn)
        if name == "check": x.add_argument("--strict", action="store_true", help="cảnh báo cũng làm plan không đạt")
        if name == "run":
            x.add_argument("--workers", type=int, default=3)
            x.add_argument("--base", default="HEAD", help="nhánh/commit làm gốc cho worktree (dùng nhánh final của lần chạy trước để giữ kết quả task đã xong)")
            x.add_argument("--detach", action="store_true", help="chạy nền, trả về ngay")
            x.add_argument("--keep-worktrees", action="store_true", help="không dọn worktree sau khi chạy (tốn đĩa)")
            x.add_argument("--budget-total", type=int, help="ghi đè budget.max_tokens"); x.add_argument("--per-task-max", type=int, help="ghi đè budget.max_tokens_per_task")
    x = s.add_parser("status"); x.add_argument("--repo", default="."); x.add_argument("--run"); x.add_argument("--wait", type=int, default=0, help="chờ tối đa N giây cho tới khi run dừng"); x.set_defaults(f=cmd_status)
    x = s.add_parser("runs"); x.add_argument("--repo", default="."); x.set_defaults(f=cmd_runs)
    x = s.add_parser("report"); x.add_argument("--repo", default="."); x.add_argument("--run"); x.set_defaults(f=cmd_report)
    x = s.add_parser("prune"); x.add_argument("--repo", default="."); x.add_argument("--run"); x.add_argument("--yes", action="store_true")
    x.add_argument("--branches", action="store_true", help="xóa cả nhánh orch/<run>/* đã merge"); x.add_argument("--force-branches", action="store_true", help="xóa cả nhánh CHƯA merge (mất công việc)"); x.set_defaults(f=cmd_prune)
    x = s.add_parser("resume"); x.add_argument("run", nargs="?", help="tên run cần chạy tiếp (mặc định: run chưa done gần nhất)")
    x.add_argument("--repo", default="."); x.add_argument("--rules"); x.add_argument("--agent", default=None, choices=ADAPTERS)
    x.add_argument("--workers", type=int, default=3); x.add_argument("--keep-worktrees", action="store_true"); x.set_defaults(f=cmd_resume)
    x = s.add_parser("scan"); x.add_argument("paths", nargs="*", help="file/thư mục cần quét (mặc định: mọi file git track)")
    x.add_argument("--repo", default="."); x.add_argument("--rules"); x.set_defaults(f=cmd_scan)
    a = p.parse_args(); a.f(a)

if __name__ == "__main__": main()