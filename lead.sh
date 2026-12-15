#!/usr/bin/env bash
# Gọi LEAD (AI agent chính) cho repo hiện tại.
#   ./ai-team/lead.sh "yêu cầu"      chạy một lần, không tương tác
#   ./ai-team/lead.sh                chế độ tương tác (hỏi đáp qua lại)
#   LEAD=claude ./ai-team/lead.sh "yêu cầu"     đổi CLI của lead (copilot | claude | codex | mock)
# Tool tự tìm repo root bằng git, nên gọi được từ bất kỳ thư mục con nào.
set -euo pipefail

# Thư mục thật của tool (resolve cả khi lead.sh là symlink ở repo root)
SELF="${BASH_SOURCE[0]}"
while [ -L "$SELF" ]; do SELF="$(cd "$(dirname "$SELF")" && pwd)/$(readlink "$SELF")"; done
TOOL_DIR="$(cd "$(dirname "$SELF")" && pwd)"
ORCH="$TOOL_DIR/orchestra.py"

REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
cd "$REPO_ROOT"
TOOL_REL="$(python3 -c 'import os,sys;print(os.path.relpath(sys.argv[1], sys.argv[2]))' "$TOOL_DIR" "$REPO_ROOT")"

LEAD="${LEAD:-copilot}"
# @TOOL@ trong lead.md được thay bằng đường dẫn thật của thư mục tool (vd `ai-team`),
# để prompt vẫn đúng khi tool được đặt ở tên thư mục khác.
PROMPT="$(sed "s|@TOOL@|$TOOL_REL|g" "$TOOL_DIR/agents/lead.md")"

# Lead CHỈ được: đọc, chạy orchestra/git đọc, và ghi plan trong .orchestra/.
# KHÔNG được sửa code sản phẩm, commit, merge, push.
COPILOT_PERMS=(
  --allow-tool read
  --allow-tool grep
  --allow-tool glob
  --allow-tool 'write(.orchestra/**)'
  --allow-tool "shell($TOOL_REL/orchestra.py:*)"
  --allow-tool "shell(./$TOOL_REL/orchestra.py:*)"
  --allow-tool 'shell(mkdir:*)'
  --allow-tool 'shell(git diff:*)'
  --allow-tool 'shell(git log:*)'
  --allow-tool 'shell(git status:*)'
  --allow-tool 'shell(git branch:*)'
  --allow-tool 'shell(ls:*)'
  --allow-tool 'shell(cat:*)'
  --deny-tool 'shell(git push:*)'
  --deny-tool 'shell(git commit:*)'
  --deny-tool 'shell(git merge:*)'
  --deny-tool 'shell(git reset:*)'
  --deny-tool 'shell(git checkout:*)'
  --deny-tool 'shell(git clean:*)'
)

CLAUDE_TOOLS="Read,Grep,Glob,Write(.orchestra/**),Edit(.orchestra/**),Bash($TOOL_REL/orchestra.py:*),Bash(python3 $TOOL_REL/orchestra.py:*),Bash(git diff:*),Bash(git log:*),Bash(git status:*),Bash(git branch:*),Bash(ls:*),Bash(cat:*)"

# Sau khi Lead một-lần chạy xong, in trạng thái run để "một lệnh là biết kết quả".
finish() {
  echo
  "$ORCH" status 2>/dev/null || true
}

case "$LEAD" in
  copilot)
    if [ $# -eq 0 ]; then
      exec copilot -i "$PROMPT" "${COPILOT_PERMS[@]}"
    else
      rc=0
      copilot -p "$PROMPT

YÊU CẦU CỦA CHỦ DỰ ÁN: $*" "${COPILOT_PERMS[@]}" --no-ask-user || rc=$?
      finish; exit $rc
    fi ;;
  claude)
    if [ $# -eq 0 ]; then
      exec claude --append-system-prompt "$PROMPT" --allowedTools "$CLAUDE_TOOLS"
    else
      rc=0
      claude -p "YÊU CẦU CỦA CHỦ DỰ ÁN: $*" --append-system-prompt "$PROMPT" --allowedTools "$CLAUDE_TOOLS" || rc=$?
      finish; exit $rc
    fi ;;
  codex)
    # --full-auto: cho phép ghi file plan trong .orchestra/ và chạy orchestra mà không hỏi
    rc=0
    codex exec --full-auto "$PROMPT

YÊU CẦU CỦA CHỦ DỰ ÁN: $*" || rc=$?
    finish; exit $rc ;;
  mock)
    exec python3 "$TOOL_DIR/mock_lead.py" "$*" ;;   # lead giả, chạy thử không tốn token
  *) echo "LEAD không hỗ trợ: $LEAD (dùng copilot, claude, codex hoặc mock)"; exit 1 ;;
esac
