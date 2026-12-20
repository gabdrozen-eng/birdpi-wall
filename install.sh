#!/usr/bin/env bash
# Installs the BirdPi Wall dashboard next to BirdNET-Pi.
# Run it on the Pi, from this folder, as the user that runs BirdNET-Pi:   bash install.sh
# It only reads BirdNET-Pi's database and does not change BirdNET-Pi or Caddy.
set -euo pipefail

PORT="${BIRDPI_PORT:-8090}"
SRC="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/birdpi-wall"
DB="${BIRDPI_DB:-$HOME/BirdNET-Pi/scripts/birds.db}"

if [ "$(uname)" = "Darwin" ]; then
  echo "This looks like your Mac, not the Pi. First connect to the Pi with:  ssh birdpi@birdpi.local" >&2
  echo "then run the install line again in that window." >&2
  exit 1
fi
if [ "$(id -u)" -eq 0 ]; then
  echo "Please run this as your normal user (the one that runs BirdNET-Pi), not with sudo." >&2
  exit 1
fi
if [ ! -f "$DB" ]; then
  echo "Can't find the BirdNET-Pi database at $DB" >&2
  echo "If it's somewhere else, run:  BIRDPI_DB=/path/to/birds.db bash install.sh" >&2
  exit 1
fi
command -v python3 >/dev/null || { echo "python3 is missing (it ships with BirdNET-Pi, so this is unexpected)." >&2; exit 1; }

echo "Copying files to $DEST"
mkdir -p "$DEST/static" "$DEST/cache"
cp "$SRC/server.py" "$SRC/wingspan_core.txt" "$DEST/"
cp -r "$SRC/static/." "$DEST/static/"

echo "Creating the birdpi-wall service (needs your password for sudo)"
sudo tee /etc/systemd/system/birdpi-wall.service >/dev/null <<UNIT
[Unit]
Description=BirdPi Wall (read-only bird dashboard)
After=network-online.target
Wants=network-online.target

[Service]
User=$USER
WorkingDirectory=$DEST
Environment=BIRDPI_DB=$DB
Environment=BIRDPI_PORT=$PORT
Environment=BIRDPI_NEW_DAYS=7
Environment=BIRDPI_RARE_MAX_DAYS=3
Environment=BIRDPI_QUIET_MINUTES=15
ExecStart=/usr/bin/env python3 $DEST/server.py
Restart=always
RestartSec=5
Nice=10

[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable birdpi-wall.service
sudo systemctl restart birdpi-wall.service   # restart so updates take effect
sleep 2
if curl -fs "http://localhost:$PORT/api/species?range=all" >/dev/null; then
  echo
  echo "Done! Open this on the iPad:  http://$(hostname).local:$PORT"
  echo "   (or by IP address:         http://$(hostname -I | awk '{print $1}'):$PORT)"
  echo "Photos download in the background over the next few minutes."
else
  echo "The service didn't answer yet. See what happened with:  journalctl -u birdpi-wall -n 30" >&2
  exit 1
fi
