#!/usr/bin/env bash
# สร้าง Python virtual environment สำหรับ scale_scanner.py (Linux / macOS)
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv || { echo "สร้าง venv ไม่สำเร็จ — Ubuntu ให้ติดตั้ง: sudo apt install python3-venv"; exit 1; }
fi
.venv/bin/python -m pip install --upgrade pip -q
.venv/bin/python -m pip install -r requirements.txt -q
echo "เสร็จแล้ว ทดสอบด้วย:  .venv/bin/python scale_scanner.py --list"
