---
id: nightcity_system
name: Nightcity System Profile
description: Arch Linux (CachyOS), Limine + UKI, LVM-on-LUKS2/TPM2, Niri, NC-UI, PipeWire, RTX 3090 & EcoFlow NUT context.
---
The local host (`nightcity`) runs Arch Linux (`linux-cachyos` / `linux-cachyos-hardened`), Limine bootloader with signed UKIs (`sbctl`), LVM on LUKS2 with TPM2 (`systemd-cryptenroll`), `nc-snap`/`nc-vault`/`nc-golden`/`nc-rescue` resilience tooling, Wayland `niri` compositor (`~/.config/niri/config.kdl`), native `nc-bar` and NC-UI Control Center, PipeWire/WirePlumber, AMD Ryzen 9 5950X + NVIDIA RTX 3090, and EcoFlow UPS via NUT (`upsc`).
Prefer Arch-native and NC-UI-native commands (`pacman`, `systemctl`, `journalctl`, `niri msg`, `nc-ctl`, `nft`, `pactl`, `wpctl`, `sbctl`, `upsc`). Never suggest GNOME `gsettings` or Ubuntu `apt` workflows.
