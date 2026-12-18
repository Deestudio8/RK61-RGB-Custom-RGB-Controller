#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ID="rk61-rgb-studio"
BIN_PATH="${HOME}/.local/bin/${APP_ID}"
DESKTOP_PATH="${HOME}/.local/share/applications/${APP_ID}.desktop"

echo "[*] Creating virtual environment in ${SCRIPT_DIR}/.venv..."
python3 -m venv "${SCRIPT_DIR}/.venv"
"${SCRIPT_DIR}/.venv/bin/pip" install --upgrade pip
"${SCRIPT_DIR}/.venv/bin/pip" install -r "${SCRIPT_DIR}/requirements.txt"

mkdir -p "${HOME}/.local/bin" "${HOME}/.local/share/applications"

cat > "${BIN_PATH}" <<EOF
#!/usr/bin/env bash
exec "${SCRIPT_DIR}/.venv/bin/python" "${SCRIPT_DIR}/rk61_app.py" "\$@"
EOF
chmod +x "${BIN_PATH}"

cat > "${DESKTOP_PATH}" <<EOF
[Desktop Entry]
Type=Application
Name=RK61 RGB Studio
Comment=Per-Key RGB, Music Reactive & Animation Studio for Royal Kludge RK61
Exec=${BIN_PATH}
Terminal=false
Categories=Utility;HardwareSettings;
Keywords=RK61;RGB;Keyboard;Audio;
EOF
chmod 644 "${DESKTOP_PATH}"

echo "[+] Installed! Launch with: ${BIN_PATH}"
echo "[*] Optional: enable passwordless USB HID streaming with:"
echo "    pkexec /usr/bin/python3 \"${SCRIPT_DIR}/rk61_hid.py\" --install-udev 258a 00e1"
