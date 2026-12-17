# ai-team — bộ tool multi-agent dùng lại cho mọi repo

Một thư mục duy nhất, copy sang repo khác là chạy được. Bên trong gồm:

```
ai-team/
  orchestra.py        # scheduler: worktree, chạy worker, kiểm rule, merge, báo cáo (0 token)
  lead.sh             # gọi Lead (AI agent chính) cho repo hiện tại
  mock_lead.py        # Lead giả để thử đường ống, 0 token
  install.sh          # setup vào repo hiện tại hoặc copy sang repo khác
  agents/
    lead.md           # chính sách của Lead (tách task, theo dõi, nghiệm thu)
    worker.md         # bảng chỉ đường vai trò
    roles/dev.md      # hướng dẫn cho worker dev
    roles/tester.md   # chỉ ghi file test
    roles/reviewer.md # chỉ đọc, không ghi file
```

Repo đích chỉ cần thêm 3 thứ do `install.sh` tạo: `orchestra.rules.json`, `AGENTS.md` (nếu chưa có),
và entry `.orchestra` trong `.git/info/exclude`.

## Cài sang repo khác

```bash
# từ repo đang có ai-team/
./ai-team/install.sh --into ../OtherRepo

# hoặc copy thủ công rồi setup
cp -R ai-team ../OtherRepo/ai-team
cd ../OtherRepo && ./ai-team/install.sh
```

Yêu cầu: `git`, `python3`, ít nhất một CLI agent đã đăng nhập
(`copilot`, `claude`, `codex`, `gemini`, `opencode`, `kiro-cli`).

### Dùng như repo GitHub độc lập

Đẩy **nội dung thư mục `ai-team/`** lên một repo riêng (repo root chứa `orchestra.py`, `lead.sh`,
`agents/`, …). Sau đó có 2 cách dùng:

```bash
# Cách 1 (khuyến nghị): clone tool ra ngoài rồi cài vào repo đích
git clone <url-ai-team> ~/tools/ai-team
cd /path/to/target
~/tools/ai-team/install.sh --into .

# Cách 2: dùng như git submodule của repo đích
cd /path/to/target
git submodule add <url-ai-team> ai-team
./ai-team/install.sh
```

`install.sh --into` **không copy `.git`**, nên repo đích nhận `ai-team/` dạng file thường,
không bị lỗi embedded git repository. Bản copy trong repo đích độc lập với repo tool;
muốn cập nhật thì pull repo tool rồi chạy lại `install.sh --into .` (không `--force` thì
`orchestra.rules.json` đang có được giữ nguyên).

Có thể gọi trực tiếp `~/tools/ai-team/lead.sh` khi đang đứng trong repo đích (không cần copy),
nhưng cách khuyến nghị vẫn là `install.sh --into` để đường dẫn tool trong whitelist của Lead
luôn ổn định.

`install.sh` sẽ:

1. Copy `ai-team/` (khi dùng `--into`).
2. Sinh `orchestra.rules.json` theo stack phát hiện được (Node/Yarn/Pnpm/Npm, React Native,
   Python, Flutter, Go) gồm `bootstrap`, `must_pass`, `forbidden_paths`, `allowed_paths_by_role`.
3. Chọn `role_agents` theo CLI có trong `PATH` (máy chỉ có 1 CLI thì cả 3 vai trò dùng CLI đó).
4. Thêm `.orchestra` vào `.git/info/exclude`.
5. Tạo `AGENTS.md` tối thiểu nếu repo chưa có (không ghi đè file đang có).
6. Tạo symlink `./lead.sh` → `ai-team/lead.sh` nếu chưa có.

Sau đó sửa `orchestra.rules.json` cho đúng dự án rồi commit:

```bash
git add ai-team orchestra.rules.json AGENTS.md lead.sh
git commit -m "chore: add ai-team"
```

## Dùng hằng ngày

```bash
./lead.sh "mô tả yêu cầu"          # một lệnh: Lead tự tách task, chạy worker, nghiệm thu
./lead.sh                          # chế độ tương tác
LEAD=mock ./lead.sh "kiểm tra"     # lead giả, 0 token
LEAD=copilot ./lead.sh "..."       # đổi CLI của Lead

ai-team/orchestra.py graph  .orchestra/plans/p.json
ai-team/orchestra.py check  .orchestra/plans/p.json --strict
ai-team/orchestra.py run    .orchestra/plans/p.json --detach
ai-team/orchestra.py status --wait 60
ai-team/orchestra.py runs
ai-team/orchestra.py report
ai-team/orchestra.py prune --yes
```

Không auto-merge: kết quả nằm trên nhánh `orch/<run>/final`, người dùng review rồi merge:

```bash
git merge --no-ff orch/<run>/final
```

## Vai trò và quyền

| Vai trò | Được ghi | Ghi chú |
|---|---|---|
| `dev` | theo `scope` của task | code sản phẩm |
| `tester` | chỉ file test (`allowed_paths_by_role.tester`) | không sửa code production |
| `reviewer` | không file nào (`[]`) | chỉ đọc và báo cáo |

Mỗi vai trò chạy một CLI riêng qua `role_agents`; thứ tự ưu tiên:
`"agent"` trong task → `role_agents[role]` → `--agent` của lần chạy.

Muốn một dự án có hướng dẫn vai trò riêng: đặt `.agents/roles/<role>.md` trong repo đích —
orchestra ưu tiên file này hơn file mặc định trong `ai-team/agents/roles/`.

## Rule quan trọng trong `orchestra.rules.json`

| Khóa | Ý nghĩa |
|---|---|
| `enforce.bootstrap` | chạy trong worktree mới trước khi worker làm (vd `yarn install --immutable`) |
| `enforce.must_pass` | lệnh kiểm tra thật sau khi worker xong và trên nhánh `final` |
| `enforce.forbidden_paths` | file worker không được chạm (lockfile, secret, `ai-team/**`, CI…) |
| `enforce.allowed_paths_by_role` | giới hạn thêm theo vai trò |
| `enforce.max_files_changed` / `max_diff_lines` | chặn task quá lớn |
| `budget` | trần token mỗi run, mốc cảnh báo, `on_exceed` |
| `role_agents` | map vai trò → CLI |
| `quota_patterns` | regex nhận diện CLI hết quota (rỗng = bộ mặc định) |
| `opencode` / `kiro_cli` | model/agent/extra_args cho 2 CLI tương ứng |

Khi CLI hết quota, orchestra đánh task `blocked` (`HẾT QUOTA`), không retry cùng agent, ghi
`quota_hits` vào `status.json` và in `⚠ HẾT QUOTA — BÁO LEAD` để Lead đổi agent.

## Cập nhật tool

Copy đè thư mục `ai-team/` (giữ nguyên `orchestra.rules.json` và `.agents/` của repo đích),
rồi chạy lại `./ai-team/install.sh` (không `--force` sẽ không ghi đè rules).
