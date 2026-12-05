<div align="center">

```text
╭─────────────────────────────────────────────────────────────────────────────╮
│                                                                             │
│   ███╗   ██╗ ██████╗      ██╗   ██╗██╗                                      │
│   ████╗  ██║██╔════╝      ██║   ██║██║    MONOSPACE PRECISION               │
│   ██╔██╗ ██║██║     █████╗██║   ██║██║    WAYLAND LAYER-SHELL               │
│   ██║╚██╗██║██║     ╚════╝██║   ██║██║    ZERO BLOAT ENGINE                 │
│   ██║ ╚████║╚██████╗      ╚██████╔╝██║                                      │
│   ╚═╝  ╚═══╝ ╚═════╝       ╚═════╝ ╚═╝    [● ONLINE]  [✓ PARAMETRIC]        │
│                                                                             │
╰─────────────────────────────────────────────────────────────────────────────╯
```

### *An interface for everyone. Engineered for the few.*

[![Wayland](https://img.shields.io/badge/Wayland-7_Compositor_Packs-00f0ff?style=for-the-badge&labelColor=0b0c10&logo=wayland&logoColor=00f0ff)](#-modular-architecture)
[![Distros](https://img.shields.io/badge/Distros-Arch_%7C_Fedora_%7C_Debian-00ff73?style=for-the-badge&labelColor=0b0c10&logo=linux&logoColor=00ff73)](#-quick-start)
[![Renderer](https://img.shields.io/badge/Stack-GTK3_%2B_Cairo_%2B_Pango-ffeb19?style=for-the-badge&labelColor=0b0c10)](#-design-philosophy)
[![Zero Bloat](https://img.shields.io/badge/Python_Deps-Zero_PyPI_Packages-ff2a9d?style=for-the-badge&labelColor=0b0c10&logo=python&logoColor=ff2a9d)](#-quick-start)
[![Shader](https://img.shields.io/badge/nc--matrix-C11_%2B_OpenGL_%2F_EGL-8c9bba?style=for-the-badge&labelColor=0b0c10)](#-modular-architecture)

<br/>

> *"Terminal-grade density doesn't have to sacrifice ergonomics — and modern GUIs don't have to cost 800 MB of Chromium RAM."*

</div>

---

**NC-UI** is a high-density, keyboard-first **Control Center**, **Native Status Bar (`nc-bar`)**, and **Layer-Shell Popup & Resilience Suite** built in Python, C11, GTK3, Cairo, and Pango — with **zero external Python packages** and zero GNOME dependencies. Designed across screens from `12"` 720p laptops to `50"` 4K ultrawides via adaptive display scaling and hot-reloadable `EN | IT` localization.

---

## 🧭 Design Philosophy

> *"Most interfaces shout with color everywhere until nothing stands out. NC-UI whispers in graphite — so when Cyan, Emerald, or Crimson lights up, your eye lands on the truth in 50 ms."*

Governed by [`docs/golden-standard.md`](docs/golden-standard.md) and enforced statically by `dev/nc-audit`, every pixel resolves through **Four Orthogonal Channels**:

| Channel | Role | Mechanism |
| :--- | :--- | :--- |
| **1. Morphology** | Affordance at a glance | `[...]` = clickable control; `[✦ Opt]` / `[◇ Opt]` = state pills; `[↻ Val]` = cycler; `[✎ ..]` = input; `[-][####----][+]` = slider; `● STATE` = passive status |
| **2. Cairo Glow (`*_bg`)** | Active state & focus | Cap-height rounded highlights reserved strictly for active selections, focus, staged previews (`PREVIEW *`), and live alerts |
| **3. Semantic Palette** | Meaning via 7 axes | Zero hardcoded UI colors — everything adapts parametrically through 7 theme axes |
| **4. Box Geometry** | Spatial hierarchy | Ligature-free (`liga=0`) monospace grids, PUA auto-scaling, and continuous vector Cairo frames |

| Axis | Swatch | Role |
| :--- | :---: | :--- |
| `structure` | ![#43495c](https://img.shields.io/badge/%2343495c-Structure-43495c?style=flat-square) | Box frames, dividers, idle `[...]` brackets |
| `schema` | ![#8c9bba](https://img.shields.io/badge/%238c9bba-Schema-8c9bba?style=flat-square) | KV labels, headers, neutral actions |
| `inactive` | ![#5f657b](https://img.shields.io/badge/%235f657b-Inactive-5f657b?style=flat-square) | Unselected states, standby pills |
| `focus` | ![#ffffff](https://img.shields.io/badge/%23ffffff-Focus-ffffff?style=flat-square) | Titles, hovered controls, primary values |
| `intent` | ![#00f0ff](https://img.shields.io/badge/%2300f0ff-Intent-00f0ff?style=flat-square) | Active tab, cursor focus, live sliders |
| `vitality` | ![#00ff73](https://img.shields.io/badge/%2300ff73-Vitality-00ff73?style=flat-square) | Healthy telemetry (`ONLINE`), `[✓ Apply]` |
| `attention / interrupt / fault` | ![#ffeb19](https://img.shields.io/badge/%23ffeb19-Warn-ffeb19?style=flat-square) ![#ff2a9d](https://img.shields.io/badge/%23ff2a9d-Stop-ff2a9d?style=flat-square) ![#ff213f](https://img.shields.io/badge/%23ff213f-Fault-ff213f?style=flat-square) | Warnings, stop/remove actions, critical faults |

---

## 🎯 Visual Showcase

<p align="center"><b>✨ Attention to Detail — Cohesive Themes, Bar Pills &amp; Icon Scaling, Box Geometry &amp; Multi-Distro Support</b></p>

![NC-UI Attention to Detail Collage](assets/screenshots/showcase_00_craft_details.png)

> 4 built-in themes (`Cyberdeck`, `Arasaka Ops`, `Ghost Net`, `Matrix`), 4 bar pill shapes + 3 focus rings, live `70–160%` icon scaling, 5 `NC-Box` frame geometries, 6 Linux distros, 7 Wayland compositors, and 4 bootloaders + UEFI NVRAM.

---

<p align="center"><b>🎨 Parametric Theme &amp; 7-Axis Color Studio</b></p>

![NC-UI Theme Sandbox and 7-Axis Semantic Color Studio](assets/screenshots/showcase_01_theme.png)

> Live sandbox preview, surface opacity, radius sliders, instant presets (`Matrix`, `Cyberdeck`, `Arasaka`, `Ghost Net`), and per-axis palette studio.

---

<p align="center"><b>⊞ Native `nc-bar` Aesthetics &amp; Independent Icon Scaling</b></p>

![NC-UI Status Bar Aesthetics and Icon Scaling](assets/screenshots/showcase_02_bar.png)

> Pill geometry (`pill` / `rounded` / `sharp` / `flat`), hover tinting, typography sync, and independent live icon scaling for both bar pills and plugin popups.

---

<p align="center"><b>🖥️ Spatial Multi-Monitor Topology</b></p>

![NC-UI Spatial Multi-Monitor Display Topology](assets/screenshots/showcase_03_display.png)

> Interactive Cairo canvas with drag-to-arrange monitor positioning, refresh rates, transforms, Night Light, and per-display fractional scaling.

---

<p align="center"><b>🌌 Multi-Monitor Wallpaper Studio &amp; NC-Matrix Engine</b></p>

![NC-UI Multi-Monitor Wallpaper Studio and NC-Matrix Engine](assets/screenshots/showcase_10_wallpaper_studio.png)

> Live 15 FPS Cairo preview map driving 4 built-in wallpaper modes per monitor: **Scene** (image/GIF/WebP/video/YouTube + `nc-asciifier`), **Slideshow**, **`NC-Matrix`** (C11 OpenGL/EGL shader), and **Solid Color**.

---

<p align="center"><b>📐 Pure-Cairo Hardware Blueprints &amp; Interactive Telemetry Collage</b></p>

![NC-UI Pure-Cairo Vector Blueprints and Interactive Telemetry](assets/screenshots/showcase_09_cairo_widgets.png)

> Zero-asset vector Cairo widgets: Founders/Radeon/Arc GPU shroud &amp; VSync-locked fans + PSU rails, physical-to-LUKS2/LVM block topology, SMART endurance &amp; thermal arcs, multi-vendor gamepad test deck, and `/dev/uinput` macro timeline.

---

<p align="center"><b>🔐 Modular Bootloader Studio &amp; UEFI NVRAM</b></p>

![NC-UI Bootloader Studio and UEFI NVRAM](assets/screenshots/showcase_04_bootloader.png)

> Interactive Cairo boot menu preview, wallpapers/themes, entry editors across Limine/GRUB2/systemd-boot/rEFInd, plus core `efibootmgr` NVRAM ordering.

---

<p align="center"><b>💾 Forensics &amp; Data Recovery Studio</b></p>

![NC-UI Storage Forensics and Guided Data Recovery Studio](assets/screenshots/showcase_05_disks_recovery.png)

> Live Cairo partition strip with same-disk destination guardrails, LUKS/mounted-RW safety checks, and a sequential `1 → 2 → 3` recovery workflow (`ddrescue`, `TestDisk`, `btrfs`, carving).

---

<p align="center"><b>🛡️ 3-Tier Disaster Recovery &amp; Resilience Blueprint</b></p>

![NC-UI Disaster Recovery Blueprint](assets/screenshots/showcase_06_resilience.png)

> Live RAM SquashFS/UKI image building (`sbctl` signed), instant OverlayFS root chroot, LVM snapshots, and encrypted `LUKS2` Golden Image NAS deployment (`nc-rescue`, `nc-snap`, `nc-vault`, `nc-golden`).

---

<p align="center"><b>⚡ Layer-Shell Micro-Popups — Calendar, Audio, Display, Keyboard &amp; Memory</b></p>

![NC-UI Layer-Shell Bar Micro-Popups Collage](assets/screenshots/showcase_07_popups_collage.png)

> Instant bar-anchored HUDs for month calendar/agenda, PipeWire sinks/sources, quick monitor/`nc-matrix` triggers, XKB layout switching, and memory/ZRAM sync.

---

<p align="center"><b>🤖 Native AI Companion &amp; Retractable Tmux Wing</b></p>

![NC-UI AI Interface and Tmux Execution Wing](assets/screenshots/showcase_08_ai_companion.png)

> Slide-in GTK3 layer-shell companion (`nc-ai`) supporting Niri tiled-push mode, multi-lane tmux wing telemetry, smart status-bar glow, and automatic multi-key `429` failover.

---

## 💎 Engineering Gems

- **4-Mode Built-In Wallpaper Engine & `nc-matrix` (`C11 + OpenGL ES 3.0 / EGL`):** Per-monitor configuration for **Scene** (images, animated GIF/WebP, local videos, and YouTube streams/playlists via `awww`/`mpvpaper` plus `nc-asciifier` live ASCII-art conversion), **Slideshow**, **Solid Color**, and native `wlr-layer-shell` **`nc-matrix`** (`0.66%` vs `15.96%` CPU against `cmatrix` in TTY / `~0.7%` GPU on Wayland, pre-baked `RG8` PangoCairo glyph atlas, Depth & Speed Physics, CRT Phosphor Glow, Meteor Burnout, 5 charsets, 4 presets, and `Stream Flow` transitions) — with a synchronized 15 FPS Cairo preview map.
- **Why `nc-ai` Is Engineered Differently (Code & UX):** Pure GTK3/Cairo + `wlr-layer-shell` (zero Electron/WebView), **Niri tiled-push mode** (slides workspaces aside instead of overlapping), a **retractable observable `tmux` execution wing** (live multi-lane terminal with cgroup tracking, pause/kill/resize to audit commands in real time), system brief + screenshot vision, per-model reasoning effort (`Off`/`Low`/`Medium`/`High`), Google Search grounding, voice dictation, SQLite `FTS5` search, smart bar indicator states, and automatic multi-key `429` failover.
- **Pure-Cairo Hardware Widgets & Single-File Bar Plugins (`NC PLUGIN`):** Custom vector GPU/PSU blueprints (VSync fan rotation proportional to real PWM duty, multi-vendor NVIDIA/AMD/Intel/iGPU layouts), LUKS2/LVM storage hierarchy maps, SMART/thermal arcs, Xbox Elite/DualSense/Switch/Steam gamepad curves, `/dev/uinput` macro timeline, plus zero-setup drop-in bar plugins (`~/.local/share/ncui/plugins/plugin_<id>.py` with `PLUGIN_META`) live-placed across `left`/`center`/`right` zones.
- **Drop-In Waybar Compatibility (`nc-bar` for Waybar Developers):** Reuse existing Waybar `config.jsonc` (`modules-left`/`center`/`right`, `group/*`), GTK3 `style.css` (`#waybar` → `#nc-bar` automatic selector translation), bidirectional `~/.config/waybar` import/sync (`core/waybar_compat.py`), native `niri`/`hyprland`/`sway`/`i3`/`river` workspace & window modules (`*/workspaces`, `river/tags`, `*/window`, `clock`), and the full `custom/*` contract (`exec`, `exec-if`, `interval`, `return-type: "json"` with `text`/`tooltip`/`class`/`alt`/`percentage`, `format`/`format-icons`, `signal` `SIGRTMIN+N`, click & scroll bindings).
- **Windows 365 & Teams VDI on Wayland (`nc-win-w365` + `nc-win-freerdp-teams-redir`):** Silent RDSAAD SSO persistence, a custom C `LD_PRELOAD` multimonitor shim (`libw365_multimon_fix.so` over SDL3 / FreeRDP 3) that splits ultrawides into 2–3 virtual RDP monitors, and FreeRDP Teams Media Redirection with Wayland video overlay & real-time RVM AI background segmentation.
- **Adaptive Cross-Display Ergonomics (`12" 720p` → `50" 4K`):** Automatic viewport/font scaling across physical diagonals, 5 configurable `NC-Box` border styles + corner radius & row gap, 4 `nc-bar` pill shapes, 3 keyboard focus rings, and independent `70–160%` Nerd Font icon scaling on both bar pills and plugin popups.

---

## 🧩 Modular Architecture

NC-UI is split into standalone installable modules so hosts only install the compositor, bootloader, and tools they actually run.

### 🖥️ Control Center — **18 Sections** (`nc-ctl settings`)
| Section | Subtabs & Highlights |
| :--- | :--- |
| **System Info** | `overview` — Kernel/OS telemetry, hardware inventory, session & adaptive scale profile |
| **Display** | `monitors` — Spatial multi-monitor topology, modes, refresh rates, scaling & Night Light |
| **Personalizations** | `theme`, `bar`, `ui`, `wallpaper`, `ecosystem`, `ai` — Theme studio, `nc-bar` styling, UI geometry, multi-monitor wallpapers/`nc-matrix`, ZSH/GTK/Qt sync & AI UI |
| **Status Bar** | `layout`, `options` — Live placement across `left`/`center`/`right` zones, drop-in third-party plugins (`~/.local/share/ncui/plugins`), optional Waybar compat |
| **Applications** | `floating`, `mime`, `autostart` — Compositor floating window rules, default apps/MIME handlers & autostart entries |
| **Input Devices** | `mouse`, `keyboard`, `macros`, `shortcuts`, `controllers` — Pointer tuning, XKB layouts, `/dev/uinput` hardware macros, keybinding explorer & gamepads |
| **Printers** | `devices`, `queue`, `discovery`, `server` — Automated IPP/USB discovery, multi-distro driver resolver (`paru`/`pacman`/`dnf`/`apt`), CUPS queues |
| **Sound** | `output`, `input`, `mixer`, `devices` — PipeWire/WirePlumber sinks, sources, per-app streams & profiles |
| **Network** | `interfaces`, `wifi_bt`, `vpn_proxy`, `wan_routing` — Wired links, Wi-Fi/BlueZ, VPN/proxy toggles, DNS/routing |
| **Firewall** | `rules`, `chains`, `connections` — `nftables` rule composer, chain policies, dry-run validation & live flows |
| **Power & Telemetry** | `profiles`, `cpu_ram`, `gpu`, `ups` — Tunables, fan curves, Cairo thermal charts, live GPU/PSU widgets & NUT (`upsc`) |
| **Storage & Disks** | `overview`, `partitions`, `health`, `recovery` — SMART/NVMe health, USB formatting, `sfdisk` backups, `fsck` & Forensics Recovery Studio |
| **Date & Time** | `time`, `calendar` — NTP sync, timezone picker & interactive calendar |
| **Updates** | `pacman`/`system`, `aur`, `flatpak`, `orphans` — Native package updates (`pacman`/AUR on Arch, `dnf`/`apt` cross-distro), Flatpak & orphan cleanup |
| **Security & Boot** | `tpm`, `keys`, `polkit`, `usbguard`, `sudoers`, `boot` — TPM2 LUKS2, SSH/GPG keys, Polkit, USBGuard, `visudo`-checked zero-wildcard sudoers & Bootloader Studio |
| **Recovery & Backups** | `recovery`, `snapshots`, `vault`, `backups` — Live RAM UKI (`nc-rescue`), LVM snapshots (`nc-snap`), NAS vault (`nc-vault`) & Golden Image redeploy (`nc-golden`) |
| **Workspaces / VDI** | `w365`, `ai` — Optional Windows 365 + FreeRDP Teams VDI client & multi-provider AI workspace companion |
| **UI Settings** | `interface`, `notifications`, `terminal` — Panel side, adaptive scaling override, notification DND/rules & embedded terminal settings |

### 🔌 Ecosystem & Split Compatibility Packages
- **7 Wayland Compositor Packs (`nc-wm-*`):** `niri`, `sway`, `hyprland`, `river`, `qtile`, `wayfire`, `labwc` — unified monitor, input, shortcut, floating-rule, and live-push layout IPC (plus Niri tiled-push companion mode).
- **4 Bootloader Packs (`nc-boot-*`) + Core UEFI NVRAM:** `limine`, `grub` (incl. BLS, themes, `42_ncui_custom`, Fedora stub protection), `systemd` (`loader.conf`, `entries/*.conf`, UKIs), `refind`, core `efibootmgr` controls, and unified `nc-resilience` recovery entry registration via `nc-boot-ctl`.
- **17 Anchorable Bar Micro-Popups (`plugin_*.py`):** `audio`, `calendar`, `capture`, `clipboard`, `disk_sync`, `display`, `hotkeys`, `kb_layout`, `media`, `network`, `notifications`, `printers`, `session`, `system`, `ups`, `ai`, `w365`.
- **Wallpapers & Add-ons:** `nc-matrix` (C11/OpenGL-EGL Wayland & TTY digital rain), `nc-video-wallpaper`, `nc-asciifier`, `nc-ai` / `nc-ai-gemini`, `nc-win-w365`.

---

## 🎮 Interaction Physics

- **Hover-Scoped Sliders:** Pointing at any `Slider` activates wheel and `←`/`→` fine adjustment; leaving immediately restores page scroll.
- **2D Spatial Keyboard Navigation:** `Arrows`/`Tab` navigation, `Enter`/`Space` activation, and inline `Tab` completion (`core/completion.py`) for paths, interfaces, XKB layouts, and timezones.
- **Global Search (`Ctrl+F`) & Bar Surfing (`Shift + ←/→`):** Jump directly to any subtab (`EN`/`IT`) or glide across bar popups without touching the mouse.

---

## 🚀 Quick Start

**Requirements:** Python 3.11+ (`PyGObject`), `gtk3`, `gtk-layer-shell`, `cairo`, `pango`, plus any supported Wayland compositor (`niri`, `sway`, `hyprland`, `river`, `qtile`, `wayfire`, `labwc`). **Zero PyPI packages required.**

```bash
git clone https://github.com/reddh4wk/ncui.git && cd ncui

# Cross-distro installer (Arch split packages via makepkg, Fedora dnf, Debian/Ubuntu/Mint apt)
./install.sh --interactive         # interactive selector for WM, bootloader, AI & VDI packs
# Or unattended with auto-detected compositor & bootloader packs:
./install.sh --wm=auto --boot=auto
```

After installation, provision and inspect your session as a normal user via **`nc-ctl`**:

```bash
nc-ctl setup             # Non-destructive config seeding + automatic backups (--status / --restore)
nc-ctl doctor            # Cross-distro runtime, compositor, bootloader & wallpaper preflight
nc-ctl settings          # Launch Control Center (or e.g.: nc-ctl settings auth boot)
nc-ctl popup audio       # Toggle any bar micro-popup (--x/--kbd flags supported)
```

For contributors & visual verification:
```bash
./dev/nc-audit --all --check-locales                 # py_compile + EN/IT parity + Golden Standard AST checks
./dev/nc-shot -l en -s auth -t boot -o /tmp/boot.png # Offscreen high-DPI panel or popup screenshot
```

---

## 📂 Repository Layout

```text
ncui/
├── PKGBUILD / dependencies.sh / install.sh   # Split Arch packages & cross-distro installer
├── assets/screenshots/                       # Mobile-ready showcase plates & popup collage
├── dev/                                      # nc-audit (QA gate), nc-shot, nc-build, nc-lab (12-VM farm)
├── docs/golden-standard.md                   # Visual architecture & localization constitution
└── packages/
    ├── nc-ui-core/                           # Core engine, Canvas/Kit/Shell UI, i18n (en/it), nc-ctl
    ├── nc-ui-control-center/                 # Control Center coordinator (18 sections / 62 tabs)
    ├── nc-ui-bar/                            # Native Wayland nc-bar + bar micro-popups
    ├── nc-ui-compositors/nc-wm-*/            # 7 Wayland compositor compatibility packs
    ├── nc-ui-bootloaders/nc-boot-*/          # 4 Bootloader Studio packs (Limine, GRUB2, systemd-boot, rEFInd)
    ├── nc-resilience/                        # nc-rescue, nc-snap, nc-vault, nc-golden, nc-chroot, nc-hanoi
    ├── nc-ui-tools/                          # nc-bootloader, nc-ai, nc-calendar, nc-nftables, nc-nut, nc-print, nc-win-w365
    ├── nc-ui-notification/                   # Layer-shell notification daemon & popup
    ├── nc-ui-input-daemons/                  # Evdev macro, hotkey & mousebind daemons
    └── nc-wallpapers/                        # nc-matrix (C11 + OpenGL/EGL), nc-video-wallpaper, nc-asciifier
```

---

<div align="center">

<sub>Crafted in monospace · Driven by determinism · <b>NC-UI</b></sub>

</div>
