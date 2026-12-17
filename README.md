# ai-team — bộ tool multi-agent dùng lại cho mọi repo

`ai-team` là một thư mục tool tự chứa, dùng để chạy một **đội AI agent** ngay trong repo của bạn:

- **1 Lead** (Copilot/Claude/Codex) hiểu yêu cầu, tách task, theo dõi và nghiệm thu.
- **N worker** chạy từng task trong **git worktree riêng**.
- **Orchestra** là code scheduler, **không tốn token**: tạo worktree, gọi worker, kiểm rule, merge, báo cáo.
- Kết quả nằm trên nhánh `orch/<run>/final`; **không auto-merge**, người dùng tự review và merge.

Đọc hết README này là có thể cài và dùng. Không cần cài Python package, không cần npm package.

---

## 1. Yêu cầu

| Thành phần | Bắt buộc | Ghi chú |
|---|---|---|
| `git` | Có | Cần `git worktree` |
| `python3` | Có | Chỉ dùng thư viện chuẩn |
| `bash` | Có | Dùng cho `lead.sh` và `install.sh` |
| CLI agent | Có ít nhất 1 | `copilot`, `claude`, `codex`, `gemini`, `opencode`, `kiro-cli` |
| Đăng nhập CLI | Có | Mỗi CLI phải đăng nhập trước khi dùng |

Kiểm tra nhanh:

```bash
git --version
python3 --version
which copilot opencode kiro-cli 2>/dev/null
```

Hệ điều hành: macOS/Linux. Windows nên dùng WSL hoặc Git Bash.

---

## 2. Quick start — 5 bước

### Bước 1: clone tool

```bash
git clone <url-ai-team> ~/tools/ai-team
```

Nếu tool đã nằm sẵn trong repo, bỏ qua bước này.

### Bước 2: cài vào repo đích

```bash
cd /path/to/your-repo
~/tools/ai-team/install.sh --into .
```

Nếu `ai-team/` đã có trong repo:

```bash
./ai-team/install.sh
```

### Bước 3: kiểm tra file được tạo

```bash
ls ai-team
ls orchestra.rules.json AGENTS.md lead.sh
```

`install.sh` tạo:

- `ai-team/` — tool (khi dùng `--into`);
- `orchestra.rules.json` — rule cho repo;
- `AGENTS.md` — nếu repo chưa có;
- `lead.sh` — symlink tới `ai-team/lead.sh`;
- entry `.orchestra` trong `.git/info/exclude`.

### Bước 4: sửa rule cho đúng dự án

Mở `orchestra.rules.json` và kiểm tra tối thiểu:

- `enforce.bootstrap` — lệnh cài dependency trong worktree mới.
- `enforce.must_pass` — lệnh lint/typecheck/test thật.
- `enforce.forbidden_paths` — file worker không được sửa.
- `role_agents` — vai trò nào chạy CLI nào.

Ví dụ repo Yarn:

```json
{
  "enforce": {
    "bootstrap": "yarn install --immutable",
    "must_pass": ["yarn typecheck", "yarn lint", "yarn test --ci"]
  }
}
```

Nếu `AGENTS.md` đã tồn tại, `install.sh` **không ghi đè**. Hãy tự bổ sung stack, lệnh lint/test và quy ước của repo.

### Bước 5: chạy thử không tốn token

```bash
LEAD=mock ./lead.sh "kiểm tra đường ống"
```

Kỳ vọng: 3/3 task `done`, không có lỗi. Sau đó commit phần cài đặt:

```bash
git add ai-team orchestra.rules.json AGENTS.md lead.sh
git commit -m "chore: add ai-team"
```

Lần đầu nên chọn một feature nhỏ, 3–4 task, scope rõ ràng. Sau khi quen mới chia task lớn hơn.

Chạy thật:

```bash
./lead.sh "mô tả yêu cầu của bạn"
```

---

## 3. Cài sang repo khác

### Cách 1 — clone tool rồi cài (khuyến nghị)

```bash
git clone <url-ai-team> ~/tools/ai-team
cd /path/to/other-repo
~/tools/ai-team/install.sh --into .
```

### Cách 2 — copy thủ công

```bash
cp -R ai-team /path/to/other-repo/ai-team
cd /path/to/other-repo
./ai-team/install.sh
```

### Cách 3 — dùng như git submodule

```bash
cd /path/to/other-repo
git submodule add <url-ai-team> ai-team
./ai-team/install.sh
```

`install.sh --into` **không copy `.git`**, nên repo đích nhận `ai-team/` dạng file thường, không bị lỗi embedded git repository.

### Cách 4 — gọi trực tiếp không copy

```bash
cd /path/to/other-repo
~/tools/ai-team/lead.sh "yêu cầu"
```

Cách này chạy được, nhưng **khuyến nghị dùng `install.sh --into`** để đường dẫn tool trong whitelist quyền của Lead luôn ổn định.

---

## 4. Dùng hằng ngày

### Chạy một yêu cầu

```bash
./lead.sh "Thêm màn hình đăng nhập email + mật khẩu, gọi API /auth/login"
```

Lead sẽ tự:

1. đọc `AGENTS.md` và `orchestra.rules.json`;
2. tách yêu cầu thành các task;
3. ghi plan vào `.orchestra/plans/`;
4. kiểm plan bằng `check --strict`;
5. chạy worker;
6. theo dõi tới khi dừng;
7. nghiệm thu và báo cáo.

### Các chế độ Lead

```bash
./lead.sh "..."                 # Copilot (mặc định)
LEAD=claude ./lead.sh "..."     # Claude Code
LEAD=codex ./lead.sh "..."      # Codex CLI
LEAD=mock ./lead.sh "..."       # Lead giả, 0 token
./lead.sh                       # chế độ tương tác
```

Lead nên là CLI giữ được whitelist quyền. `opencode` và `kiro-cli` phù hợp làm worker hơn.
`LEAD=codex` dùng `--full-auto`, hiện không giữ được whitelist chặt như Copilot/Claude; chỉ dùng khi repo tin cậy.

### Chạy scheduler trực tiếp

```bash
ai-team/orchestra.py graph  .orchestra/plans/plan.json
ai-team/orchestra.py check  .orchestra/plans/plan.json --strict
ai-team/orchestra.py run    .orchestra/plans/plan.json --detach
ai-team/orchestra.py status --wait 60
ai-team/orchestra.py runs
ai-team/orchestra.py report
ai-team/orchestra.py prune --yes
```

`run` yêu cầu **cây làm việc sạch**. Nếu đang có thay đổi chưa commit:

```bash
git add -A && git commit -m "wip"
# hoặc
git stash
```

---

## 5. Cách hoạt động

```text
Người dùng
  └─ ./lead.sh "yêu cầu"
       └─ Lead đọc AGENTS.md + orchestra.rules.json
            └─ ghi plan .orchestra/plans/<slug>.json
                 └─ orchestra.py chạy DAG task
                      ├─ worker 1 trong worktree riêng
                      ├─ worker 2 trong worktree riêng
                      └─ worker N trong worktree riêng
                           └─ kiểm tra scope/rule/must_pass
                                └─ nhánh orch/<run>/final
                                     └─ người dùng review & merge
```

### 5.1 Ba lớp

| Lớp | Thành phần | Vai trò | Quyền |
|---|---|---|---|
| **Lead** | Copilot/Claude/Codex | Hiểu yêu cầu, tách task, theo dõi, nghiệm thu | Chỉ đọc, ghi `.orchestra/**`, chạy orchestra; không sửa code, không commit/merge/push |
| **Orchestra** | `ai-team/orchestra.py` | Scheduler: worktree, worker, rule, merge, report | Code, **0 token** |
| **Worker** | Copilot/opencode/kiro-cli/... | Thực thi từng task | Chỉ trong scope + role; bị chặn forbidden paths |

### 5.2 Vai trò worker

| Vai trò | Được ghi | Mục đích |
|---|---|---|
| `dev` | Theo `scope` của task | Viết code sản phẩm |
| `tester` | Chỉ file test (`test/**`, `tests/**`, `**/__tests__/**`, `*.test.*`, `*_test.*`) | Không sửa code production |
| `reviewer` | Không ghi file nào | Chỉ đọc và báo cáo |

Thứ tự chọn agent:

```text
"agent" trong task
  → role_agents[role] trong orchestra.rules.json
    → --agent của lần chạy
```

### 5.3 Kiểm soát trước khi merge

Orchestra kiểm tra diff của từng task:

- file ngoài `scope` → loại;
- file trong `forbidden_paths` → loại;
- file ngoài allowlist của role → loại;
- vượt `max_files_changed` hoặc `max_diff_lines` → loại;
- phát hiện secret/private key → loại;
- `must_pass` phải thoát mã 0.

---

## 6. Cấu hình `orchestra.rules.json`

### 6.1 Các khóa quan trọng

| Khóa | Ý nghĩa |
|---|---|
| `enforce.bootstrap` | Chạy trong worktree mới trước khi worker làm, ví dụ `yarn install --immutable` |
| `enforce.must_pass` | Lệnh kiểm tra thật sau khi worker xong và trên nhánh `final` |
| `enforce.forbidden_paths` | File worker không được chạm: lockfile, `.env`, chứng chỉ, CI, `ai-team/**` |
| `enforce.allowed_paths_by_role` | Giới hạn thêm theo vai trò |
| `enforce.max_files_changed` | Số file tối đa một task được sửa |
| `enforce.max_diff_lines` | Số dòng diff tối đa |
| `role_agents` | Map vai trò → CLI |
| `budget.max_tokens` | Trần token mỗi run |
| `budget.max_tokens_per_task` | Trần token mỗi task |
| `budget.thresholds` | Mốc cảnh báo, mặc định 50/70/90% |
| `budget.on_exceed` | `warn` = chỉ cảnh báo; `stop` = không khởi chạy task mới |
| `quota_patterns` | Regex nhận diện CLI hết quota; `[]` dùng bộ mặc định |
| `opencode` / `kiro_cli` | Model/agent/extra_args cho 2 CLI tương ứng |

### 6.2 `must_pass` phải là test thật

Không dùng:

```text
--passWithNoTests
--onlyChanged
```

vì như vậy cổng chất lượng không kiểm tra gì.

### 6.3 `bootstrap` chạy trong mỗi worktree

Mỗi task là một worktree mới, nên `bootstrap` sẽ chạy lại. Giữ lệnh này gọn:

- Node/Yarn: `yarn install --immutable`
- npm: `npm ci`
- Python: `python3 -m pip install -r requirements.txt`
- Go: `go mod download`

Nếu repo không cần cài dependency, để chuỗi rỗng.

---

## 7. Lệnh tham khảo

| Lệnh | Mục đích |
|---|---|
| `orchestra.py install` | Sinh rules, exclude, `AGENTS.md`; không copy tool |
| `orchestra.py init-rules` | Chỉ sinh `orchestra.rules.json` mẫu |
| `orchestra.py plan "mục tiêu" -o plan.json` | Nhờ CLI planner tạo plan |
| `orchestra.py graph plan.json` | In DAG |
| `orchestra.py check plan.json --strict` | Kiểm plan; cảnh báo cũng là lỗi |
| `orchestra.py run plan.json` | Chạy plan |
| `orchestra.py run plan.json --detach` | Chạy nền |
| `orchestra.py status --wait 60` | Theo dõi run mới nhất |
| `orchestra.py runs` | Liệt kê các run |
| `orchestra.py report` | Dựng lại `report.html` |
| `orchestra.py prune --yes` | Dọn worktree của run đã xong |
| `orchestra.py prune --yes --branches` | Dọn thêm nhánh đã merge |

### 7.1 Plan JSON tối thiểu

```json
{
  "goal": "Mục tiêu chung + giả định nếu có",
  "max_retries": 1,
  "tasks": [
    {
      "id": "t1",
      "role": "dev",
      "desc": "Mô tả cụ thể input/output/hành vi",
      "deps": [],
      "scope": ["src/feature/**"],
      "done_when": "yarn typecheck"
    },
    {
      "id": "t2",
      "role": "tester",
      "desc": "Viết test cho t1",
      "deps": ["t1"],
      "scope": ["__tests__/**"],
      "done_when": "yarn test --ci"
    }
  ]
}
```

Kiểm tra trước khi chạy:

```bash
ai-team/orchestra.py graph plan.json
ai-team/orchestra.py check plan.json --strict
```

Tùy chọn hữu ích khi `run`:

```bash
--workers 3                 # số task chạy song song
--base <ref>                # base cho worktree
--budget-total 1500000      # ghi đè trần token
--per-task-max 200000       # ghi đè trần token mỗi task
--keep-worktrees            # giữ worktree để debug
```

---

## 8. Artefact của một run

```text
.orchestra/<run>/
  plan.json        plan đã dùng
  rules.json       rules hiệu lực
  status.json      trạng thái từng task, token, quota
  log-<task>.txt   prompt + output + lỗi từng task
  log-_final.txt   must_pass chạy trên nhánh final
  report.html      báo cáo
  alerts.log       cảnh báo ngưỡng token
  quota.log        log hết quota (nếu có)
```

`.orchestra/last.log` là log của lần chạy nền. Toàn bộ `.orchestra/` được thêm vào `.git/info/exclude`.

### Trạng thái run

| Trạng thái | Ý nghĩa |
|---|---|
| `done` | Tất cả task hoàn thành, `must_pass` trên final đạt |
| `partial` | Có task lỗi/bị chặn/bỏ qua |
| `failed` | Không merge được hoặc lỗi cuối |
| `crashed` | Process chết giữa chừng |
| `running` | Đang chạy |

### Trạng thái task

| Trạng thái | Ý nghĩa |
|---|---|
| `done` | Task xong, diff hợp lệ |
| `failed` | Vi phạm rule hoặc `done_when`/`must_pass` lỗi |
| `blocked` | Worker báo `BLOCKED` hoặc CLI hết quota |
| `skipped` | Không chạy do task phụ thuộc lỗi hoặc hết ngân sách |

---

## 9. Merge và dọn dẹp

Sau khi run xong:

```bash
git log --oneline --graph <base>..orch/<run>/final
git diff <base>...orch/<run>/final
git merge --no-ff orch/<run>/final
```

Dọn worktree:

```bash
ai-team/orchestra.py prune --yes
```

Chỉ xóa nhánh đã merge:

```bash
ai-team/orchestra.py prune --yes --branches
```

---

## 10. Token và quota

### Token

- Trần mỗi run: `budget.max_tokens` (mặc định `1.000.000`).
- Trần mỗi task: `budget.max_tokens_per_task` (mặc định `300.000`).
- Cảnh báo ở 50/70/90%.
- Token của worker là **ước lượng** từ output CLI, không phải số tính tiền chính xác.

### Hết quota

Khi CLI báo hết quota/hạn mức:

- task chuyển `blocked`;
- ghi `quota_hits` trong `status.json`, `quota.log`;
- `status` in `⚠ HẾT QUOTA — BÁO LEAD`;
- orchestra **không retry cùng agent**.

Cách xử lý:

1. Đọc `quota_hits` để biết agent/task bị chặn.
2. Nếu còn CLI khác, lập plan bổ sung chỉ gồm task lỗi và ghi `"agent": "<cli-khác>"` trong task.
3. Chạy với `--base orch/<run>/final` để giữ kết quả đã xong.
4. Không dùng lại agent vừa hết quota cho task đó.

---

## 11. Bảo mật

Đây là điểm cần đọc kỹ:

- Worker CLI chạy **auto-approve tool**. Orchestra kiểm tra **sau khi worker chạy**, không phải sandbox trước.
- Chỉ nên chạy trên repo tin cậy.
- Giữ `.env`, khóa SSH, chứng chỉ trong `forbidden_paths`.
- Kiểm tra `report.html` và diff trước khi merge.
- Với repo không tin cậy, nên chạy trong container/VM.
- Log có thể chứa prompt/output; không commit log chứa secret.

---

## 12. Tùy chỉnh vai trò

### Đổi agent cho vai trò

Sửa `role_agents`:

```json
{
  "role_agents": {
    "dev": "copilot",
    "tester": "opencode",
    "reviewer": "kiro-cli"
  }
}
```

Hoặc ghi đè từng task:

```json
{
  "id": "t1",
  "role": "dev",
  "agent": "opencode",
  "desc": "...",
  "scope": ["src/**"],
  "done_when": "yarn typecheck"
}
```

### Hướng dẫn riêng cho từng repo

Đặt file:

```text
.agents/roles/<role>.md
```

Orchestra ưu tiên file này hơn `ai-team/agents/roles/<role>.md`.

### Thêm vai trò mới

1. Thêm khóa vào `roles` trong `orchestra.rules.json`.
2. Thêm allowlist vào `enforce.allowed_paths_by_role`.
3. Tạo `ai-team/agents/roles/<role>.md` hoặc `.agents/roles/<role>.md`.
4. Kiểm tra plan bằng `check --strict`.

---

## 13. Troubleshooting

### `run` báo “repo còn thay đổi chưa commit”

```bash
git status
git add -A && git commit -m "wip"
# hoặc
git stash
```

### Không tìm thấy CLI

```bash
which copilot
which opencode
which kiro-cli
```

Cài và đăng nhập CLI trước, sau đó kiểm tra `role_agents`.

### `must_pass` lỗi

```bash
# chạy lại lệnh trong repo
yarn typecheck
yarn lint
yarn test --ci
```

Xem log:

```bash
cat .orchestra/<run>/log-<task>.txt
cat .orchestra/<run>/log-_final.txt
```

### Muốn xem worktree sau khi lỗi

```bash
ai-team/orchestra.py run plan.json --keep-worktrees
```

Sau đó vào `.orchestra/<run>/wt/<task>` để kiểm tra.

### Run có vẻ treo

```bash
ai-team/orchestra.py status --wait 60
ai-team/orchestra.py runs
```

Nếu process đã chết, `status` sẽ báo `crashed`. Dọn bằng:

```bash
ai-team/orchestra.py prune --yes
```

### Merge conflict

Run sẽ `failed` và ghi `final_problems`. Đọc:

```bash
cat .orchestra/<run>/status.json
cat .orchestra/<run>/log-_final.txt
```

Tách task nhỏ hơn hoặc thêm `deps` để tránh 2 task sửa cùng file.

---

## 14. Cập nhật và gỡ cài đặt

### Cập nhật tool

```bash
# pull bản mới
cd ~/tools/ai-team && git pull

# cài đè vào repo, giữ rules cũ
cd /path/to/repo
~/tools/ai-team/install.sh --into .
```

Không dùng `--force` nếu muốn giữ `orchestra.rules.json` hiện có. Dùng `--force` khi muốn sinh lại rules.

### Gỡ cài đặt

```bash
rm -rf ai-team .orchestra
rm -f orchestra.rules.json lead.sh
# chỉ xóa AGENTS.md nếu nó do install tạo
```

Xóa dòng `.orchestra` trong `.git/info/exclude` nếu không dùng nữa.

---

## 15. Giới hạn hiện tại

- Cùng một feature vẫn là chuỗi `dev → test → review`; song song chỉ có ý nghĩa khi có nhiều feature/module độc lập.
- Worker auto-approve tool; kiểm soát quyền là hậu kiểm trên diff, chưa phải sandbox.
- Token là ước lượng.
- Chưa có lệnh `resume`; với run lỗi, lập plan bổ sung với `--base`.
- Chưa có benchmark tích hợp; muốn so sánh 1 agent vs nhiều agent phải tự chạy và đo.

---

## 16. Cấu trúc thư mục

```text
ai-team/
  orchestra.py        # scheduler: worktree, worker, rule, merge, report
  lead.sh             # gọi Lead cho repo hiện tại
  install.sh          # setup vào repo hiện tại hoặc copy sang repo khác
  mock_lead.py        # Lead giả để thử pipeline, 0 token
  README.md
  .gitignore
  agents/
    lead.md           # chính sách của Lead
    worker.md         # bảng chỉ đường vai trò
    roles/
      dev.md          # hướng dẫn worker dev
      tester.md       # chỉ ghi file test
      reviewer.md     # chỉ đọc, không ghi file
```

Repo đích sau khi cài:

```text
your-repo/
  ai-team/                 # tool
  orchestra.rules.json     # rule của repo
  AGENTS.md                # stack/lệnh/quy ước
  lead.sh -> ai-team/lead.sh
  .orchestra/              # runtime, đã exclude
```
