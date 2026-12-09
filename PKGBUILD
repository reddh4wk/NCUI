# Maintainer: NC-UI Contributors
# Centralized dependency manifest (single source of truth shared with nc-rescue):
#   dependencies.sh
pkgbase=nc-ui
pkgname=(
    'nc-ui'
    'nc-ui-core'
    'nc-ui-control-center'
    'nc-ui-bar'
    'nc-ui-notification'
    'nc-ui-input-daemons'
    'nc-resilience'
    'nc-bootloader'
    'nc-calendar'
    'nc-nftables'
    'nc-nut'
    'nc-print'
    'nc-asciifier'
    'nc-video-wallpaper'
    'nc-matrix'
    'nc-win-w365'
    'nc-win-freerdp-teams-redir'
    'nc-ai'
    'nc-ai-gemini'
    'nc-wm-niri'
    'nc-wm-sway'
    'nc-wm-hyprland'
    'nc-wm-river'
    'nc-wm-qtile'
    'nc-wm-wayfire'
    'nc-wm-labwc'
    'nc-boot-limine'
    'nc-boot-grub'
    'nc-boot-systemd'
    'nc-boot-refind'
)
pkgver=1.0.0
pkgrel=10
arch=('x86_64')
url='https://github.com/reddh4wk/ncui'
license=('MIT')
source=()

source "${startdir:-.}/dependencies.sh"
makedepends=("${NC_MAKEDEPENDS[@]}")

_install_py_dir() {
    local src_dir="$1"
    local rel_dst="$2"
    install -d "$pkgdir/usr/lib/ncui/$rel_dst"
    local f
    for f in "$src_dir"/*.py; do
        [[ -f "$f" ]] || continue
        install -m644 "$f" "$pkgdir/usr/lib/ncui/$rel_dst/$(basename "$f")"
    done
}

build() {
    export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/ncui-rust-target}"
    export TMPDIR="${TMPDIR:-${XDG_CACHE_HOME:-$HOME/.cache}/ncui-tmp}"
    mkdir -p "$CARGO_TARGET_DIR" "$TMPDIR"
    local _cargs=(--release --locked --manifest-path "$startdir/rust/Cargo.toml" --workspace)
    cargo build --offline "${_cargs[@]}" || cargo build "${_cargs[@]}"

    rm -rf "$srcdir/nc-matrix"
    cp -r "$startdir/packages/nc-wallpapers/nc-matrix" "$srcdir/nc-matrix"
    make -C "$srcdir/nc-matrix" OPT_FLAGS="" TARGET=nc-matrix

    gcc -shared -fPIC -O2 $(pkg-config --cflags sdl3 freerdp3) \
        "$startdir/packages/nc-ui-tools/nc-win-w365/src/multimon_fix.c" \
        -o "$srcdir/libw365_multimon_fix.so" -ldl

    gcc -shared -fPIC -O2 $(pkg-config --cflags freerdp3) \
        "$startdir/packages/nc-ui-tools/nc-win-w365/src/aad_auth_shim.c" \
        -o "$srcdir/libw365_aad_auth.so" -ldl

    bash "$startdir/packages/nc-ui-tools/nc-win-freerdp-teams-redir/bin/nc-w365-teams-redir-build" \
        --stage-pkg "$srcdir/teams-redir-pkg"
}

_compile_pkg_py() {
    if [[ -d "$pkgdir/usr/lib/ncui" ]]; then
        python -m compileall -q -f -d /usr/lib/ncui "$pkgdir/usr/lib/ncui"
    fi
}

package_nc-ui() {
    arch=('any')
    pkgdesc='NC-UI complete desktop Control Center, native status bar, popups and resilience suite (meta-package)'
    depends=("${NC_DEPS_META[@]}")
    optdepends=("${NC_OPTDEPS_META[@]}")
    :
}

package_nc-ui-core() {
    arch=('x86_64')
    options=('!lto')
    groups=('ncui')
    pkgdesc='NC-UI core runtime, native nc-ctl IPC dispatcher, Cairo/Pango UI kit, locales and default schemas'
    install=nc-ui.install
    depends=("${NC_DEPS_CORE[@]}")
    optdepends=("${NC_OPTDEPS_CORE[@]}")

    local _src="$startdir/packages"
    local _rbin="${CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/ncui-rust-target}/release"

    install -Dm755 "$_rbin/nc-ctl" "$pkgdir/usr/bin/nc-ctl"
    install -Dm755 "$_src/nc-ui-core/bin/nc-ctl" "$pkgdir/usr/lib/ncui/bin/nc-ctl-py"
    install -Dm644 "$startdir/dependencies.sh" "$pkgdir/usr/share/ncui/dependencies.sh"

    _install_py_dir "$_src/nc-ui-core/core" "core"
    _install_py_dir "$_src/nc-ui-core/core/compositors" "core/compositors"
    _install_py_dir "$_src/nc-ui-core/ui" "ui"
    _install_py_dir "$_src/nc-ui-core/panels" "panels"
    _compile_pkg_py

    install -d "$pkgdir/usr/share/ncui/locales/help/en" "$pkgdir/usr/share/ncui/locales/help/it"
    install -m644 "$_src/nc-ui-core/locales/en.toml" "$_src/nc-ui-core/locales/it.toml" \
        "$pkgdir/usr/share/ncui/locales/"
    install -m644 "$_src/nc-ui-core/locales/help/en.toml" "$_src/nc-ui-core/locales/help/it.toml" \
        "$pkgdir/usr/share/ncui/locales/help/"
    install -m644 "$_src/nc-ui-core/locales/help/en"/*.toml "$pkgdir/usr/share/ncui/locales/help/en/"
    install -m644 "$_src/nc-ui-core/locales/help/it"/*.toml "$pkgdir/usr/share/ncui/locales/help/it/"

    install -d "$pkgdir/usr/share/ncui/assets/cursors/ncui-cursor"
    install -m644 "$_src/nc-ui-core/assets/cursors/ncui-cursor"/* \
        "$pkgdir/usr/share/ncui/assets/cursors/ncui-cursor/"
    if [[ -d "$_src/nc-ui-core/assets/fonts" ]]; then
        install -d "$pkgdir/usr/share/ncui/assets/fonts"
        install -m644 "$_src/nc-ui-core/assets/fonts"/* \
            "$pkgdir/usr/share/ncui/assets/fonts/"
    fi
    install -m644 \
        "$_src/nc-ui-core/assets/logo.svg" \
        "$_src/nc-ui-core/assets/ascii_logo.txt" \
        "$pkgdir/usr/share/ncui/assets/"

    install -d "$pkgdir/usr/share/ncui/plugins"

    install -d "$pkgdir/usr/share/ncui/config/ncui"
    install -m644 \
        "$_src/nc-ui-core/config/ncui/config.toml" \
        "$_src/nc-ui-core/config/ncui/theme.toml" \
        "$_src/nc-ui-core/config/ncui/firewall_rules.json" \
        "$_src/nc-ui-core/config/ncui/notifications_rules.json" \
        "$_src/nc-ui-core/config/ncui/resilience.example.toml" \
        "$_src/nc-ui-core/config/ncui/shortcuts_store.json" \
        "$_src/nc-ui-core/config/ncui/sudoers_state.json" \
        "$pkgdir/usr/share/ncui/config/ncui/"

    install -Dm644 "$_src/nc-wallpapers/nc-matrix/LICENSE" "$pkgdir/usr/share/licenses/nc-ui-core/LICENSE"
}

package_nc-ui-control-center() {
    arch=('any')
    groups=('ncui')
    pkgdesc='NC-UI desktop Control Center panels, engines and privileged helpers'
    depends=("${NC_DEPS_CONTROL_CENTER[@]}")
    optdepends=("${NC_OPTDEPS_CONTROL_CENTER[@]}")

    local _src="$startdir/packages"

    install -Dm755 "$_src/nc-ui-control-center/bin/nc-nightlight" "$pkgdir/usr/bin/nc-nightlight"

    install -d "$pkgdir/usr/lib/ncui/sbin"
    install -m755 \
        "$_src/nc-ui-control-center/libexec/ncui/nc-disks" \
        "$_src/nc-ui-control-center/libexec/ncui/nc-fan-profile" \
        "$_src/nc-ui-control-center/libexec/ncui/nc-posture" \
        "$_src/nc-ui-control-center/libexec/ncui/nc-usbguard" \
        "$pkgdir/usr/lib/ncui/sbin/"

    _install_py_dir "$_src/nc-ui-control-center/panels" "panels"
    _compile_pkg_py
}

package_nc-ui-bar() {
    arch=('x86_64')
    options=('!lto')
    groups=('ncui')
    pkgdesc='NC-UI native Rust/GTK4 LayerShell status bar, micro-popups and layout manager'
    depends=("${NC_DEPS_BAR[@]}")
    optdepends=("${NC_OPTDEPS_BAR[@]}")
    provides=('nc-ui-waybar')
    conflicts=('nc-ui-waybar')
    replaces=('nc-ui-waybar')

    local _src="$startdir/packages"
    local _rbin="${CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/ncui-rust-target}/release"

    install -d "$pkgdir/usr/bin"
    install -m755 \
        "$_rbin/nc-bar" \
        "$_src/nc-ui-bar/bin/nc-bar-agent" \
        "$_src/nc-ui-bar/bin/nc-telegram-status" \
        "$pkgdir/usr/bin/"

    _install_py_dir "$_src/nc-ui-bar/bar" "bar"
    _install_py_dir "$_src/nc-ui-bar/panels" "panels"
    _compile_pkg_py

    install -d "$pkgdir/usr/share/ncui/config/bar"
    install -m644 \
        "$_src/nc-ui-bar/config/bar/config.jsonc" \
        "$_src/nc-ui-bar/config/bar/style.css" \
        "$pkgdir/usr/share/ncui/config/bar/"
}

package_nc-ui-notification() {
    arch=('any')
    groups=('ncui')
    pkgdesc='NC-UI notification daemon helper, popup host and history panel'
    depends=("${NC_DEPS_NOTIFICATION[@]}")
    optdepends=("${NC_OPTDEPS_NOTIFICATION[@]}")

    local _src="$startdir/packages"

    install -d "$pkgdir/usr/bin"
    install -m755 \
        "$_src/nc-ui-notification/bin/nc-notify" \
        "$_src/nc-ui-notification/bin/nc-notify-popup" \
        "$_src/nc-ui-notification/bin/nc-record-notification" \
        "$pkgdir/usr/bin/"

    _install_py_dir "$_src/nc-ui-notification/panels" "panels"
    _compile_pkg_py

    install -d "$pkgdir/usr/share/ncui/plugins"
    ln -s "/usr/lib/ncui/panels/plugin_notifications.py" "$pkgdir/usr/share/ncui/plugins/plugin_notifications.py"
}

package_nc-ui-input-daemons() {
    arch=('x86_64')
    options=('!lto')
    groups=('ncui')
    pkgdesc='NC-UI native Rust uinput macro player, controller mapper daemon and input panels'
    depends=("${NC_DEPS_INPUT_DAEMONS[@]}")
    optdepends=("${NC_OPTDEPS_INPUT_DAEMONS[@]}")

    local _src="$startdir/packages"
    local _rbin="${CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/ncui-rust-target}/release"

    install -d "$pkgdir/usr/bin"
    install -m755 \
        "$_rbin/nc-macro-play" \
        "$_rbin/nc-pad-mapper" \
        "$pkgdir/usr/bin/"

    _install_py_dir "$_src/nc-ui-input-daemons/core" "core"
    _install_py_dir "$_src/nc-ui-input-daemons/panels" "panels"
    install -Dm755 "$_src/nc-ui-input-daemons/libexec/ncui/nc-keyd" \
        "$pkgdir/usr/lib/ncui/sbin/nc-keyd"
    _compile_pkg_py
}

package_nc-resilience() {
    arch=('any')
    groups=('ncui')
    pkgdesc='NC-UI system resilience suite: LVM snapshots, vault sync, golden images and recovery UKI'
    depends=("${NC_DEPS_RESILIENCE[@]}")
    optdepends=("${NC_OPTDEPS_RESILIENCE[@]}")

    local _src="$startdir/packages"

    install -d "$pkgdir/usr/lib/ncui/sbin" "$pkgdir/usr/bin"
    install -m755 \
        "$_src/nc-resilience/libexec/ncui/nc-chroot" \
        "$_src/nc-resilience/libexec/ncui/nc-golden" \
        "$_src/nc-resilience/libexec/ncui/nc-hanoi" \
        "$_src/nc-resilience/libexec/ncui/nc-rescue" \
        "$_src/nc-resilience/libexec/ncui/nc-snap" \
        "$_src/nc-resilience/libexec/ncui/nc-vault" \
        "$pkgdir/usr/lib/ncui/sbin/"
    install -m644 \
        "$_src/nc-resilience/libexec/ncui/nc-cli-ui.sh" \
        "$pkgdir/usr/lib/ncui/sbin/"

    local cli
    for cli in nc-chroot nc-golden nc-hanoi nc-rescue nc-snap nc-vault; do
        ln -s "/usr/lib/ncui/sbin/$cli" "$pkgdir/usr/bin/$cli"
    done

    _install_py_dir "$_src/nc-resilience/panels" "panels"
    _compile_pkg_py
}

package_nc-bootloader() {
    arch=('any')
    groups=('ncui')
    pkgdesc='NC-UI bootloader, kernel cmdline, UKI and UEFI NVRAM management panels'
    depends=("${NC_DEPS_BOOTLOADER[@]}")
    optdepends=("${NC_OPTDEPS_BOOTLOADER[@]}")

    local _src="$startdir/packages"
    _install_py_dir "$_src/nc-ui-tools/nc-bootloader/panels" "panels"
    _install_py_dir "$_src/nc-ui-tools/nc-bootloader/core/bootloaders" "core/bootloaders"
    install -Dm755 "$_src/nc-ui-tools/nc-bootloader/libexec/ncui/nc-boot-ctl" \
        "$pkgdir/usr/lib/ncui/sbin/nc-boot-ctl"
    _compile_pkg_py
}

package_nc-calendar() {
    arch=('any')
    groups=('ncui')
    pkgdesc='NC-UI calendar panel and status bar calendar popup'
    depends=("${NC_DEPS_CALENDAR[@]}")

    local _src="$startdir/packages"
    _install_py_dir "$_src/nc-ui-tools/nc-calendar/panels" "panels"
    _compile_pkg_py

    install -d "$pkgdir/usr/share/ncui/plugins"
    ln -s "/usr/lib/ncui/panels/plugin_calendar.py" "$pkgdir/usr/share/ncui/plugins/plugin_calendar.py"
}

package_nc-nftables() {
    arch=('any')
    groups=('ncui')
    pkgdesc='NC-UI nftables firewall rules, chains and connections panels'
    depends=("${NC_DEPS_NFTABLES[@]}")

    local _src="$startdir/packages"
    _install_py_dir "$_src/nc-ui-tools/nc-nftables/panels" "panels"
    _compile_pkg_py
}

package_nc-nut() {
    arch=('any')
    groups=('ncui')
    pkgdesc='NC-UI Network UPS Tools (NUT) monitoring panel and popup'
    depends=("${NC_DEPS_NUT[@]}")

    local _src="$startdir/packages"
    _install_py_dir "$_src/nc-ui-tools/nc-nut/panels" "panels"
    _compile_pkg_py

    install -d "$pkgdir/usr/share/ncui/plugins"
    ln -s "/usr/lib/ncui/panels/plugin_ups.py" "$pkgdir/usr/share/ncui/plugins/plugin_ups.py"
}

package_nc-print() {
    arch=('any')
    groups=('ncui')
    pkgdesc='NC-UI CUPS printer discovery, queue and server panels'
    depends=("${NC_DEPS_PRINT[@]}")
    optdepends=("${NC_OPTDEPS_PRINT[@]}")

    local _src="$startdir/packages"
    _install_py_dir "$_src/nc-ui-tools/nc-print/panels" "panels"
    _compile_pkg_py

    install -d "$pkgdir/usr/share/ncui/plugins"
    ln -s "/usr/lib/ncui/panels/plugin_printers.py" "$pkgdir/usr/share/ncui/plugins/plugin_printers.py"
}

package_nc-asciifier() {
    arch=('x86_64')
    options=('!lto')
    groups=('ncui')
    pkgdesc='NC-UI native Rust image/frame ASCII art wallpaper renderer'
    depends=("${NC_DEPS_ASCIIFIER[@]}")
    optdepends=("${NC_OPTDEPS_ASCIIFIER[@]}")

    local _src="$startdir/packages"
    local _rbin="${CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/ncui-rust-target}/release"
    install -Dm755 "$_rbin/nc-asciifier" "$pkgdir/usr/lib/ncui/bin/nc-asciifier"
    _install_py_dir "$_src/nc-wallpapers/nc-asciifier/core" "core"
    _compile_pkg_py
}

package_nc-video-wallpaper() {
    arch=('x86_64')
    options=('!lto')
    groups=('ncui')
    pkgdesc='NC-UI native Rust/GTK4 Wayland animated video wallpaper daemon'
    depends=("${NC_DEPS_VIDEO_WALLPAPER[@]}")
    optdepends=("${NC_OPTDEPS_VIDEO_WALLPAPER[@]}")

    local _rbin="${CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/ncui-rust-target}/release"
    install -Dm755 "$_rbin/nc-video-wallpaper" \
        "$pkgdir/usr/bin/nc-video-wallpaper"
}

package_nc-matrix() {
    pkgdesc='High-performance C11/EGL/Wayland & TTY Matrix digital rain engine'
    groups=('ncui')
    depends=("${NC_DEPS_MATRIX[@]}")
    optdepends=("${NC_OPTDEPS_MATRIX[@]}")
    conflicts=('ncmatrix')
    replaces=('ncmatrix')

    make -C "$srcdir/nc-matrix" DESTDIR="$pkgdir" PREFIX=/usr TARGET=nc-matrix install
}

package_nc-win-w365() {
    arch=('x86_64')
    groups=('nc-windows')
    pkgdesc='NC-UI Windows 365 Cloud PC client, ultrawide multimon shim, Control Center panel & dedicated TTY launcher'
    depends=("${NC_DEPS_WIN_W365[@]}")
    optdepends=("${NC_OPTDEPS_WIN_W365[@]}")
    conflicts=('nc-windows')
    replaces=('nc-windows')

    local _wsrc="$startdir/packages/nc-ui-tools/nc-win-w365"

    install -Dm755 "$_wsrc/bin/w365" "$pkgdir/usr/bin/w365"
    install -Dm755 "$_wsrc/libexec/ncui/nc-w365-tty" "$pkgdir/usr/lib/ncui/sbin/nc-w365-tty"
    install -Dm755 "$srcdir/libw365_multimon_fix.so" "$pkgdir/usr/lib/ncui/libw365_multimon_fix.so"
    install -Dm755 "$srcdir/libw365_aad_auth.so" "$pkgdir/usr/lib/ncui/libw365_aad_auth.so"

    _install_py_dir "$_wsrc/core" "core"
    _install_py_dir "$_wsrc/panels" "panels"
    _compile_pkg_py

    install -d "$pkgdir/usr/share/ncui/plugins"
    ln -s "/usr/lib/ncui/panels/plugin_w365.py" "$pkgdir/usr/share/ncui/plugins/plugin_w365.py"

    install -d "$pkgdir/usr/share/ncui/w365/windows"
    install -m644 \
        "$_wsrc/share/w365/windows/setup-teams-bridge.ps1" \
        "$_wsrc/share/w365/windows/open-clipboard-in-linux-teams.cmd" \
        "$pkgdir/usr/share/ncui/w365/windows/"

    install -d "$pkgdir/usr/share/applications"
    install -m644 \
        "$_wsrc/applications/w365-cloudpc.desktop" \
        "$_wsrc/applications/w365-multimon.desktop" \
        "$_wsrc/applications/w365-teams.desktop" \
        "$pkgdir/usr/share/applications/"
}

package_nc-win-freerdp-teams-redir() {
    arch=('x86_64')
    groups=('nc-windows')
    options=('!strip')
    pkgdesc='Microsoft Teams VDI WebRTC media redirection plugin for FreeRDP 3 with RVM ONNX background effects'
    depends=("${NC_DEPS_WIN_TEAMS_REDIR[@]}")
    optdepends=("${NC_OPTDEPS_WIN_TEAMS_REDIR[@]}")
    provides=('freerdp-teams-redir')
    conflicts=('freerdp-teams-redir')

    local _tsrc="$startdir/packages/nc-ui-tools/nc-win-freerdp-teams-redir"
    local _stage="$srcdir/teams-redir-pkg"

    install -Dm755 "$_stage/libteams-redir-client.so" "$pkgdir/usr/lib/freerdp3/libteams-redir-client.so"
    install -Dm755 "$_stage/teams-redir-video" "$pkgdir/usr/lib/freerdp3/teams-redir-video"
    install -Dm755 "$_tsrc/bin/nc-w365-teams-redir-build" "$pkgdir/usr/bin/nc-w365-teams-redir-build"
    install -Dm644 \
        "$_tsrc/share/w365/teams-redir-background-effects.patch" \
        "$pkgdir/usr/share/ncui/w365/teams-redir-background-effects.patch"
    install -Dm644 \
        "$_stage/rvm_mobilenetv3_fp32.onnx" \
        "$pkgdir/usr/share/ncui/w365/rvm_mobilenetv3_fp32.onnx"

    install -d "$pkgdir/usr/lib/ncui/onnxruntime"
    cp -a "$_stage/onnxruntime/." "$pkgdir/usr/lib/ncui/onnxruntime/"
}

package_nc-ai() {
    arch=('any')
    groups=('ncui-extras')
    pkgdesc='NC-UI provider-agnostic AI system assistant core, Control Center panel, nc-bar plugin & isolated tmux lanes'
    depends=("${NC_DEPS_AI[@]}")
    optdepends=("${NC_OPTDEPS_AI[@]}")

    local _aisrc="$startdir/packages/nc-ui-tools/nc-ai"

    install -Dm755 "$_aisrc/bin/nc-ai" "$pkgdir/usr/bin/nc-ai"

    _install_py_dir "$_aisrc/core" "core"
    _install_py_dir "$_aisrc/panels" "panels"
    _compile_pkg_py

    install -d "$pkgdir/usr/share/ncui/plugins"
    ln -s "/usr/lib/ncui/panels/plugin_ai.py" "$pkgdir/usr/share/ncui/plugins/plugin_ai.py"

    install -d "$pkgdir/usr/share/ncui/ai/skills"
    install -m644 "$_aisrc/share/ai/skills"/*.md "$pkgdir/usr/share/ncui/ai/skills/"

    install -d "$pkgdir/usr/share/ncui/ai_providers"
}

package_nc-ai-gemini() {
    arch=('any')
    groups=('ncui-extras')
    pkgdesc='Google Gemini provider plugin for NC-UI AI Assistant (auto-updating model catalog, Thinking, Vision, Voice & Deep Research)'
    depends=("${NC_DEPS_AI_GEMINI[@]}")

    local _gsrc="$startdir/packages/nc-ui-tools/nc-ai-gemini"
    install -Dm644 "$_gsrc/share/ai/providers/gemini.py" \
        "$pkgdir/usr/share/ncui/ai_providers/gemini.py"
}

_package_wm_compat() {
    local _wm="$1"
    local _src="$startdir/packages/nc-ui-compositors/nc-wm-$_wm/core/compositors/$_wm.py"
    install -Dm644 "$_src" "$pkgdir/usr/lib/ncui/core/compositors/$_wm.py"
    _compile_pkg_py
    install -d "$pkgdir/usr/share/ncui/compositors"
    ln -s "/usr/lib/ncui/core/compositors/$_wm.py" "$pkgdir/usr/share/ncui/compositors/$_wm.py"
}

package_nc-wm-niri() {
    arch=('any')
    groups=('ncui-compositors')
    pkgdesc='NC-UI compatibility pack for Niri Wayland compositor (IPC, KDL input/monitors/shortcuts/theme)'
    depends=("${NC_DEPS_WM_NIRI[@]}")
    _package_wm_compat "niri"
}

package_nc-wm-sway() {
    arch=('any')
    groups=('ncui-compositors')
    pkgdesc='NC-UI compatibility pack for Sway Wayland compositor (i3-ipc, outputs, input, shortcuts, theme)'
    depends=("${NC_DEPS_WM_SWAY[@]}")
    _package_wm_compat "sway"
}

package_nc-wm-hyprland() {
    arch=('any')
    groups=('ncui-compositors')
    pkgdesc='NC-UI compatibility pack for Hyprland Wayland compositor (socket IPC, monitors, input, theme)'
    depends=("${NC_DEPS_WM_HYPRLAND[@]}")
    _package_wm_compat "hyprland"
}

package_nc-wm-river() {
    arch=('any')
    groups=('ncui-compositors')
    pkgdesc='NC-UI compatibility pack for River Wayland compositor (riverctl tags, input, rules, theme)'
    depends=("${NC_DEPS_WM_RIVER[@]}")
    optdepends=("${NC_OPTDEPS_WM_RIVER[@]}")
    _package_wm_compat "river"
}

package_nc-wm-qtile() {
    arch=('any')
    groups=('ncui-compositors')
    pkgdesc='NC-UI compatibility pack for Qtile Wayland compositor (cmd-obj groups/windows & input config)'
    depends=("${NC_DEPS_WM_QTILE[@]}")
    optdepends=("${NC_OPTDEPS_WM_QTILE[@]}")
    _package_wm_compat "qtile"
}

package_nc-wm-wayfire() {
    arch=('any')
    groups=('ncui-compositors')
    pkgdesc='NC-UI compatibility pack for Wayfire Wayland compositor (live wayfire.ini input/outputs/autostart)'
    depends=("${NC_DEPS_WM_WAYFIRE[@]}")
    optdepends=("${NC_OPTDEPS_WM_WAYFIRE[@]}")
    _package_wm_compat "wayfire"
}

package_nc-wm-labwc() {
    arch=('any')
    groups=('ncui-compositors')
    pkgdesc='NC-UI compatibility pack for Labwc Wayland compositor (rc.xml/environment/autostart & reconfigure)'
    depends=("${NC_DEPS_WM_LABWC[@]}")
    optdepends=("${NC_OPTDEPS_WM_LABWC[@]}")
    _package_wm_compat "labwc"
}

_package_boot_compat() {
    local _bl="$1"
    local _src="$startdir/packages/nc-ui-bootloaders/nc-boot-$_bl/core/bootloaders/$_bl.py"
    install -Dm644 "$_src" "$pkgdir/usr/lib/ncui/core/bootloaders/$_bl.py"
    _compile_pkg_py
    install -d "$pkgdir/usr/share/ncui/bootloaders"
    ln -s "/usr/lib/ncui/core/bootloaders/$_bl.py" "$pkgdir/usr/share/ncui/bootloaders/$_bl.py"
}

package_nc-boot-limine() {
    arch=('any')
    groups=('ncui-bootloaders')
    pkgdesc='NC-UI bootloader studio compatibility pack for Limine'
    depends=("${NC_DEPS_BOOT_LIMINE[@]}")
    optdepends=("${NC_OPTDEPS_BOOT_LIMINE[@]}")
    _package_boot_compat "limine"
}

package_nc-boot-grub() {
    arch=('any')
    groups=('ncui-bootloaders')
    pkgdesc='NC-UI bootloader studio compatibility pack for GNU GRUB2 (grub.cfg, BLS, themes, 42_ncui_custom)'
    depends=("${NC_DEPS_BOOT_GRUB[@]}")
    optdepends=("${NC_OPTDEPS_BOOT_GRUB[@]}")
    _package_boot_compat "grub"
}

package_nc-boot-systemd() {
    arch=('any')
    groups=('ncui-bootloaders')
    pkgdesc='NC-UI bootloader studio compatibility pack for systemd-boot (loader.conf, bootctl, BLS entries, UKIs)'
    depends=("${NC_DEPS_BOOT_SYSTEMD[@]}")
    _package_boot_compat "systemd"
}

package_nc-boot-refind() {
    arch=('any')
    groups=('ncui-bootloaders')
    pkgdesc='NC-UI bootloader studio compatibility pack for rEFInd EFI Boot Manager (refind.conf, themes, stanzas)'
    depends=("${NC_DEPS_BOOT_REFIND[@]}")
    optdepends=("${NC_OPTDEPS_BOOT_REFIND[@]}")
    _package_boot_compat "refind"
}
