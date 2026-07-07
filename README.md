# Pi Hasher — Raspberry Pi 5 setup for drive-manifest

Three files to deploy the hasher as a dedicated background service on a Pi 5.

---

## Files

```
src/hasher.mjs                 ← Updated hasher (replaces your existing one)
scripts/pi-setup.sh            ← Run once on the Pi to bootstrap everything
systemd/drive-hasher.service   ← systemd unit (pi-setup.sh installs this)
```

---

## New in hasher.mjs

The only change from the previous version is three new flags:

| Flag | Default | Purpose |
|---|---|---|
| `--loop` | off | Run continuously instead of one pass |
| `--loop-interval <s>` | 300 | Sleep between batches when work is available |
| `--loop-idle <s>` | 600 | Sleep when queue is empty before checking again |

All existing flags (`--drive`, `--batch`, `--priority`, `--dry-run`, etc.) are unchanged.

**Single-shot mode** (existing behaviour, unchanged):
```bash
node src/hasher.mjs --drive "My Passport" --batch 100
```

**Loop mode** (for the Pi service):
```bash
node src/hasher.mjs --loop --batch 100 --loop-interval 300
```

---

## Pi setup (one-time)

```bash
# On the Pi, after SSH in:
chmod +x scripts/pi-setup.sh
./scripts/pi-setup.sh

# Then fill in Supabase credentials:
nano ~/drive-manifest/.env

# Start the service:
sudo systemctl start drive-hasher
journalctl -u drive-hasher -f
```

---

## Drive mounting

The Pi will need drives mounted at predictable paths. The simplest approach
for external USB drives on Pi OS Bookworm is to let udisks2 auto-mount them
(it will under `/media/paul/LABEL`), or add entries to `/etc/fstab` for drives
you use regularly.

Check what's mounted after plugging in:
```bash
lsblk -o NAME,FSTYPE,SIZE,MOUNTPOINT,LABEL
```

The `hash_queue` view only serves files whose `path` exists on this machine,
so if a drive isn't mounted its files are simply skipped (logged as "not
accessible") and retried next batch.

---

## Service management

```bash
sudo systemctl status drive-hasher      # current state
sudo systemctl stop drive-hasher        # graceful stop (waits for current batch)
sudo systemctl restart drive-hasher     # restart
journalctl -u drive-hasher -f           # live log tail
journalctl -u drive-hasher --since today  # today's log
```

---

## One thing to update in pi-setup.sh

Before running, set your actual GitHub repo URL at the top of the script:

```bash
REPO_URL="https://github.com/youruser/drive-manifest.git"
```
