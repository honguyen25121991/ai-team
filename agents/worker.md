# Worker — chỉ dẫn theo vai trò

Orchestra nạp hướng dẫn worker theo **vai trò của từng task**, không nạp file này:

| Vai trò | File được nạp |
|---|---|
| `dev` | `ai-team/agents/roles/dev.md` (hoặc `.agents/roles/dev.md` nếu được ghi đè) |
| `tester` | `ai-team/agents/roles/tester.md` (hoặc `.agents/roles/tester.md`) |
| `reviewer` | `ai-team/agents/roles/reviewer.md` (hoặc `.agents/roles/reviewer.md`) |

`ai-team/orchestra.py check --strict` cảnh báo nếu một vai trò trong plan chưa có file tương ứng,
nên hãy giữ đủ 3 file trên. Muốn thêm vai trò mới: thêm khóa vào `roles` +
`enforce.allowed_paths_by_role` trong `orchestra.rules.json`, rồi tạo `ai-team/agents/roles/<tên>.md` (hoặc `.agents/roles/<tên>.md` để riêng cho repo).
