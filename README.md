# zero-remote

Native **Universal IR Remote Controller** for the **M5Stack CardputerZero** (Raspberry Pi CM0, 320×170 display, 46-key keyboard, built-in IR TX on GPIO 12 & IR RX on GPIO 13).

Organize every IR device across **Houses → Rooms → Devices**, pair mini-split ACs with 108 bundled protocols, or clone any OEM remote on the spot using the built-in IR learner.

## Features

- **House → Room → Device Hierarchy**: Create, rename, and delete multiple Houses, Rooms, AC units, and Custom IR devices (TVs, soundbars, fans, projectors) directly on the CardputerZero.
- **Ultra-Light `curses` TUI**: Zero heavy GUI dependencies, <5 MB RAM, instant boot, layout-safe down to `32×9` characters for the 1.9" 320×170 screen and SSH.
- **Built-in IR Learner (`L`)**: Captures raw 38 kHz frames over `/dev/lirc0` (`gpio-ir` RX on GPIO 13) with **live Test-Send (`T`)** before saving. Works for custom buttons and per-state AC overrides (`Off`, `Cool 68–76°F`, `Heat 68–74°F`, `Fan`).
- **Built-in AC Protocol Scanner (`S`)**: Ships with **108 clean synthetic AC protocol packs** (`IRremoteESP8266` + `HeatpumpIR`: Coolix, Midea, Gree, Electra, TCL, Mitsubishi, Daikin, Fujitsu, LG, Haier, Samsung, Panasonic, Toshiba, Hitachi, Kelon, Carrier, and more). Step through candidates (`Space`) or auto-scan (`A`), then lock (`Y`) straight to the room's AC.
- **Crystal-Locked Hardware PWM0 38 kHz TX (`pwm_ir_send`)**: Drives BCM2835 hardware `pwmchip0/pwm0` directly on GPIO 12—eliminating software bit-bang jitter from `gpio-ir-tx` and working around the Linux 6.18 `pwm-ir-tx` silent-TX kernel regression (`raspberrypi/linux#7678`), with automatic `ir-ctl` fallback.

## Quick Install (CardputerZero)

```bash
git clone https://github.com/dreamwayexpress/zero-remote.git
cd zero-remote
./install.sh --setup-pwm
```

> If you already have `pwmchip0/pwm0` or LIRC TX configured, omit `--setup-pwm` and run `./install.sh`. If `--setup-pwm` updates `/boot/firmware/config.txt`, reboot once so hardware `pwmchip0` activates on GPIO 12.

Launch anytime with:

```bash
source ~/.bashrc
remote
```

## Keyboard Controls

### Navigation (Houses / Rooms / Devices)
| Key | Action |
| --- | --- |
| `↑`/`↓` or `K`/`J` | Move selection |
| `Enter` / `Space` / `→` | Open House / Room / Device |
| `A` | Add House / Room / Device |
| `E` | Rename selected item (`Ctrl-U` clears text) |
| `X` | Delete selected item (with confirmation) |
| `H` | Switch / manage Houses |
| `B` / `Esc` / `←` | Go back one level |
| `D` | Toggle IR carrier duty cycle (`50%` / `33%`) |
| `Q` | Quit |

### Custom IR Device (TV / Audio / Fan)
| Key | Action |
| --- | --- |
| `L` or `A` | Learn new IR button from OEM remote (`T` to Test-Send, `Y`/`Enter` to Save, `R` to retry) |
| `1`–`9` | Quick-fire buttons 1–9 |
| `Space` / `Enter` | Fire selected button |
| `E` / `X` | Rename / Delete button |

### AC / Mini-Split Control & Scanner
| Key | Action |
| --- | --- |
| `S` | Open AC Protocol Scanner (`Space` next & blast, `A` auto-scan, `O` test Off, `T` RX loopback test, `Y` lock protocol) |
| `L` | Learn/override an AC state slot (`Off`, `Cool 68–76°F`, `Heat 68–74°F`, `Fan`) |
| `O` | Power Off |
| `C` / `H` / `F` | Cool / Heat / Fan mode |
| `+` / `-` or `1`–`5` | Adjust temperature |

## Architecture

```text
zero-remote/
├── remote.py          # Compact curses TUI (Houses -> Rooms -> Devices -> Control/Scanner/Learner)
├── store.py           # Atomic JSON database (data/home.json) & learned signal writer
├── ir_engine.py       # Hardware PWM0 TX, ir-ctl fallback, line-buffered /dev/lirc* RX learner
├── pwm_ir_send.c      # C hardware PWM0 38 kHz IR blaster (sysfs pwmchip0/pwm0 + clock_nanosleep)
├── ac_packs.tar.gz    # 108 prioritized AC protocol packs (IRremoteESP8266 + HeatpumpIR)
├── install.sh         # Installer & optional CardputerZero PWM0 boot setup
└── systemd/           # Boot-time pwmchip0/pwm0 export & Linux 6.18 pwm_ir_tx blacklist
```

## Diagnostics & Dry-Run

```bash
python3 remote.py --check     # Verify DB, AC packs, TX backend, and RX device
python3 remote.py --dry-run   # Test UI without transmitting real IR
```

## Credits & License

AC protocol packs were generated from open-source protocol implementations in [IRremoteESP8266](https://github.com/crankyoldgit/IRremoteESP8266) and [HeatpumpIR](https://github.com/ToniA/arduino-heatpumpir).

Released under the [MIT License](LICENSE).
