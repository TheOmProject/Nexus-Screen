# Nexus Screen v0.2.0-beta.7

---

## What's Fixed

### Tool changers (StealthChanger / klipper-toolchanger)

Readings and actions now follow the **mounted tool** (`toolhead.extruder`) instead of always using
T0's `extruder`:

- Nozzle temperature (top bar, Home, Temperature, Filament, Extruder), `can_extrude`, pressure
  advance and per-extruder extrusion limits
- Temperature presets heat the mounted tool and the bed — never a docked tool
- Filament load/unload heats the mounted tool; a tool change while heating cancels the job without
  extruding
- With no tool mounted, nozzle actions are disabled; tool selection stays available
- Tool nozzles are labelled "Nozzle T2", and the keypad no longer crashes for `extruder1…N`
- Tools are read from their real `tool Tn` objects (current klipper-toolchanger reports
  `tool_names: ["tool T0", …]`), so each tool's own extruder and part fan are used and names show as
  "T0" instead of "tool T0"

Single-extruder printers behave exactly as before.

### "Print Failed" is not a Klipper error

A print that ends with an error while Klipper stays ready (for example a tool-detection macro that
aborts the job) is shown as **Print Failed** with the print's message. It no longer opens the
"Klipper reported an error / Restart Klipper" dialog or locks the controls until the next print.
Klipper shutdown and startup are unchanged: motion, heaters and tool changes stay locked and only
recovery actions are offered.

### Connection robustness

- Capability queries (registered G-code, configuration) are retried with backoff instead of
  staying empty after one timeout
- When Moonraker stops answering, the open screen greys its controls and nothing is sent; after
  reconnecting, objects, capabilities and the full status are read again
- "Klippy Disconnected" (Moonraker up, Klipper down) is shown with Moonraker's own message
- One journal line per connection / Klipper state change

### Clearer greyed-out controls

The top bar shows `· View only` when printer commands are disabled (the default), and the Control
page says why controls are unavailable: disconnected, view-only, Klipper not ready, or still
reading printer capabilities.

---

## Upgrade from v0.2.0-beta.6

Stop any print first. Updating restarts only `nexus-screen` and sends nothing to the printer.

```bash
cd ~/nexus-screen
git fetch --tags
git checkout main && git pull --ff-only
sudo systemctl restart nexus-screen
journalctl -u nexus-screen -b -n 20     # expect "nexus: moonraker: connected to Moonraker"
```

Moonraker Update Manager (`[update_manager nexus-screen]`, `primary_branch: main`) offers the same
update.

The install mode is kept: a view-only install stays view-only. To enable printer commands, see
`docs/TROUBLESHOOTING.md` → "Printer commands not working / controls greyed out".

## Rollback

```bash
cd ~/nexus-screen
git checkout v0.2.0-beta.6          # or the commit you were on: git reflog
sudo systemctl restart nexus-screen
```

To return to the update branch later: `git checkout main && git pull --ff-only`.

## Chamber, lighting and per-tool temperatures

- The Chamber reading appears only when the printer has a chamber sensor (custom names such as
  `temperature_sensor Chamber_Temp` are recognised).
- Lights on output_pins (for example a chamber `caselight` on a MOSFET) appear in Lighting with brightness
  (PWM) or on/off control.
- Home shows each tool's own temperature in the StealthChanger section.

## Nexus Video, Nexus Sounds and update order

- Update **Nexus Screen first**, then Nexus Video 0.1.2. Nexus Screen declares `HANDOVER_PROTOCOL = 2`;
  Nexus Video 0.1.2 checks it at every boot and, with an older Nexus Screen, skips the animation instead of
  drawing over the UI. Either order is therefore safe; only the animation waits for Nexus Screen.
- Nexus Screen starts whatever state Nexus Video is in (not installed, crashed, stale `player.pid`, a
  player that ignores the hand-over).
- Nexus Sounds is independent of both.
- Moonraker does not restart Nexus Screen after an update: `sudo systemctl restart nexus-screen` or reboot.
- If you installed a pre-release build of beta.7 by hand and Moonraker reports *would clobber existing tag*,
  delete the local tag once: `git -C ~/nexus-screen tag -d v0.2.0-beta.7`, then update again.

## Known issues and limitations

- The chamber, output_pin light and per-tool temperature changes are validated in simulation and on a
  single-extruder printer; on a tool changer they await field confirmation.
- 64-bit kernel with a 32-bit (armhf) OS runs, but is not a validated configuration; the installer warns.
- Webcam and Timelapse screens are placeholders.
