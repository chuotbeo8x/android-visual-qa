#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Không tìm thấy python3. Hãy cài Python 3.10+ (brew install python hoặc python.org) hoặc tải bản UiVisualQA cho macOS."
  read -r -p "Nhấn Enter để đóng..."
  exit 1
fi

PY_BIN="python3"
if [ -x ".venv/bin/python3" ]; then
  PY_BIN=".venv/bin/python3"
elif ! python3 -c "import PIL, playwright" >/dev/null 2>&1; then
  echo "Đang tạo môi trường ảo .venv để cài Pillow và Playwright..."
  python3 -m venv .venv
  PY_BIN=".venv/bin/python3"
fi

if ! "$PY_BIN" -c "import PIL" >/dev/null 2>&1; then
  echo "Đang cài Pillow..."
  "$PY_BIN" -m pip install -r requirements.txt
fi

if ! "$PY_BIN" -c "import playwright" >/dev/null 2>&1; then
  echo "Đang cài Playwright để hỗ trợ kiểm thử Web (dùng Chrome/Edge có sẵn)..."
  "$PY_BIN" -m pip install playwright || echo "[CẢNH BÁO] Chưa cài được Playwright, vẫn tiếp tục mở bảng điều khiển."
fi

echo "Đang mở Bảng điều khiển UI Visual QA (iOS & Web)..."
"$PY_BIN" -u -m ui_visual_qa ui
