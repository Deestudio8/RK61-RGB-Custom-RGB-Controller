#!/usr/bin/env bash
set -euo pipefail

echo "=== Building RK61-RGB-Studio (Linux) ==="

python3 -m venv .venv-build
source .venv-build/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt "pyinstaller>=6.0.0"

pyinstaller --noconfirm --clean rk61_studio.spec

echo
echo "Done! Standalone executable created at: dist/RK61-RGB-Studio"
