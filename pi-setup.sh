#!/usr/bin/env bash
# =============================================================================
# pi-setup.sh — Raspberry Pi 5 setup for drive-manifest hasher
#
# Run as your normal user (paul), NOT as root.
# Tested on Raspberry Pi OS Bookworm (64-bit), 2024+.
#
# What this does:
#   1. System packages (git, curl, usbutils)
#   2. nvm + Node.js LTS
#   3. Clone drive-manifest repo
#   4. npm install
#   5. Write .env template
#   6. Install and enable systemd service
#   7. Print next-step instructions
#
# Usage:
#   chmod +x pi-setup.sh
#   ./pi-setup.sh
# =============================================================================

set -euo pipefail

REPO_URL="https://github.com/youruser/drive-manifest.git"   # ← update this
REPO_DIR="$HOME/drive-manifest"
SERVICE_NAME="drive-hasher"
SERVICE_SRC="$(dirname "$0")/systemd/drive-hasher.service"
SERVICE_DEST="/etc/systemd/system/${SERVICE_NAME}.service"

# ── Colours ───────────────────────────────────────────────────────────────────
GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info()    { echo -e "${GREEN}▶ $*${NC}"; }
warn()    { echo -e "${YELLOW}⚠  $*${NC}"; }
section() { echo -e "\n${GREEN}══════════════════════════════════════${NC}"; echo -e "${GREEN}  $*${NC}"; echo -e "${GREEN}══════════════════════════════════════${NC}"; }

# ── Preflight ─────────────────────────────────────────────────────────────────
section "Preflight checks"

if [[ $EUID -eq 0 ]]; then
  echo -e "${RED}❌ Do not run as root. Run as your normal user.${NC}"
  exit 1
fi

info "Running as: $(whoami) on $(hostname)"
info "Home: $HOME"

# ── 1. System packages ────────────────────────────────────────────────────────
section "1. System packages"
sudo apt-get update -qq
sudo apt-get install -y git curl usbutils lsblk
info "System packages OK"

# ── 2. nvm + Node.js ─────────────────────────────────────────────────────────
section "2. nvm + Node.js LTS"

if [[ ! -d "$HOME/.nvm" ]]; then
  info "Installing nvm…"
  curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.1/install.sh | bash
else
  info "nvm already installed"
fi

# Source nvm for this script
export NVM_DIR="$HOME/.nvm"
# shellcheck source=/dev/null
[[ -s "$NVM_DIR/nvm.sh" ]] && source "$NVM_DIR/nvm.sh"

info "Installing Node.js LTS…"
nvm install --lts
nvm use --lts
nvm alias default lts/*

NODE_PATH="$(which node)"
info "Node: $NODE_PATH  ($(node --version))"
info "npm: $(npm --version)"

# ── 3. Clone repo ─────────────────────────────────────────────────────────────
section "3. Clone drive-manifest"

if [[ -d "$REPO_DIR" ]]; then
  warn "Repo already exists at $REPO_DIR — pulling latest instead"
  git -C "$REPO_DIR" pull
else
  info "Cloning $REPO_URL → $REPO_DIR"
  git clone "$REPO_URL" "$REPO_DIR"
fi

# ── 4. npm install ────────────────────────────────────────────────────────────
section "4. npm install"
cd "$REPO_DIR"
npm install
info "Dependencies installed"

# ── 5. .env template ─────────────────────────────────────────────────────────
section "5. .env template"
ENV_FILE="$REPO_DIR/.env"

if [[ -f "$ENV_FILE" ]]; then
  warn ".env already exists — not overwriting. Check it manually."
else
  cat > "$ENV_FILE" << 'ENV'
# Drive Manifest — environment variables
# Fill in both values before starting the hasher service.

# From: Supabase dashboard → Settings → API → Project URL
SUPABASE_URL=https://your-project-ref.supabase.co

# From: Supabase dashboard → Settings → API → service_role key
# Keep this secret — it bypasses Row Level Security.
SUPABASE_SERVICE_KEY=your-service-role-key-here
ENV

  chmod 600 "$ENV_FILE"
  warn ".env written with placeholder values. Edit it now:"
  warn "  nano $ENV_FILE"
fi

# ── 6. systemd service ───────────────────────────────────────────────────────
section "6. systemd service"

# Patch the Node path in the service file to match what nvm just installed
PATCHED_SERVICE="/tmp/${SERVICE_NAME}.service"
sed "s|/home/paul/.nvm/versions/node/v22.13.1/bin/node|${NODE_PATH}|g" \
    "$SERVICE_SRC" > "$PATCHED_SERVICE"

# Also patch the User= line to match the current user
sed -i "s|^User=paul|User=$(whoami)|g" "$PATCHED_SERVICE"

# And the WorkingDirectory
sed -i "s|/home/paul/drive-manifest|${REPO_DIR}|g" "$PATCHED_SERVICE"
sed -i "s|/home/paul/drive-manifest/.env|${REPO_DIR}/.env|g" "$PATCHED_SERVICE"

info "Installing service to $SERVICE_DEST"
sudo cp "$PATCHED_SERVICE" "$SERVICE_DEST"
sudo systemctl daemon-reload
sudo systemctl enable "$SERVICE_NAME"
info "Service enabled (will start on boot)"

# ── 7. Summary ────────────────────────────────────────────────────────────────
section "Setup complete"

echo ""
echo "  Next steps:"
echo ""
echo "  1. Fill in your Supabase credentials:"
echo "     nano $ENV_FILE"
echo ""
echo "  2. Plug in a drive and verify it mounts:"
echo "     lsblk -o NAME,FSTYPE,SIZE,MOUNTPOINT,LABEL"
echo "     sudo mount /dev/sdXN /mnt/drives/LABEL   (if not auto-mounted)"
echo ""
echo "  3. Run an ingest pass from your Mac first (or on the Pi if you prefer):"
echo "     node $REPO_DIR/src/ingest.mjs --mount /mnt/drives/LABEL"
echo ""
echo "  4. Start the hasher service:"
echo "     sudo systemctl start $SERVICE_NAME"
echo "     journalctl -u $SERVICE_NAME -f"
echo ""
echo "  5. Check status any time:"
echo "     sudo systemctl status $SERVICE_NAME"
echo ""
echo "  Node path used: $NODE_PATH"
echo "  Repo:           $REPO_DIR"
echo "  Service unit:   $SERVICE_DEST"
echo ""
