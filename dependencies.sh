#!/usr/bin/env bash
# ==============================================================================
# NC-UI — Manifesto Centralizzato delle Dipendenze Arch Linux (Single Source of Truth)
# ==============================================================================
# Consumatori:
#   - /nas/personal_folder/Projects/ncui/PKGBUILD (via source + makepkg)
#   - /usr/lib/ncui/sbin/nc-rescue (--build-recovery / --sync-ncui, installato in
#     /usr/share/ncui/dependencies.sh da nc-ui-core)
#
# Convenzioni:
#   - NC_DEPS_<PKG>        : Array di pacchetti OBBLIGATORI (`depends` in PKGBUILD).
#                          Senza di essi il pacchetto/modulo fallisce all'avvio o
#                          rompe funzioni di default dell'interfaccia.
#   - NC_OPTDEPS_<PKG>     : Array `"pkg: descrizione"` OPZIONALI (`optdepends` in PKGBUILD).
#                          Tool per hardware specifico, alternative configurabili o utility extra.
#   - NC_RECOVERY_*_PKGS   : Liste pacchetti Arch per `pacstrap` / `--sync-ncui` di nc-rescue
#                          (esclusi i sottopacchetti split `nc-*`).
# ==============================================================================

# ------------------------------------------------------------------------------
# 0. Build-time (`makedepends` in PKGBUILD per workspace Rust e `nc-matrix` C11)
# ------------------------------------------------------------------------------
NC_MAKEDEPENDS=(
    'python'           # Compilazione bytecode Python (_compile_pkg_py) nei sottopacchetti
    'gcc'              # Compilatore C11 per il binario nativo nc-matrix
    'pkgconf'          # Risoluzione cflags/libs nel Makefile di nc-matrix e build Rust
    'gtk4'             # Header GTK4 per nc-matrix, teams-redir-video e binari Rust GTK4
    'gtk4-layer-shell' # Header Wayland gtk4-layer-shell per nc-matrix, teams-redir-video e binari Rust GTK4
    'pango'            # Header Pango/PangoCairo per rendering glifi nc-matrix e nc-asciifier
    'cairo'            # Header Cairo per superfici di disegno nc-matrix e nc-asciifier
    'libepoxy'         # Header GL/EGL (epoxy) per backend GPU nc-matrix
    'ncurses'          # Header ncursesw per backend TTY/console di nc-matrix
    'wayland'          # Header wayland-client/wayland-egl per nc-matrix
    'libglvnd'         # Header EGL per rendering hardware Wayland in nc-matrix
    'sdl3'             # Header SDL3 per compilazione libw365_multimon_fix.so e teams-redir-video (gruppo nc-windows)
    'freerdp'          # Header FreeRDP 3 per compilazione libw365_multimon_fix.so e libteams-redir-client.so (gruppo nc-windows)
    'cmake'            # Build system per freerdp-teams-redir (nc-win-freerdp-teams-redir)
    'rust'             # Toolchain Rust/Cargo per workspace nativo NC-UI e freerdp-teams-redir
    'cbindgen'         # Generazione header C/Rust tr_core.h per freerdp-teams-redir (nc-win-freerdp-teams-redir)
    'clang'            # Libclang per bindgen di freerdp-teams-redir (nc-win-freerdp-teams-redir)
    'git'              # Clone pinned upstream freerdp-teams-redir (nc-win-freerdp-teams-redir)
    'libarchive'       # bsdtar per estrazione standalone onnxruntime-cpu (nc-win-freerdp-teams-redir)
    'gdk-pixbuf2'      # Header e pkg-config gdk-pixbuf-2.0 per nc-asciifier e nc-win-freerdp-teams-redir
)

# ------------------------------------------------------------------------------
# 1. Meta-pacchetto `nc-ui` (raggruppa solo gli split package `nc-*`)
#    OBBLIGATORIO solo verso i 14 pacchetti NC-UI; le dipendenze esterne vivono
#    nei rispettivi sottopacchetti per evitare duplicazioni.
# ------------------------------------------------------------------------------
NC_DEPS_META=(
    'nc-ui-core'           # Runtime core Cairo/Pango/GTK4, i18n, config e `nc-ctl` — OBBLIGATORIA (base comune)
    'nc-ui-control-center' # Pannelli Control Center e daemon/helper sbin — OBBLIGATORIA nella suite completa
    'nc-ui-bar'            # Barra nativa `nc-bar`, popup layer-shell (`plugin_*`) e layout manager — OBBLIGATORIA nella suite completa
    'nc-ui-notification'   # Helper notifiche, popup storico e record daemon — OBBLIGATORIA nella suite completa
    'nc-ui-input-daemons'  # Daemon macro uinput (`nc-macro-play`) e mapper pad (`nc-pad-mapper`) — OBBLIGATORIA nella suite completa
    'nc-resilience'        # Suite disaster recovery (`nc-snap`, `nc-vault`, `nc-golden`, `nc-rescue`, `nc-chroot`, `nc-hanoi`) — OBBLIGATORIA nella suite completa
    'nc-bootloader'        # Pannelli Limine/systemd-boot e cmdline kernel — OBBLIGATORIA nella suite completa
    'nc-calendar'          # Motore calendario e popup barra calendario — OBBLIGATORIA nella suite completa
    'nc-nftables'          # Pannelli regole, catene e connessioni firewall nftables — OBBLIGATORIA nella suite completa
    'nc-nut'               # Pannello e popup monitoraggio UPS (NUT) — OBBLIGATORIA nella suite completa
    'nc-print'             # Pannelli scoperta, code e server stampa CUPS — OBBLIGATORIA nella suite completa
    'nc-asciifier'         # Renderer sfondi ASCII/ANSI art da immagini/frame — OBBLIGATORIA nella suite completa
    'nc-video-wallpaper'   # Daemon sfondi animati/video Wayland — OBBLIGATORIA nella suite completa
    'nc-matrix'            # Shader C11 Wayland/EGL & TTY Matrix digital rain — OBBLIGATORIA nella suite completa
)

NC_OPTDEPS_META=(
    'nc-win-w365: Windows 365 Cloud PC client, RDP monitor topology & dedicated TTY mode (group: nc-windows)'
    'nc-win-freerdp-teams-redir: Microsoft Teams VDI WebRTC media redirection & AI background effects (group: nc-windows)'
    'nc-ai: Provider-agnostic AI system assistant core, side column/popup UI, nc-bar plugin & isolated tmux lanes'
    'nc-ai-gemini: Google Gemini provider plugin for nc-ai (live auto-syncing models, Thinking, Vision, Voice & Deep Research)'
)

# ------------------------------------------------------------------------------
# 2. `nc-ui-core` — Runtime, Kit grafico Cairo/Pango/GTK4, terminale TUI, config
# ------------------------------------------------------------------------------
NC_DEPS_CORE=(
    'python'                  # Interprete Python 3 (`nc-ctl-py`, moduli `core/*`, `ui/*`, `panels/*`) — OBBLIGATORIA: runtime di base
    'python-gobject'          # Binding PyGObject (`gi.repository.Gtk/Gdk/GLib/Pango/Gtk4LayerShell`) — OBBLIGATORIA: loop e widget GTK4
    'python-cairo'            # Binding PyCairo (`import cairo`) per Canvas ASCII/vettoriale — OBBLIGATORIA: rendering UI
    'gtk4'                    # Libreria grafica finestre e input GTK4 — OBBLIGATORIA: toolkit finestra
    'gtk4-layer-shell'        # Typelib `Gtk4LayerShell` e lib per popup, layer-shell e dock — OBBLIGATORIA: superfici Wayland
    'cairo'                   # Libreria C sottostante al Canvas Cairo — OBBLIGATORIA: backend disegno
    'pango'                   # Engine layout testuale `Pango` / `PangoCairo` — OBBLIGATORIA: griglia monospace/glifi
    'gsfonts'                 # Font `Courier` / Nimbus Mono predefinito in `theme.toml` — OBBLIGATORIA: fallback tipografico base
    'ttf-nerd-fonts-symbols'  # Glifi Nerd Font `\uf...` usati in icone sidebar, bottoni e badge — OBBLIGATORIA: senza di essi compaiono rettangoli mancanti
    'bash'                    # Shell POSIX/Bash per script `nc-ctl`, wrapper privilegiati e terminali — OBBLIGATORIA: subshell standard
    'libvterm'                # `libvterm.so.0` via `ctypes` in `ui/embedded_tui.py` — OBBLIGATORIA: alimenta TUTTI i terminali embedded (recovery, updates, btop, nvtop, yazi, shell)
    'tmux'                    # Sessioni persistenti e detach/reattach in `ui/embedded_tui.py` — OBBLIGATORIA: sessioni terminal UI persistenti tra chiusure pannello
    'sudo'                    # `sudo` / `visudo` in `core/privileges.py` — OBBLIGATORIA: regole least-privilege `/etc/sudoers.d/ncui-*`
    'polkit'                  # `pkexec` in `core/privileges.py` — OBBLIGATORIA: fallback elevazione privilegi quando sudoers non è pronto
    'xdg-utils'               # `xdg-open`, `xdg-mime`, `xdg-settings` in `ui/shell.py`, `cc_engine_input.py` — OBBLIGATORIA: apertura directory, URL e query MIME di sistema
    'wl-clipboard'            # `wl-copy`, `wl-paste` in `core/probe.py`, `cc_engine_input.py`, `cc_engine_resources.py` — OBBLIGATORIA: copia/incolla diagnostica e URL in Wayland
    'iproute2'                # `ip` / `ss` in `core/probe.py`, `cc_engine_network.py` — OBBLIGATORIA: probing interfacce e rotte core
    'curl'                    # `curl` in `cc_engine_network.py` — OBBLIGATORIA: rilevamento IP WAN pubblico nel motore network core
    'pciutils'                # `lspci` in `cc_engine_resources.py` — OBBLIGATORIA: identificazione modello GPU nei widget core e popup CPU/GPU
    'awww'                    # `awww` / `awww-daemon` in `core/wallpaper.py` e `core/setup.py` — OBBLIGATORIA: motore wallpaper statico/animato avviato di default da `nc-ctl setup`
)

NC_OPTDEPS_CORE=(
    'nc-wm-niri: Niri Wayland compositor compatibility pack (IPC, KDL input/monitors/shortcuts/theme)'
    'nc-wm-sway: Sway Wayland compositor compatibility pack (i3-ipc, outputs, input, shortcuts, theme)'
    'nc-wm-hyprland: Hyprland Wayland compositor compatibility pack (socket IPC, monitors, input, theme)'
    'nc-wm-river: River Wayland compositor compatibility pack (riverctl tags, input, rules, theme)'
    'nc-wm-qtile: Qtile Wayland compositor compatibility pack (cmd-obj groups/windows & input config)'
    'nc-wm-wayfire: Wayfire Wayland compositor compatibility pack (live wayfire.ini input/outputs/autostart)'
    'nc-wm-labwc: Labwc Wayland compositor compatibility pack (rc.xml/environment/autostart & reconfigure)'
    'swaybg: fallback lightweight static Wayland wallpaper backend'          # `swaybg` in `core/wallpaper.py` — OPZIONALE: motore alternativo a `awww`
    'mpvpaper: alternative Wayland video wallpaper backend'                   # `mpvpaper` in `core/wallpaper.py` — OPZIONALE: backend video alternativo a `nc-video-wallpaper`
    'otf-font-awesome: extra icon glyph coverage'                            # Font Awesome in `ui/canvas.py` — OPZIONALE: fallback glifi se non già coperti da Nerd Font Symbols
    'ttf-dejavu: fallback sans/mono coverage'                                # DejaVu Mono in `ui/canvas.py` / `kit.py` — OPZIONALE: fallback metriche monospace
)

# ------------------------------------------------------------------------------
# 3. `nc-ui-control-center` — Pannelli Control Center, daemon `nc-nightlight` e helper sbin
# ------------------------------------------------------------------------------
NC_DEPS_CONTROL_CENTER=(
    'nc-ui-core'       # Runtime, UI kit, privilegi e state — OBBLIGATORIA
    'networkmanager'   # `nmcli` in `cc_network_*` / `cc_engine_network.py` — OBBLIGATORIA: gestione interfacce, Wi-Fi e profili VPN
    'pipewire'         # `pw-metadata` in `cc_engine_sound.py` e `cc_sound_mixer.py` — OBBLIGATORIA: controllo PipeWire
    'wireplumber'      # `wpctl` in `cc_input_keyboard.py` e gestione sessione audio — OBBLIGATORIA: controllo device/volumi PipeWire
    'pipewire-pulse'   # Daemon compatibilità PulseAudio su PipeWire — OBBLIGATORIA: necessario perché `pactl` funzioni sopra PipeWire
    'libpulse'         # `pactl` in `cc_engine_sound.py`, `cc_sound_*`, `cc_input_keyboard.py` — OBBLIGATORIA: tutto il mixer e i controlli audio usano `pactl`
    'iputils'          # `ping` in `cc_network_wan_routing.py`, `cc_engine_network.py` — OBBLIGATORIA: watchdog latenza e test connettività WAN
    'pacman-contrib'   # `checkupdates`, `paccache` in `cc_engine_updates.py` — OBBLIGATORIA: tab Updates -> Pacman
    'shared-mime-info' # `update-mime-database` in `cc_engine_apps.py` — OBBLIGATORIA: aggiornamento associazioni MIME nel tab Apps
)

NC_OPTDEPS_CONTROL_CENTER=(
    'niri: native Niri Wayland compositor IPC integration (workspaces, monitors, hotkeys)'   # `niri msg` — OPZIONALE: altri compositor (Hyprland/Sway/River/i3/Awesome) supportati via core/compositors
    'pipewire-audio: PipeWire pw-play sound test playback'                                    # `pw-play` in `cc_engine_sound.py` — OPZIONALE: riproduzione suoni test
    'alsa-utils: speaker-test multi-channel audio verification'                               # `speaker-test` in `cc_engine_sound.py` — OPZIONALE: test canali altoparlanti
    'easyeffects: audio DSP effects toggle and presets in Sound panel'                        # `easyeffects` in `cc_sound_output.py` — OPZIONALE: DSP audio avanzato
    'cpupower: CPU governor and EPP frequency control in Power panel'                         # `cpupower` in `cc_engine_power.py` — OPZIONALE: tuning frequenza CPU
    'ghostty: default external terminal emulator for full shell sessions'                     # `ghostty` in `cc_personalization_ecosystem.py` / `probe.py` — OPZIONALE: altri terminali supportati (`kitty`/`foot`/`alacritty`)
    'polkit-gnome: graphical PolicyKit authentication agent on Niri'                          # `polkit-gnome-authentication-agent-1` in `cc_engine_auth.py` — OPZIONALE: intercambiabile con altri agent Polkit/Soteria
    'btop: embedded CPU/RAM resource monitor TUI in Power panel'                              # `btop` in `cc_power_cpu_ram.py` — OPZIONALE: esiste fallback grafico Python integrato
    'nvtop: embedded GPU monitor TUI in Power -> GPU panel'                                   # `nvtop` in `cc_power_gpu.py` — OPZIONALE: esiste fallback testo integrato
    'yazi: embedded file browser for wallpaper and media selection'                           # `yazi` in `cc_engine_personalization_yazi.py` — OPZIONALE: picker alternativo all'inserimento path manuale
    'bluez-utils: Bluetooth adapter and device pairing via bluetoothctl'                      # `bluetoothctl` in `cc_engine_network.py` — OPZIONALE: solo macchine con controller BT
    'brightnessctl: laptop internal display backlight control'                                # `brightnessctl` in `cc_engine_display.py` — OPZIONALE: solo portatili/pannelli con backlight sysfs
    'flatpak: Flatpak applications list and updates subtab'                                   # `flatpak` in `cc_updates_flatpak.py` — OPZIONALE: solo se si usano app Flatpak
    'usbguard: USB device authorization policy management'                                    # `usbguard` in `cc_auth_usbguard.py` / `nc-usbguard` — OPZIONALE: hardening USB facoltativo
    'sbctl: Secure Boot status, key inspection and UKI signing'                               # `sbctl` in `cc_auth_tpm.py` — OPZIONALE: solo sistemi UEFI Secure Boot gestiti via sbctl
    'wireguard-tools: WireGuard VPN tunnel status and toggles'                                # `wg` / `wg-quick` in `cc_network_vpn_proxy.py` — OPZIONALE: tunnel WireGuard
    'openvpn: OpenVPN tunnel management in Network -> VPN'                                    # `openvpn` in `cc_network_vpn_proxy.py` — OPZIONALE: tunnel OpenVPN
    'tailscale: Tailscale mesh VPN status and toggle'                                         # `tailscale` in `cc_network_vpn_proxy.py` — OPZIONALE: rete mesh Tailscale
    'iw: low-level Wi-Fi link bitrate and frequency telemetry'                                # `iw` in `cc_network_wifi_bt.py` — OPZIONALE: solo macchine con Wi-Fi
    'smartmontools: disk S.M.A.R.T. health telemetry and self-tests'                          # `smartctl` in `cc_telemetry_disks.py` / `nc-disks` — OPZIONALE: diagnostica SMART estesa
    'nvme-cli: NVMe drive health, wear and thermal telemetry'                                 # `nvme` in `nc-disks` / `cc_engine_disks.py` — OPZIONALE: solo dischi NVMe
    'lm_sensors: hardware motherboard/CPU thermal and fan sensors'                            # `sensors` in `cc_engine_power.py` — OPZIONALE: fallback sysfs hwmon sempre attivo
    'nvidia-utils: NVIDIA GPU telemetry (nvidia-smi / libnvidia-ml) and power posture'        # `nvidia-smi`, `libnvidia-ml.so.1` in `cc_engine_resources.py` / `nc-posture` — OPZIONALE: solo GPU NVIDIA
    'upower: laptop battery and wireless peripheral battery levels'                           # `upower` in `cc_engine_power.py` — OPZIONALE: batterie laptop/mouse/cuffie
    'power-profiles-daemon: powerprofilesctl integration in Power -> Profiles'                # `powerprofilesctl` in `cc_engine_power.py` — OPZIONALE: profilo energia D-Bus
    'tlp: TLP laptop power daemon conflict detection in Power -> Profiles'                    # `tlp` in `cc_engine_power.py` — OPZIONALE: rilevamento TLP su laptop
    'audit: kernel audit status toggle in Security Posture (auditctl)'                        # `auditctl` in `nc-posture` / `cc_engine_power.py` — OPZIONALE: auditing kernel
    'gnupg: GPG secret key listing in Auth -> Keys'                                           # `gpg` in `cc_auth_keys.py` — OPZIONALE: chiavi PGP/GPG
    'openssh: SSH agent key listing in Auth -> Keys'                                          # `ssh-add` in `cc_auth_keys.py` — OPZIONALE: gestione chiavi SSH
    'pam-u2f: FIDO2/YubiKey PAM support detection in Auth -> TPM2 & Security'                 # `/usr/lib/security/pam_u2f.so` in `cc_engine_auth.py` — OPZIONALE: token hardware FIDO2
    'expac: fast pacman package install dates and size telemetry'                             # `expac` in `cc_engine_updates.py` — OPZIONALE: metadati estesi pacchetti
    'zsh: Zsh shell configuration subtab in Personalization'                                  # `zsh` in `cc_personalization_zsh.py` — OPZIONALE: se l'utente usa bash/fish
    'zsh-autosuggestions: Zsh autosuggestions plugin toggle'                                  # `zsh-autosuggestions.zsh` in `cc_engine_zsh.py` — OPZIONALE: plugin Zsh facoltativo
    'zsh-syntax-highlighting: Zsh syntax highlighting plugin toggle'                          # `zsh-syntax-highlighting.zsh` in `cc_engine_zsh.py` — OPZIONALE: plugin Zsh facoltativo
    'swayidle: idle DPMS monitor off timer in Display/Power panels'                           # `swayidle` in `cc_engine_display.py` — OPZIONALE: timer spegnimento schermo
    'hypridle: alternative Wayland idle daemon detection in Power panel'                      # `hypridle` in `cc_engine_power.py` — OPZIONALE: daemon idle alternativo
    'fuzzel: default lightweight Wayland app launcher referenced in Niri hotkeys'             # `fuzzel` in `cc_engine_input.py` — OPZIONALE: intercambiabile con `walker`/`rofi`/`wofi`
    'libxkbcommon: xkbcli interactive Wayland keymap tester in Input -> Keyboard'             # `xkbcli` in `cc_input_keyboard.py` — OPZIONALE: utility diagnostica XKB
    'libinput: libinput debug-events inspector in Input -> Keyboard'                          # `libinput` in `cc_engine_input.py` — OPZIONALE: diagnostica raw input
    'wev: Wayland event viewer in Input -> Keyboard'                                          # `wev` in `cc_input_keyboard.py` — OPZIONALE: diagnostica keycode Wayland
    'ffmpeg: thumbnail extraction and media probing in Wallpaper editor'                      # `ffmpeg` / `ffprobe` in `cc_engine_personalization_media.py` — OPZIONALE: anteprima media animati
    'paru: AUR updates and printer driver installation via paru'                              # `paru` in `cc_engine_updates.py` / `probe.py` — OPZIONALE: AUR helper facoltativo
    'yay: alternative AUR helper support'                                                     # `yay` in `core/probe.py` — OPZIONALE: AUR helper alternativo
    'ntfsprogs: NTFS USB formatting, labeling and repair in Power -> Disks'                   # `mkfs.ntfs`, `ntfslabel`, `ntfsfix` in `cc_engine_disks.py` / `nc-disks` — OPZIONALE: formattazione ed etichetta USB NTFS
    'exfatprogs: exFAT USB formatting and labeling in Power -> Disks'                         # `mkfs.exfat`, `exfatlabel` in `cc_engine_disks.py` / `nc-disks` — OPZIONALE: formattazione USB exFAT
)

# ------------------------------------------------------------------------------
# 4. `nc-ui-bar` — `nc-bar` nativa, popup layer-shell (`plugin_*`), compat Waybar opzionale
# ------------------------------------------------------------------------------
NC_DEPS_BAR=(
    'nc-ui-core'       # Runtime, `core/compositors`, popup layer-shell, i18n — OBBLIGATORIA
    'gtk4'             # Link dinamico binario Rust `nc-bar` — OBBLIGATORIA
    'gtk4-layer-shell' # Superfici Wayland layer-shell per `nc-bar` (senza LD_PRELOAD) — OBBLIGATORIA
    'wl-clipboard'     # `wl-copy` / `wl-paste` in `plugin_clipboard.py` e `plugin_capture.py` — OBBLIGATORIA: popup clipboard e copia catture
    'cliphist'         # `cliphist` in `plugin_clipboard.py`, `bar/config.jsonc`, `setup.py` — OBBLIGATORIA: modulo `custom/cliphist` attivo di default
    'grim'             # `grim` in `plugin_capture.py` — OBBLIGATORIA: backend screenshot del popup `custom/screenshot` attivo di default
    'slurp'            # `slurp` in `plugin_capture.py` — OBBLIGATORIA: selezione regione/finestra screenshot
    'playerctl'        # `playerctl` in `plugin_media.py` — OBBLIGATORIA: modulo `custom/media` attivo di default sulla barra
    'libpulse'         # `pactl` in `bar/config.jsonc` (`on-click-right` audio) e `plugin_media.py` — OBBLIGATORIA: controllo volume/mute rapido
)

NC_OPTDEPS_BAR=(
    'waybar: optional legacy external C++ status bar if explicitly selected over native nc-bar'  # `waybar` — OPZIONALE: compatibilità legacy opzionale; `nc-bar` nativa Rust/GTK4 è il default
    'satty: interactive screenshot annotation (satty / clipboard_satty modes)'            # `satty` in `plugin_capture.py` — OPZIONALE: default cattura impostato su `clipboard` puro
    'hyprlock: preferred Wayland screen locker for Session popup Lock button'                # `hyprlock` in `plugin_session.py` — OPZIONALE: uno dei 4 locker supportati
    'swaylock: alternative Wayland screen locker for Session popup Lock button'              # `swaylock` in `plugin_session.py` — OPZIONALE: locker alternativo
    'gtklock: alternative Wayland screen locker for Session popup Lock button'               # `gtklock` in `plugin_session.py` — OPZIONALE: locker alternativo
    'waylock: alternative Wayland screen locker for Session popup Lock button'               # `waylock` in `plugin_session.py` — OPZIONALE: locker alternativo
)

# ------------------------------------------------------------------------------
# 5. `nc-ui-notification` — Centro notifiche, daemon storico e toast `nc-notify`
# ------------------------------------------------------------------------------
NC_DEPS_NOTIFICATION=(
    'nc-ui-core' # Runtime & UI — OBBLIGATORIA
    'swaync'     # `swaync-client` in `cc_engine_notifications.py` e `nc-record-notification` — OBBLIGATORIA: backend notifiche desktop
    'libnotify'  # `notify-send` in `nc-notify` e `cc_engine_notifications.py` — OBBLIGATORIA: invio notifiche di test e wrapper CLI
)
NC_OPTDEPS_NOTIFICATION=()

# ------------------------------------------------------------------------------
# 6. `nc-ui-input-daemons` — `nc-macro-play`, `nc-pad-mapper` e controlli gamepad
# ------------------------------------------------------------------------------
NC_DEPS_INPUT_DAEMONS=(
    'nc-ui-core' # Runtime & accesso `/dev/uinput` / kernel `evdev` — OBBLIGATORIA
)
NC_OPTDEPS_INPUT_DAEMONS=(
    'keyd: optional global Super single-tap to F13 daemon for mouseless bar focus'            # `nc-keyd` (`leftmeta = overload(meta, f13)`) — OPZIONALE: attiva focus barra col solo tasto Super senza interferire con Mod+* su Niri/Hyprland/Sway/River
    'evtest: interactive raw input event inspection'                                          # `evtest` — OPZIONALE: diagnostica manuale device
    'bluez-utils: Bluetooth controller pairing status in Controllers panel'                   # `bluetoothctl` in `cc_engine_controllers.py` — OPZIONALE: gamepad wireless BT
)

# ------------------------------------------------------------------------------
# 7. `nc-resilience` — `nc-snap`, `nc-vault`, `nc-golden`, `nc-rescue`, `nc-chroot`, `nc-hanoi`
# ------------------------------------------------------------------------------
NC_DEPS_RESILIENCE=(
    'nc-ui-core'          # Runtime, UI e `core/resilience.py` — OBBLIGATORIA
    'bash'                # Tutti gli script CLI in `/usr/lib/ncui/sbin/` — OBBLIGATORIA: implementazione Bash degli strumenti
    'lvm2'                # `lvs`, `vgs`, `pvs`, `lvcreate`, `lvremove`, `lvrename`, `vgchange` in `nc-snap`/`nc-golden`/`nc-chroot` — OBBLIGATORIA: snapshot LVM e restore
    'cryptsetup'          # `cryptsetup` in `nc-chroot`/`nc-golden`/`nc-rescue` — OBBLIGATORIA: apertura e bootstrap volumi LUKS2
    'rsync'               # `rsync` in `nc-vault` — OBBLIGATORIA: motore sincronizzazione vault su NAS
    'squashfs-tools'      # `mksquashfs`, `unsquashfs` in `nc-rescue` — OBBLIGATORIA: creazione e aggiornamento `recovery.squashfs`
    'arch-install-scripts' # `pacstrap`, `arch-chroot` in `nc-rescue` e `nc-chroot` — OBBLIGATORIA: bootstrap immagine Live Recovery e chroot
    'pv'                  # `pv` in `nc-golden` e `nc-vault` — OBBLIGATORIA: barra progresso avanzamento cattura/ripristino Golden Image
    'zstd'                # `zstd` in `nc-golden` e `nc-rescue` — OBBLIGATORIA: compressione Golden Image e SquashFS
    'gptfdisk'            # `sgdisk` in `nc-golden` — OBBLIGATORIA: ricreazione partizioni GPT nel restore Golden Image
    'parted'              # `partprobe`, `parted` in `nc-golden` e `nc-rescue` — OBBLIGATORIA: sincronizzazione kernel tabelle partizioni
    'dosfstools'          # `mkfs.fat` in `nc-golden` — OBBLIGATORIA: formattazione partizione EFI (ESP) in restore
    'e2fsprogs'           # `mkfs.ext4` in `nc-golden` — OBBLIGATORIA: formattazione filesystem root/boot in restore
    'efibootmgr'          # `efibootmgr` in `nc-golden` e `nc-rescue` — OBBLIGATORIA: gestione entry boot UEFI NVRAM
    'mkinitcpio'          # `mkinitcpio` in `nc-golden` e `nc-rescue` — OBBLIGATORIA: generazione initramfs/UKI e hook `recovery-ram`
    'openssh'             # `ssh` in `nc-vault` e `nc-hanoi` — OBBLIGATORIA: trasporto remoto backup/rotazione NAS via SSH
    'iputils'             # `ping` in `nc-vault` — OBBLIGATORIA: controllo raggiungibilità NAS prima di mount/sync
    'curl'                # `curl` in `nc-rescue` — OBBLIGATORIA: fetch mirrorlist/AUR e verifica connettività recovery builder
    'pciutils'            # `lspci` in `nc-rescue` — OBBLIGATORIA: rilevamento GPU/firmware host durante build recovery
    'pacman-contrib'      # `bacman` in `nc-rescue` — OBBLIGATORIA: impacchettamento di fallback dei pacchetti `nc-*` installati sull'host
)

NC_OPTDEPS_RESILIENCE=(
    'limine: Limine bootloader & recovery UKI boot menu registration'                        # `limine` in `nc-rescue`/`nc-golden` — OPZIONALE: supportato anche `dracut`/EFI
    'sbctl: Secure Boot UKI automatic signing after recovery build or snapshot'              # `sbctl` in `nc-rescue`/`nc-golden`/`nc-snap` — OPZIONALE: solo con Secure Boot attivo
    'cifs-utils: SMB/CIFS NAS mount support in nc-vault (mount.cifs)'                        # `mount.cifs` in `nc-vault` — OPZIONALE: dipende dal protocollo del NAS
    'nfs-utils: NFS NAS mount support in nc-vault (mount.nfs)'                              # `mount.nfs` in `nc-vault` — OPZIONALE: dipende dal protocollo del NAS
    'sshfs: SSHFS/SFTP NAS mount support in nc-vault'                                         # `sshfs` in `nc-vault` — OPZIONALE: protocollo NAS opzionale
    'btrfs-progs: Btrfs subvolume snapshot backend in nc-snap and nc-chroot'                 # `btrfs` in `nc-snap`/`nc-chroot` — OPZIONALE: alternativa a LVM
    'hdparm: low-level SATA disk inspection in recovery sessions'                            # `hdparm` in `nc-rescue` — OPZIONALE: diagnostica dischi SATA
    'usbutils: USB device enumeration (lsusb) in recovery sessions'                          # `lsusb` in `nc-rescue` — OPZIONALE: diagnostica USB
    'wget: fallback downloader in nc-rescue when curl is unavailable'                        # `wget` in `nc-rescue` — OPZIONALE: fallback HTTP
)

# ------------------------------------------------------------------------------
# 8. `nc-bootloader` — Gestione Limine, systemd-boot e cmdline kernel
# ------------------------------------------------------------------------------
NC_DEPS_BOOTLOADER=(
    'nc-ui-core' # Runtime & UI — OBBLIGATORIA (usa anche `bootctl` già fornito da `systemd` base)
)
NC_OPTDEPS_BOOTLOADER=(
    'efibootmgr: UEFI NVRAM BootOrder, BootNext and timeout controls'                      # `efibootmgr` — OPZIONALE: card NVRAM UEFI
    'sbctl: Secure Boot status inspection in Bootloader/Security panel'                     # `sbctl` — OPZIONALE: stato chiavi UEFI
    'nc-boot-limine: Limine bootloader studio compatibility pack'
    'nc-boot-grub: GNU GRUB2 bootloader studio compatibility pack'
    'nc-boot-systemd: systemd-boot bootloader studio compatibility pack'
    'nc-boot-refind: rEFInd EFI boot manager studio compatibility pack'
)

# ------------------------------------------------------------------------------
# 9. `nc-calendar` — Pannello calendario e popup Waybar calendario
# ------------------------------------------------------------------------------
NC_DEPS_CALENDAR=(
    'nc-ui-core' # Pure Python stdlib + `nc-ui-core` (nessun tool esterno richiesto) — OBBLIGATORIA
)
NC_OPTDEPS_CALENDAR=()

# ------------------------------------------------------------------------------
# 10. `nc-nftables` — Firewall `nftables`, catene e connessioni live
# ------------------------------------------------------------------------------
NC_DEPS_NFTABLES=(
    'nc-ui-core' # Runtime & privilegi — OBBLIGATORIA
    'nftables'   # `nft` in `cc_engine_firewall.py` — OBBLIGATORIA: motore unico del modulo firewall
    'iproute2'   # `ss` in `cc_firewall_connections.py` — OBBLIGATORIA: tabella connessioni attive per regole dinamiche
)
NC_OPTDEPS_NFTABLES=()

# ------------------------------------------------------------------------------
# 11. `nc-nut` — Monitoraggio UPS EcoFlow / NUT
# ------------------------------------------------------------------------------
NC_DEPS_NUT=(
    'nc-ui-core' # Runtime & popup — OBBLIGATORIA
    'nut'        # `upsc` in `cc_engine_ups.py` e `plugin_ups.py` — OBBLIGATORIA: unica sorgente telemetria dell'intero modulo `nc-nut`
)
NC_OPTDEPS_NUT=()

# ------------------------------------------------------------------------------
# 12. `nc-print` — Scoperta, code, driver e server stampa CUPS
#     Scelta utente: `cups`, `cups-filters` e `avahi` tutti OPZIONALI su sistemi senza stampanti.
# ------------------------------------------------------------------------------
NC_DEPS_PRINT=(
    'nc-ui-core' # Runtime & UI — OBBLIGATORIA (i pannelli gestiscono gracefully l'assenza di CUPS)
)
NC_OPTDEPS_PRINT=(
    'cups: CUPS daemon, queues and admin tools (lp, lpstat, lpadmin, ipptool)'              # `cups` in `cc_engine_printers*.py` — OPZIONALE (scelta utente): installare su host con stampanti
    'cups-filters: driverless IPP Everywhere and foomatic-rip filter chain'                  # `driverless`, `foomatic-rip` — OPZIONALE (scelta utente): filtri stampa CUPS
    'avahi: mDNS/DNS-SD network printer discovery (avahi-browse, avahi-daemon.service)'     # `avahi-browse` in `cc_printers_server.py` / discovery — OPZIONALE (scelta utente): discovery stampanti di rete
    'ghostscript: PostScript/PDF filter support checked by Printer Diagnostics'              # `gs` in `cc_engine_printers.py` — OPZIONALE: diagnostica catena filtri PS/PDF
    'smbclient: Windows/SMB shared printer discovery and submission'                         # `smbclient` in `cc_engine_printers*.py` — OPZIONALE: code Samba/Windows
    'net-snmp: SNMP network printer model and toner query (snmpget)'                         # `snmpget` in `cc_engine_printers_discovery.py` — OPZIONALE: rilevamento esteso stampanti IP
    'cups-pdf: virtual PDF printer backend detection and support'                            # `/usr/lib/cups/backend/cups-pdf` — OPZIONALE: stampante virtuale PDF
    'gutenprint: Canon/Epson/Sony high-quality printer driver detection'                     # `/usr/lib/cups/driver/gutenprint.5.3` — OPZIONALE: driver multi-marca
    'hplip: HP printer backend and hp-setup integration'                                     # `hp-setup` / backend `hp` — OPZIONALE: solo stampanti HP
)

# ------------------------------------------------------------------------------
# 13. `nc-asciifier` — Conversione immagini/frame in sfondi ASCII art (binario Rust nativo)
# ------------------------------------------------------------------------------
NC_DEPS_ASCIIFIER=(
    'nc-ui-core'  # Runtime & Fontconfig `fc-match` — OBBLIGATORIA
    'gdk-pixbuf2' # Decoding immagini nativo nel binario Rust `nc-asciifier` — OBBLIGATORIA
    'cairo'       # Rasterizzazione superfici output in `nc-asciifier` — OBBLIGATORIA
    'pango'       # Layout/metriche glifi monospace in `nc-asciifier` — OBBLIGATORIA
)
NC_OPTDEPS_ASCIIFIER=(
    'python-pillow: optional legacy Pillow fallback (native Rust nc-asciifier handles rendering)'
)

# ------------------------------------------------------------------------------
# 14. `nc-video-wallpaper` — Daemon Wayland per sfondi video & stream YouTube (binario Rust/GTK4)
# ------------------------------------------------------------------------------
NC_DEPS_VIDEO_WALLPAPER=(
    'nc-ui-core'       # LayerShell & config — OBBLIGATORIA
    'gtk4'             # Link dinamico binario Rust `nc-video-wallpaper` — OBBLIGATORIA
    'gtk4-layer-shell' # Superficie Wayland BACKGROUND per `nc-video-wallpaper` — OBBLIGATORIA
    'ffmpeg'           # `ffplay`, `ffprobe` in `nc-video-wallpaper` — OBBLIGATORIA: decodifica video/frame
    'libpulse'         # `pacat` in `nc-video-wallpaper` — OBBLIGATORIA: instradamento traccia audio dei video wallpaper
)
NC_OPTDEPS_VIDEO_WALLPAPER=(
    'awww: static/animated Wayland wallpaper daemon compatibility'                            # `awww` — OPZIONALE: fallback integrazione wallpaper
    'yt-dlp: YouTube video/playlist wallpaper stream resolution'                             # `yt-dlp` in `nc-video-wallpaper` — OPZIONALE: solo per URL YouTube
)

# ------------------------------------------------------------------------------
# 15. `nc-matrix` — Engine C11 nativo Wayland/EGL & TTY Matrix digital rain
#     (pacchetto C standalone, NON dipende da Python/`nc-ui-core`)
# ------------------------------------------------------------------------------
NC_DEPS_MATRIX=(
    'gtk4'             # Finestra/widget GTK4 e eventi input — OBBLIGATORIA (link dinamico)
    'gtk4-layer-shell' # Layer `BACKGROUND` su Wayland compositor — OBBLIGATORIA (link dinamico, zero LD_PRELOAD)
    'pango'           # Pango / PangoCairo per glifi Unicode/Katakana e metriche font — OBBLIGATORIA (link dinamico)
    'cairo'           # Rendering software/2D e fallback rasterizzazione — OBBLIGATORIA (link dinamico)
    'libepoxy'        # Dispatch OpenGL/EGL moderno — OBBLIGATORIA (link dinamico)
    'ncurses'         # Rendering terminale `ncursesw` quando avviato in TTY — OBBLIGATORIA (link dinamico)
    'wayland'         # `wayland-client`, `wayland-egl` per finestre e frame callback — OBBLIGATORIA (link dinamico)
    'libglvnd'        # `egl` per contesto GPU hardware — OBBLIGATORIA (link dinamico)
    'gcc-libs'        # Runtime standard C/C++ e libgcc (`libm`/`pthread`) — OBBLIGATORIA
)
NC_OPTDEPS_MATRIX=(
    'otf-ipafont: Japanese Katakana glyph support (lightweight)'                             # Usato di default in Katakana mode (`has_katakana_font()`) — OPZIONALE: fallback automatico ad ASCII
    'noto-fonts-cjk: full CJK and Katakana glyph support'                                    # Copertura Katakana/CJK completa — OPZIONALE: fallback automatico ad ASCII
)

# ------------------------------------------------------------------------------
# 16. Gruppo `nc-windows` — `nc-win-w365` + `nc-win-freerdp-teams-redir`
# ------------------------------------------------------------------------------
NC_DEPS_WIN_W365=(
    'nc-ui-core'     # Runtime UI kit, i18n, privilegi e helper — OBBLIGATORIA
    'freerdp'        # Client `sdl-freerdp3` / `xfreerdp3` — OBBLIGATORIA: trasporto RDP Windows 365
    'sdl3'           # Libreria `SDL3` per backend multi-monitor FreeRDP + shim `libw365_multimon_fix.so`
    'webkitgtk-6.0'  # WebKitGTK 6.0 per finestra SSO Microsoft Entra integrata (`_oauth`)
    'niri'           # Compositor Wayland per modalità multi-monitor su TTY dedicata (`nc-w365-tty`)
)
NC_OPTDEPS_WIN_W365=(
    'nc-win-freerdp-teams-redir: Teams VDI WebRTC media redirection & AI background effects (/dvc:teams-redir)'
    'brave-bin: isolated Microsoft Teams Wayland web app profile (w365 teams)'
)

NC_DEPS_WIN_TEAMS_REDIR=(
    'freerdp'         # Host FreeRDP 3 e libfreerdp3/libwinpr3 per caricamento DVC /dvc:teams-redir
    'sdl3'            # Fallback finestra video overlay hardware `teams-redir-video` (X11 / windowed)
    'gtk4'             # Backend GTK4/GDK per overlay Wayland `teams-redir-video`
    'gtk4-layer-shell' # Superfici `zwlr_layer_shell_v1` OVERLAY per `teams-redir-video`
    'cairo'           # Rendering e maschera `RGNDATA` (clipping UI Teams + finestre Windows)
    'glib2'           # GLib/GObject/GIO usati da `libteams-redir-client.so`
    'libpng'          # Decoding PNG in-process per sfondi virtuali Teams (senza glycin/bwrap)
    'gdk-pixbuf2'     # Fallback decoding immagini per formati non PNG/JPEG
    'curl'            # Download sfondi https:// Teams e modello RVM al volo se assente
    'protobuf'        # `libprotobuf-lite` richiesta dal runtime ONNX Runtime standalone
    'abseil-cpp'      # Runtime C++ Abseil usato da protobuf/ONNX Runtime
    'gcc-libs'        # `libstdc++` e `libgcc_s` per plugin Rust/C++ e ONNX Runtime
)
NC_OPTDEPS_WIN_TEAMS_REDIR=(
    'onnxruntime-opt-cuda: optional NVIDIA CUDA GPU acceleration for Teams VDI background effects'
    'onnxruntime-cpu: optional system ONNX Runtime override'
)

# ------------------------------------------------------------------------------
# 17. `nc-ai` + `nc-ai-gemini` — Assistente AI Modulare + Provider Google Gemini
# ------------------------------------------------------------------------------
NC_DEPS_AI=(
    'nc-ui-core'   # Runtime UI kit, GTK4/LayerShell, EmbeddedTuiWidget, i18n — OBBLIGATORIA
    'tmux'         # Server tmux privato isolato per tutte le corsie di esecuzione osservabili — OBBLIGATORIA
    'bubblewrap'   # Sandbox kernel `bwrap` (devpts privato, blocco socket/display, --ro-bind in RO) — OBBLIGATORIA
    'openssh'      # Client SSH interattivo nelle corsie tmux per host remoti — OBBLIGATORIA
    'wl-clipboard' # `wl-copy` / `wl-paste` (testo e immagini PNG in clipboard) — OBBLIGATORIA
)
NC_OPTDEPS_AI=(
    'nc-ai-gemini: Google Gemini provider plugin (auto-updating model catalog, Thinking, Search, Vision, Voice STT & Deep Research)'
    'pipewire-audio: pw-record voice dictation for AI composer microphone input'
    'grim: Wayland screen region capture for multimodal Vision attachments'
    'slurp: interactive Wayland region selection for screen capture'
    'ghostty: external terminal for popping out AI tmux lanes (or kitty/foot/alacritty)'
)
NC_DEPS_AI_GEMINI=(
    'nc-ai'        # Core assistente AI, worker daemon, SQLite catalog & UI — OBBLIGATORIA
)

# ==============================================================================
# 16. LISTE PACCHETTI PER LIVE RECOVERY (`nc-rescue` / `pacstrap`)
# ==============================================================================
# Tutto ciò che serve in Live RAM recovery (profilo `base` vs `full`, con/senza
# desktop Niri+Waybar, più `--sync-ncui` per aggiornare recovery esistenti senza rebuild).
# ==============================================================================

# Pacchetti base sempre inclusi in ogni Live Recovery SquashFS (CLI + resilience + GTK4 core)
NC_RECOVERY_CORE_PKGS=(
    'base'                 # Sistema base Arch (`systemd`, `util-linux`, `coreutils`, `procps-ng`, `pacman`, `shadow`, `tar`, ecc.) — OBBLIGATORIA
    'mkinitcpio'           # Hook `recovery-ram` e ricostruzione initramfs — OBBLIGATORIA
    'cryptsetup'           # Sblocco volumi LUKS2 durante recovery/restore — OBBLIGATORIA
    'lvm2'                 # Snapshot e deploy LV (`nc-snap`, `nc-golden`, `nc-chroot`) — OBBLIGATORIA
    'btrfs-progs'          # Eventuale recovery Btrfs — OBBLIGATORIA in recovery universale
    'dosfstools'           # Formattazione/riparazione ESP FAT32 (`mkfs.fat`) — OBBLIGATORIA
    'e2fsprogs'            # Formattazione/fsck ext4 (`mkfs.ext4`, `e2fsck`) — OBBLIGATORIA
    'gptfdisk'             # Partizionamento GPT (`sgdisk`) — OBBLIGATORIA
    'parted'               # Gestione/probing partizioni (`parted`, `partprobe`) — OBBLIGATORIA
    'efibootmgr'           # Modifica voci EFI NVRAM — OBBLIGATORIA
    'sbctl'                # Verifica/firma Secure Boot UKI in recovery — OBBLIGATORIA in recovery
    'arch-install-scripts' # `arch-chroot` / `pacstrap` per chroot e reinstall — OBBLIGATORIA
    'squashfs-tools'       # Montaggio/edit/rebuild SquashFS dalla live — OBBLIGATORIA
    'pv'                   # Progresso streaming `nc-golden` / `nc-vault` — OBBLIGATORIA
    'zstd'                 # Decompressione/compressione Golden Image & SquashFS — OBBLIGATORIA
    'rsync'                # Sync Vault NAS e ripristino file — OBBLIGATORIA
    'cifs-utils'           # Mount share SMB NAS (`NASUS`) da live — OBBLIGATORIA in recovery
    'nfs-utils'            # Mount share NFS NAS da live — OBBLIGATORIA in recovery
    'openssh'              # Tunnel/sync SSH verso NAS e debug remoto — OBBLIGATORIA
    'smartmontools'        # Diagnostica S.M.A.R.T. dischi prima del restore — OBBLIGATORIA in recovery
    'nvme-cli'             # Diagnostica NVMe prima del restore — OBBLIGATORIA in recovery
    'networkmanager'       # Connettività LAN/Wi-Fi/VPN immediata da GUI e `nmcli` — OBBLIGATORIA
    'sudo'                 # Regole `/etc/sudoers.d/ncui-*` e comandi privilegiati — OBBLIGATORIA
    'polkit'               # `pkexec` fallback e servizi sistema — OBBLIGATORIA
    'zsh'                  # Shell interattiva predefinita — OBBLIGATORIA in recovery NC-UI
    'btop'                 # Monitor risorse embedded in Control Center — OBBLIGATORIA in recovery
    'neovim'               # Editor file di emergenza in TTY/chroot — OBBLIGATORIA in recovery
    'python'               # Runtime NC-UI — OBBLIGATORIA
    'python-gobject'       # PyGObject GTK4/LayerShell per GUI NC-UI — OBBLIGATORIA
    'python-cairo'         # PyCairo per Canvas UI (`nc-ctl-py`, Control Center, popup) — OBBLIGATORIA
    'gtk4'                 # Toolkit GTK4 — OBBLIGATORIA
    'gtk4-layer-shell'     # Layer-shell Wayland GTK4 per popup e bar/shell — OBBLIGATORIA
    'cairo'                # Cairo C lib — OBBLIGATORIA
    'pango'                # Pango/PangoCairo text rendering — OBBLIGATORIA
    'gdk-pixbuf2'          # `GdkPixbuf` per immagini, icone e screenshot preview — OBBLIGATORIA
    'libvterm'             # `libvterm.so.0` per terminale embedded Restore/Save/Logs — OBBLIGATORIA
    'tmux'                 # Persistenza sessioni terminali embedded (Restore/Save/Chroot/Shell) — OBBLIGATORIA
    'pciutils'             # `lspci` per telemetria GPU e diagnostica hardware — OBBLIGATORIA
    'iproute2'             # `ip`, `ss` per rete e firewall — OBBLIGATORIA
    'iputils'              # `ping` per reachability NAS e gateway — OBBLIGATORIA
    'curl'                 # `curl` per fetch rete/IP WAN — OBBLIGATORIA
)

# Pacchetti opzionali di utilità CLI, Wayland clipboard/capture e audio filtrati sui repo Arch
NC_RECOVERY_OPT_PKGS=(
    'zsh-autosuggestions'     # Plugin Zsh configurabile in Personalization -> Zsh
    'zsh-syntax-highlighting' # Plugin Zsh configurabile in Personalization -> Zsh
    'limine'                  # Reinstall/config Limine dall'ambiente recovery
    'hdparm'                  # Diagnostica/parametri SATA
    'ddrescue'                # Recupero blocchi da dischi danneggiati
    'testdisk'                # Recupero tabelle partizioni / file persi
    'iwd'                     # Diagnostica Wi-Fi alternativa
    'bind'                    # `dig` DNS diagnostics
    'wget'                    # Fallback HTTP CLI
    'ethtool'                 # Diagnostica link NIC cablate
    'tcpdump'                 # Analisi traffico rete di emergenza
    'lsof'                    # File/socket aperti su dischi prima dell'umount
    'usbutils'                # `lsusb` diagnostica USB
    'strace'                  # Debug chiamate di sistema
    'vim'                     # Editor fallback
    'less'                    # Pager standard
    'jq'                      # Query JSON per `nc-notify` e Waybar `custom/telegram`
    'git'                     # Gestione repo / PKGBUILD AUR
    'nvtop'                   # Monitor GPU embedded in Power -> GPU
    'nftables'                # Motore firewall `nft`
    'pipewire'                # Server audio PipeWire
    'wireplumber'             # Session manager PipeWire (`wpctl`)
    'pipewire-pulse'          # Layer `pactl` su PipeWire
    'pipewire-audio'          # `pw-play` audio test
    'libpulse'                # `pactl` / `pacat` per mixer audio e barra Waybar
    'wl-clipboard'            # `wl-copy` / `wl-paste` (essenziale per clipboard & capture)
    'cliphist'                # Cronologia appunti barra (`custom/cliphist` + `plugin_clipboard.py`)
    'grim'                    # Cattura screenshot Wayland (`plugin_capture.py`)
    'slurp'                   # Selezione regione screenshot (`plugin_capture.py`)
    'playerctl'               # Controlli MPRIS barra (`custom/media` + `plugin_media.py`)
    'cpupower'                # Governor CPU
    'alsa-utils'              # `speaker-test`
    'sshfs'                   # Mount NAS SSHFS se configurato
    'expac'                   # Metadati estesi pacchetti nel tab Updates
)

# Extra inclusi quando il profilo recovery scelto è `full` (tutti gli `optdepends` feature)
NC_RECOVERY_FULL_EXTRA_PKGS=(
    'ffmpeg'           # Video wallpaper + estrazione frame preview
    'python-pillow'    # Fallback opzionale Python Pillow (il binario Rust `nc-asciifier` usa `gdk-pixbuf2`/`cairo`/`pango`)
    'libnotify'        # `notify-send` wrapper e test notifiche
    'swaync'           # Backend centro notifiche (`swaync-client`)
    'satty'            # Annotazione screenshot opzionale (se selezionata nel popup Capture)
    'wireguard-tools'  # Gestione tunnel WireGuard
    'lm_sensors'       # Sensori termici scheda madre/ventole
    'bluez-utils'      # Bluetooth controller & gamepad (`bluetoothctl`)
    'cups'             # Daemon e coda stampa (opzionale)
    'cups-filters'     # Filtri driverless/foomatic CUPS (opzionale)
    'avahi'            # mDNS discovery stampanti (opzionale)
    'nut'              # Telemetria UPS (`upsc`)
    'evtest'           # Diagnostica input evdev
    'brightnessctl'    # Retroilluminazione pannelli laptop
    'usbguard'         # Policy USBGuard
    'pacman-contrib'   # `checkupdates`, `paccache`, `bacman`
    'flatpak'          # Tab Updates -> Flatpak
    'awww'             # Wallpaper daemon animato/statico
    'yt-dlp'           # Sorgenti video YouTube
    'yazi'             # File manager embedded per picker media/wallpaper
    'hyprlock'         # Lock screen per pulsante Session -> Lock
    'swayidle'         # Timeout spegnimento monitor
    'wev'              # Diagnostica eventi Wayland in Input -> Keyboard
)

# Pacchetti aggiunti quando la Live Recovery include la sessione grafica (`want_desktop == 1`)
NC_RECOVERY_DESKTOP_PKGS=(
    'niri'                     # Compositor Wayland principale
    'ghostty'                  # Terminale esterno predefinito
    'fuzzel'                   # App launcher predefinito
    'polkit-gnome'             # Agent PolicyKit grafico su Niri
    'ttf-jetbrains-mono-nerd'  # Font monospace completo per terminale e bar
    'noto-fonts'               # Copertura Unicode UI generale
    'xdg-utils'                # `xdg-open`, `xdg-mime`, `xdg-settings`
    'shared-mime-info'         # `update-mime-database` per tab Apps
    'swaync'                   # Daemon notifiche
    'gsfonts'                  # Font `Courier` di `theme.toml`
    'ttf-dejavu'               # Fallback font monospace/sans
    'otf-font-awesome'         # Glifi icone fallback
    'ttf-nerd-fonts-symbols'   # Icone Nerd Font usate in tutta l'interfaccia
    'otf-ipafont'              # Glifi giapponesi Katakana per `nc-matrix`
)

# Pacchetti sincronizzati automaticamente da `nc-rescue --sync-ncui` sulle recovery esistenti
NC_RECOVERY_SYNC_PKGS=(
    'libvterm'
    'tmux'
    'python-cairo'
    'cliphist'
    'wl-clipboard'
    'grim'
    'slurp'
    'playerctl'
    'jq'
    'libpulse'
    'awww'
    'swaync'
    'libnotify'
    'pacman-contrib'
    'shared-mime-info'
    'cpupower'
    'alsa-utils'
    'ttf-dejavu'
    'otf-font-awesome'
    'otf-ipafont'
    'zsh-autosuggestions'
    'zsh-syntax-highlighting'
)

# ==============================================================================
# 17. RIFERIMENTO: DIPENDENZE IMPLICITE DI SISTEMA ARCH (`base` / transitive GTK)
# ==============================================================================
# Già presenti in qualsiasi sistema Arch Linux standard (`base`) o trascinate
# transitivamente da `gtk4`/`niri`, qui documentate per completezza d'audit:
#   - systemd               : systemctl, loginctl, localectl, timedatectl, bootctl, journalctl,
#                             resolvectl, systemd-cryptenroll, systemd-inhibit, systemd-run
#   - util-linux            : lsblk, blkid, sfdisk, findmnt, mountpoint, flock, unshare,
#                             chsh, wipefs, mount, umount
#   - procps-ng             : pgrep, pkill, ps
#   - shadow                : passwd, gpasswd
#   - gdk-pixbuf2           : typelib GdkPixbuf (trascinata da gtk4)
#   - fontconfig            : fc-list, fc-match (trascinata da pango/cairo)
#   - device-mapper         : dmsetup (trascinata da lvm2/cryptsetup)
#   - coreutils/tar/openssl : stat, df, du, sha256sum, numfmt, sync, tar, openssl
# ==============================================================================

# ==============================================================================
# 18. MAPPATURA CROSS-DISTRO (`dnf` Fedora / `apt` Debian, Ubuntu, Linux Mint)
# ==============================================================================
# Single source of truth usata da `nc-ctl doctor`, installer e `dev/vm-lab/provision.py`.
# Requisito minimo Debian/Ubuntu: Debian 13+ (trixie) o Ubuntu 24.04+ (per `gtk4-layer-shell`
# e toolchain Rust moderna). Pacchetti assenti nei repo ufficiali di alcune distro (es.
# `cliphist` su Ubuntu 24.04, `awww` solo Arch/AUR) sono installati in modalità best-effort
# (con fallback `swaybg` / `dunst` dove previsto).

NC_FEDORA_CORE_PKGS=(
    'python3'
    'python3-gobject'
    'python3-cairo'
    'python3-pillow'
    'gtk4'
    'gtk4-layer-shell'
    'gdk-pixbuf2'
    'pango'
    'cairo'
    'libvterm'
    'tmux'
    'NetworkManager'
    'pipewire'
    'pipewire-pulseaudio'
    'wireplumber'
    'pulseaudio-utils'
    'iproute'
    'iputils'
    'pciutils'
    'curl'
    'jq'
    'xdg-utils'
    'polkit'
    'wl-clipboard'
    'grim'
    'slurp'
    'playerctl'
    'libnotify'
    'dejavu-sans-mono-fonts'
    'liberation-mono-fonts'
)

NC_FEDORA_OPT_PKGS=(
    'swaybg'
    'wlr-randr'
    'cliphist'
    'ydotool'
    'nftables'
    'cups'
    'cups-filters'
    'avahi-tools'
    'ghostscript'
    'nut-client'
    'smartmontools'
    'nvme-cli'
    'lm_sensors'
    'bluez'
    'brightnessctl'
    'wireguard-tools'
    'openvpn'
    'iw'
    'upower'
    'power-profiles-daemon'
    'gnupg2'
    'openssh-clients'
    'bubblewrap'
    'btop'
    'alsa-utils'
    'lvm2'
    'cryptsetup'
    'parted'
    'gdisk'
    'e2fsprogs'
    'dosfstools'
    'btrfs-progs'
    'efibootmgr'
    'rsync'
    'squashfs-tools'
    'pv'
    'zstd'
    'ddrescue'
    'testdisk'
    'ffmpeg-free'
    'swaylock'
    'swayidle'
    'flatpak'
    'zsh'
)

NC_DEBIAN_CORE_PKGS=(
    'python3'
    'python3-gi'
    'python3-gi-cairo'
    'python3-cairo'
    'python3-pil'
    'gir1.2-gtk-4.0'
    'gir1.2-gtk4layershell-1.0'
    'libgtk4-layer-shell0'
    'libvterm0'
    'tmux'
    'network-manager'
    'pipewire'
    'pipewire-pulse'
    'wireplumber'
    'pulseaudio-utils'
    'iproute2'
    'iputils-ping'
    'pciutils'
    'curl'
    'jq'
    'xdg-utils'
    'policykit-1'
    'wl-clipboard'
    'grim'
    'slurp'
    'playerctl'
    'libnotify-bin'
    'fonts-dejavu-core'
    'fonts-liberation'
)

NC_DEBIAN_OPT_PKGS=(
    'swaybg'
    'wlr-randr'
    'ydotool'
    'nftables'
    'cups'
    'cups-filters'
    'avahi-utils'
    'ghostscript'
    'nut-client'
    'smartmontools'
    'nvme-cli'
    'lm-sensors'
    'bluez'
    'brightnessctl'
    'wireguard-tools'
    'openvpn'
    'iw'
    'upower'
    'power-profiles-daemon'
    'gnupg'
    'openssh-client'
    'bubblewrap'
    'btop'
    'alsa-utils'
    'lvm2'
    'cryptsetup'
    'parted'
    'gdisk'
    'e2fsprogs'
    'dosfstools'
    'btrfs-progs'
    'efibootmgr'
    'rsync'
    'squashfs-tools'
    'pv'
    'zstd'
    'gddrescue'
    'testdisk'
    'ffmpeg'
    'swaylock'
    'swayidle'
    'flatpak'
    'zsh'
    'cliphist'
    'sway-notification-center'
)

# ------------------------------------------------------------------------------
# 19. Pacchetti di compatibilità compositor Wayland (`groups=('ncui-compositors')`)
# ------------------------------------------------------------------------------
NC_DEPS_WM_NIRI=('nc-ui-core' 'niri')
NC_DEPS_WM_SWAY=('nc-ui-core' 'sway')
NC_DEPS_WM_HYPRLAND=('nc-ui-core' 'hyprland')
NC_DEPS_WM_RIVER=('nc-ui-core')
NC_OPTDEPS_WM_RIVER=(
    'river-classic: River Wayland compositor (classic)'
    'river: River Wayland compositor'
    'wlr-randr: monitor resolution, scale & layout control'
    'lswt: active window title probe for nc-bar'
)
NC_DEPS_WM_QTILE=('nc-ui-core' 'qtile')
NC_OPTDEPS_WM_QTILE=('wlr-randr: monitor resolution, scale & layout control')
NC_DEPS_WM_WAYFIRE=('nc-ui-core' 'wayfire')
NC_OPTDEPS_WM_WAYFIRE=('wlr-randr: monitor resolution, scale & layout control')
NC_DEPS_WM_LABWC=('nc-ui-core' 'labwc')
NC_OPTDEPS_WM_LABWC=('wlr-randr: monitor resolution, scale & layout control')

# ------------------------------------------------------------------------------
# 20. Pacchetti di compatibilità bootloader (`groups=('ncui-bootloaders')`)
# ------------------------------------------------------------------------------
NC_DEPS_BOOT_LIMINE=('nc-bootloader')
NC_OPTDEPS_BOOT_LIMINE=('limine: Limine bootloader')
NC_DEPS_BOOT_GRUB=('nc-bootloader')
NC_OPTDEPS_BOOT_GRUB=('grub: GNU GRUB2 bootloader')
NC_DEPS_BOOT_SYSTEMD=('nc-bootloader')
NC_DEPS_BOOT_REFIND=('nc-bootloader')
NC_OPTDEPS_BOOT_REFIND=('refind: rEFInd EFI boot manager')

# Dipendenze di compilazione per workspace Rust nativo e `nc-matrix` (C11/GTK4) su Fedora/Debian 13+/Ubuntu 24.04+/Mint
NC_FEDORA_MATRIX_BUILD_PKGS=(
    'gcc'
    'make'
    'pkgconfig'
    'cargo'
    'rustc'
    'gtk4-devel'
    'gtk4-layer-shell-devel'
    'gdk-pixbuf2-devel'
    'pango-devel'
    'cairo-devel'
    'libepoxy-devel'
    'ncurses-devel'
    'wayland-devel'
    'mesa-libEGL-devel'
)

NC_DEBIAN_MATRIX_BUILD_PKGS=(
    'gcc'
    'make'
    'pkg-config'
    'cargo'
    'rustc'
    'libgtk-4-dev'
    'libgtk4-layer-shell-dev'
    'libgdk-pixbuf-2.0-dev'
    'libpango1.0-dev'
    'libcairo2-dev'
    'libepoxy-dev'
    'libncurses-dev'
    'libwayland-dev'
    'libegl-dev'
)
# ==============================================================================
