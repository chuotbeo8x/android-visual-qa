#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Không tìm thấy python3. Hãy cài Python 3.10+ (brew install python hoặc python.org)."
  read -r -p "Nhấn Enter để đóng..."
  exit 1
fi

if ! python3 -c "import PIL" >/dev/null 2>&1; then
  echo "Đang cài Pillow (dependency duy nhất)..."
  python3 -m pip install --user -r requirements.txt
fi

echo "Đang mở Bảng điều khiển Mobile Visual QA (Android & iOS)..."
python3 -m android_visual_qa ui
