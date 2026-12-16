#!/usr/bin/env bash
# Removes BirdPi Wall. BirdNET-Pi itself is not touched.
set -eu
sudo systemctl disable --now birdpi-wall.service 2>/dev/null || true
sudo rm -f /etc/systemd/system/birdpi-wall.service
sudo systemctl daemon-reload
rm -rf "$HOME/birdpi-wall"
echo "BirdPi Wall removed."
