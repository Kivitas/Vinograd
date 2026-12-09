# Panel menu: small display, four buttons, RJ45

`python3 tools/vinograd.py menu` (or `make panel`) is the on-device UI: a
dropdown-style command-line menu for a board on Ethernet with a small
display and four physical buttons.

## Buttons

| Button | Action |
|---|---|
| UP / DOWN | move the cursor (hold to repeat); in the number spinner, change the digit |
| SELECT | open / choose / commit a digit |
| BACK | go up one level / cancel / delete a digit; at the top level, quit |

Keyboard works too (arrows, Enter, Backspace, or `w s e b`, `q` quits).
GPIO buttons: `--gpio up=5,down=6,select=13,back=19` or `--gpio auto`
(loads `nav` pins from `config/panel.json`; sysfs, active-low with
pull-ups, genuinely debounced: a press shorter than the debounce window is
noise and never fires; `--gpio-base N` adds an offset for kernels whose sysfs
numbers start at the gpiochip base, see `/sys/class/gpio/gpiochip*/base`).
`--size 20x4` emulates a small character panel (min 16x2); without it the
menu fits the terminal. `--plain` prints frames, used by the tests and SSH
without a tty.

## Menus

- **Map**: Browse online (continent > country > region, live Geofabrik index
  with size confirm and a progress bar; BACK pauses and keeps the `.part`
  so the next try resumes), Downloaded maps (load or delete to free disk;
  paused downloads are listed with `~` and can be resumed), Bundled world
  (offline), Use current index, Refresh map list. Only the extract you
  choose is downloaded; the planet is not offered. Extracts over 300 MB
  offer to index just an area (10-200 km around your anchor), which gives a
  smaller, faster-to-query index (indexing time itself is dominated by
  reading the file, ~10 MB/s per core); indexing the whole file is still
  one choice away. A load builds a fresh index and swaps
  it in only on success, so a failed load never destroys the working map.
- **Mission**: anchor (named place with category filtering and elevation `ele_m` display, map centre, or digit
  spinner), duration, guidance, interlock profile, ARM switch, output
  backend, then RUN MISSION. Nothing is gated: a hardware backend runs
  immediately; the title shows `HW OUT` and the result repeats it. If no
  device is attached the run reports that error instead of pretending.
- **Network**: link state and speed of the RJ45 port, IP, internet check,
  catalogue source (network / cache / builtin).
- **Hardware**: auto-detected serial port dropdown (`/dev/ttyUSB*`,
  `/dev/ttyACM*`, `/dev/ttyAMA*`, `/dev/serial/by-id/*`), config & pin
  bench-check, one-press safe-frame probe, and **Monitor peripherals** (live telemetry screen streaming sensor distances, temperature, pressure, IMU acceleration, button states, and CRC error counts).
- **About / safety**: the experiment warning and license.


Settings (anchor, duration, interlocks, backend, serial port, map label)
are saved atomically to `storage/panel_settings.json` so they survive a
reboot.

Offline: the catalogue is cached for a week in `maps/catalog.json`; without a
cache the menu falls back to a short built-in list, and the bundled world
needs no network at all.

## Inspiration

Geofabrik's regional extract hierarchy and `index-v1` catalogue; the
four-button list/confirm pattern of embedded character-LCD UIs.

## Download robustness

- Interrupted downloads resume (HTTP Range); a `.part` that is already
  complete (server answers 416) is verified and finished, not looped on.
- A resumed file whose MD5 does not match (upstream republished the extract
  meanwhile) is discarded and fetched again from zero once.
- A stream that ends early is an error and the `.part` is kept; data is
  fsynced before the atomic rename, so power loss never leaves a bad map.
- Low disk space is reported before the download (you may still try).
