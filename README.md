# BirdPi Wall

A friendly, full-screen bird dashboard for an always-on iPad, running next to BirdNET-Pi.

- Reads BirdNET-Pi's `birds.db` read-only. It never changes BirdNET-Pi, its web page or Caddy.
- Runs on its own port: `http://<your-pi>.local:8090`
- Tabs: Today, Past Week, Past Month, All Time. One photo tile per species.
- **Wingspan** tab: all 170 birds from the Wingspan base game as cards, with habitat colours and wingspan in cm. Birds BirdNET-Pi has heard get a gold **COLLECTED** ribbon and the date first heard (mm/dd/yy); the rest are greyed out. Filter by collected / still to find and by habitat.
- **NEW!** (big gold tile): a species whose first detection ever was in the last 7 days.
- **★ Rare** (blue outline): a species heard on 3 or fewer days in total.
- **Just heard**: when a bird arrives, a banner drops in for 6 seconds with its photo, name, time and how sure BirdNET is, and its tile pulses green. Tap the banner to hear it. A bird only "arrives" after 15 quiet minutes, so one calling nonstop from a tree gets one banner, not hundreds; its repeat calls just give the tile a soft ring.
- Photos come from Wikipedia (or Flickr if BirdNET-Pi is set to Flickr and has a key), downloaded once and kept in `~/birdpi-wall/cache`.
- Refreshes every 2 minutes, slowly scrolls when there are more birds than fit, and returns to "Today" after 5 idle minutes.

## Install (on the Pi)

1. On the BirdNET-Pi web page, open **Tools > Web Terminal** (or SSH into the Pi) and paste:

   ```
   cd ~ && curl -fsSL https://github.com/gabdrozen-eng/birdpi-wall/archive/refs/heads/main.tar.gz | tar xz && cd birdpi-wall-main && bash install.sh
   ```

   It asks for the Pi's password once (for `sudo`). Run the same line again later to update.
2. Open the address it prints on the iPad, e.g. `http://birdpi.local:8090`.

Remove it any time with `bash uninstall.sh`.

## Settings

Edit `/etc/systemd/system/birdpi-wall.service`, then `sudo systemctl restart birdpi-wall`:

| Setting | Default | Meaning |
|---|---|---|
| `BIRDPI_PORT` | 8090 | Port the dashboard listens on |
| `BIRDPI_NEW_DAYS` | 7 | How many days a first-ever bird stays NEW |
| `BIRDPI_RARE_MAX_DAYS` | 3 | Heard on this many days or fewer = rare |
| `BIRDPI_MIN_CONFIDENCE` | 0 | Extra confidence filter on top of BirdNET-Pi's own |
| `BIRDPI_QUIET_MINUTES` | 15 | A bird must be quiet this long before it gets a new "just heard" banner |

Page options (add to the address): `?rotate=60` cycles the tabs every 60 seconds, `?home=week` makes "Past Week" the resting tab, `?refresh=300` refreshes every 5 minutes, `?heard=20` checks for just-heard birds every 20 seconds (the default).

## iPad kiosk setup

1. Open the address in Safari, tap Share, then **Add to Home Screen**. Open it from the new icon (it runs full screen).
2. Settings > Display & Brightness > Auto-Lock > **Never**. Keep the iPad plugged in.
3. Optional, to lock it to this one app: Settings > Accessibility > **Guided Access** on, then open the dashboard and triple-click the top (or home) button.
