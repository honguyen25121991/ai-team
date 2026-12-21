#!/usr/bin/env bash
# Cài tool vào repo hiện tại, hoặc copy sang repo khác:
#   ./ai-team/install.sh                          # setup cho repo đang đứng
#   ./ai-team/install.sh --into ../OtherRepo      # copy ai-team/ sang repo khác rồi setup
#   ./ai-team/install.sh --into ../OtherRepo --force   # ghi đè orchestra.rules.json
set -euo pipefail

SELF="${BASH_SOURCE[0]}"
while [ -L "$SELF" ]; do SELF="$(cd "$(dirname "$SELF")" && pwd)/$(readlink "$SELF")"; done
TOOL_DIR="$(cd "$(dirname "$SELF")" && pwd)"

INTO=""; PASS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --into)
      [ $# -ge 2 ] || { echo "thiếu giá trị cho --into"; exit 2; }
      INTO="$2"; shift 2 ;;
    *) PASS+=("$1"); shift ;;
  esac
done

if [ -n "$INTO" ]; then
  mkdir -p "$INTO"
  INTO="$(cd "$INTO" && pwd)"
  if ! git -C "$INTO" rev-parse --git-dir >/dev/null 2>&1; then
    echo "LỖI: $INTO chưa phải git repo. Chạy trước: git -C \"$INTO\" init"; exit 1
  fi
  DEST="$INTO/ai-team"
  mkdir -p "$DEST"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --exclude '.git' --exclude '__pycache__' --exclude '*.pyc' --exclude '.orchestra' "$TOOL_DIR/" "$DEST/"
  else
    cp -R "$TOOL_DIR/." "$DEST/"
    rm -rf "$DEST/.git"
    find "$DEST" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
    find "$DEST" -name '*.pyc' -delete 2>/dev/null || true
  fi
  chmod 755 "$DEST/lead.sh" "$DEST/orchestra.py" "$DEST/mock_lead.py" "$DEST/benchmark.py" 2>/dev/null || true
  [ -e "$INTO/lead.sh" ] || ln -s ai-team/lead.sh "$INTO/lead.sh"
  exec python3 "$DEST/orchestra.py" install --repo "$INTO" "${PASS[@]+"${PASS[@]}"}"
fi

TARGET="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
if [ "$TOOL_DIR" = "$TARGET/ai-team" ] && [ ! -e "$TARGET/lead.sh" ]; then
  ln -s ai-team/lead.sh "$TARGET/lead.sh"
fi
exec python3 "$TOOL_DIR/orchestra.py" install --repo "$TARGET" "${PASS[@]+"${PASS[@]}"}"
