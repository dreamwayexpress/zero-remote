#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SETUP_PWM=0

for arg in "$@"; do
  case "$arg" in
    --setup-pwm) SETUP_PWM=1 ;;
    -h|--help)
      echo "Usage: ./install.sh [--setup-pwm]"
      echo "  --setup-pwm  Configure BCM2835 hardware PWM0 on GPIO 12 + boot systemd service (requires sudo)"
      exit 0
      ;;
  esac
done

echo "==> Installing zero-remote in $REPO_DIR"

# 1. Check dependencies
MISSING=()
command -v ir-ctl >/dev/null 2>&1 || MISSING+=(v4l-utils)
command -v gcc >/dev/null 2>&1 || MISSING+=(gcc)
if [ "${#MISSING[@]}" -gt 0 ]; then
  echo "==> Installing system packages: ${MISSING[*]}"
  sudo apt-get update -qq
  sudo apt-get install -y "${MISSING[@]}"
fi

# 2. Extract bundled AC protocol packs
mkdir -p "$REPO_DIR/ac_packs" "$REPO_DIR/data" "$REPO_DIR/learned"
if [ -f "$REPO_DIR/ac_packs.tar.gz" ]; then
  echo "==> Extracting 108 bundled AC protocol packs..."
  tar -xzf "$REPO_DIR/ac_packs.tar.gz" -C "$REPO_DIR/ac_packs"
fi

# 3. Compile hardware PWM0 38 kHz transmitter
echo "==> Compiling pwm_ir_send..."
gcc -O2 -Wall -o "$REPO_DIR/pwm_ir_send" "$REPO_DIR/pwm_ir_send.c"
chmod +x "$REPO_DIR/pwm_ir_send" "$REPO_DIR/remote.py"

# 4. Optional: Configure CardputerZero hardware PWM0 on GPIO 12
if [ "$SETUP_PWM" -eq 1 ]; then
  echo "==> Configuring hardware PWM0 on GPIO 12 (CardputerZero)..."
  BOOT_CFG="/boot/firmware/config.txt"
  [ -f "$BOOT_CFG" ] || BOOT_CFG="/boot/config.txt"

  if [ -f "$BOOT_CFG" ]; then
    sudo cp -n "$BOOT_CFG" "${BOOT_CFG}.bak-zero-remote"
    if grep -q '^dtoverlay=gpio-ir-tx' "$BOOT_CFG"; then
      sudo sed -i 's/^dtoverlay=gpio-ir-tx.*/dtoverlay=pwm-ir-tx,gpio_pin=12,func=4/' "$BOOT_CFG"
      echo "    Switched gpio-ir-tx -> pwm-ir-tx,gpio_pin=12,func=4 in $BOOT_CFG"
    elif ! grep -q '^dtoverlay=pwm-ir-tx' "$BOOT_CFG"; then
      echo "dtoverlay=pwm-ir-tx,gpio_pin=12,func=4" | sudo tee -a "$BOOT_CFG" >/dev/null
      echo "    Added pwm-ir-tx,gpio_pin=12,func=4 to $BOOT_CFG"
    fi
  fi

  sudo install -m 644 "$REPO_DIR/systemd/blacklist-pwm-ir-tx.conf" /etc/modprobe.d/blacklist-pwm-ir-tx.conf
  sudo install -m 755 "$REPO_DIR/systemd/pwm-ir-init.sh" /usr/local/sbin/pwm-ir-init.sh
  sudo install -m 644 "$REPO_DIR/systemd/pwm-ir-init.service" /etc/systemd/system/pwm-ir-init.service
  sudo systemctl daemon-reload
  sudo systemctl enable pwm-ir-init.service
  sudo usermod -aG video "$USER" || true
  if [ -d /sys/class/pwm/pwmchip0 ]; then
    sudo systemctl start pwm-ir-init.service || true
  else
    echo "    NOTE: Reboot required to activate pwmchip0 on GPIO 12."
  fi
fi

# 5. Add shell alias
if ! grep -q 'alias remote=' "$HOME/.bashrc" 2>/dev/null; then
  printf '\n# CardputerZero Universal IR Remote (zero-remote)\nalias remote="python3 %s/remote.py"\n' "$REPO_DIR" >> "$HOME/.bashrc"
  echo "==> Added 'remote' alias to ~/.bashrc"
fi

echo "==> Running self-check..."
python3 "$REPO_DIR/remote.py" --check
echo "Done! Run: source ~/.bashrc && remote"
