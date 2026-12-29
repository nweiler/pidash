#!/usr/bin/env bash
set -euo pipefail

# Install pidash onto Raspberry Pi OS Lite and configure it to boot on tty1
# under multi-user.target (formerly SysVinit runlevel 3).

if [[ "${EUID}" -ne 0 ]]; then
  echo "Please run as root: sudo $0" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
INSTALL_DIR="/opt/pidash"
CONFIG_DIR="/etc/pidash"
CACHE_DIR="/var/cache/pidash"

# Check Python >= 3.11 (standard on Raspberry Pi OS Bookworm and newer)
if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
  echo "Error: Python 3.11+ is required (found $(python3 --version))." >&2
  exit 1
fi

echo "[1/6] Creating dedicated 'pidash' system user (tty + video groups)..."
if ! id -u pidash >/dev/null 2>&1; then
  useradd --system --no-create-home --shell /usr/sbin/nologin --groups tty,video pidash
else
  usermod -aG tty,video pidash
fi

echo "[2/6] Checking Pillow & clean sans-serif fonts for TrueType /dev/fb0 rendering..."
if ! python3 -c 'import PIL' >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    apt-get update -qq
    apt-get install -y -qq python3-pil fonts-liberation || true
  else
    echo "  Note: python3-pil not found; pidash will fall back to curses mode."
  fi
fi

echo "[3/6] Installing application files to ${INSTALL_DIR}..."
mkdir -p "${INSTALL_DIR}" "${CONFIG_DIR}" "${CACHE_DIR}"
rm -rf "${INSTALL_DIR}/pidash"
cp -r "${REPO_DIR}/pidash" "${INSTALL_DIR}/pidash"
cp "${REPO_DIR}/README.md" "${INSTALL_DIR}/README.md"
cp "${REPO_DIR}/config.example.toml" "${INSTALL_DIR}/config.example.toml"
chown -R root:root "${INSTALL_DIR}"
chown -R pidash:tty "${CACHE_DIR}"
chmod 750 "${CACHE_DIR}"

echo "[4/6] Setting up ${CONFIG_DIR}/config.toml..."
if [[ ! -f "${CONFIG_DIR}/config.toml" ]]; then
  sed 's|cache_dir = "~/.cache/pidash"|cache_dir = "/var/cache/pidash"|' \
    "${REPO_DIR}/config.example.toml" > "${CONFIG_DIR}/config.toml"
  chown root:tty "${CONFIG_DIR}/config.toml"
  chmod 640 "${CONFIG_DIR}/config.toml"
  echo "  Created ${CONFIG_DIR}/config.toml (edit it to add your location & iCal URLs)."
else
  echo "  Keeping existing ${CONFIG_DIR}/config.toml."
fi

echo "[5/6] Installing systemd unit for multi-user.target on tty1..."
cp "${REPO_DIR}/deploy/pidash.service" /etc/systemd/system/pidash.service
systemctl daemon-reload
systemctl set-default multi-user.target
systemctl disable getty@tty1.service || true
systemctl enable pidash.service

echo "[6/6] Verifying configuration..."
python3 -c "import sys; sys.path.insert(0, '${INSTALL_DIR}'); from pidash.cli import main; raise SystemExit(main(['--check-config', '--config', '${CONFIG_DIR}/config.toml']))"

cat <<'EOF'

Installation complete!

Next steps on your Raspberry Pi:
  1. Edit your config (weather location & Google/Apple iCal URLs):
       sudo nano /etc/pidash/config.toml

  2. (Recommended for 1080p HDMI displays) Pick a large crisp console font:
       sudo dpkg-reconfigure console-setup
     Choose: UTF-8 -> Guess optimal character set -> Terminus -> 16x32 (gives ~120x33)
     or 12x24 (gives ~160x45).

  3. (Recommended) Prevent kernel console blanking by adding `consoleblank=0`
     to the end of the single line in /boot/firmware/cmdline.txt (or /boot/cmdline.txt).

  4. Start the dashboard immediately (or reboot):
       sudo systemctl stop getty@tty1.service
       sudo systemctl start pidash.service

  Tip: tty2-tty6 (Ctrl+Alt+F2) and SSH remain available for administration.
       Inspect logs anytime with: journalctl -u pidash -f
EOF
