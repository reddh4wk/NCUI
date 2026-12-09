#!/usr/bin/env bash
# NC-UI cross-distro installer (Arch/pacman split packages, Fedora/dnf, Debian/Ubuntu/Mint/apt)
set -euo pipefail

REPO_DIR="$(dirname "$(realpath "$0")")"
cd "$REPO_DIR"

MANIFEST_PATH="/usr/share/ncui/.install-manifest"
OPT_NO_OPTDEPS=0
OPT_SKIP_DEPS=0
OPT_NO_BUILD=0
OPT_NO_SETUP=0
OPT_NO_RESTART=0
OPT_WITH_AI=0
OPT_WITH_W365=0
OPT_INTERACTIVE=0
OPT_UNINSTALL=0
OPT_YES=0
OPT_WM="auto"
OPT_BOOT="auto"
ARCH_PASSTHROUGH=()
KNOWN_WMS=(niri sway hyprland river qtile wayfire labwc)
KNOWN_BOOTS=(limine grub systemd refind)

usage() {
    cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Cross-distro NC-UI installer (Wayland):
  Arch / CachyOS / Manjaro : builds split packages via makepkg and installs pacman group 'ncui'
  Fedora / RHEL-family     : installs system deps via dnf + installs NC-UI into /usr
  Debian / Ubuntu / Mint   : installs system deps via apt-get + installs NC-UI into /usr

Options:
  -i, --interactive  Interactive wizard to select modules and post-install actions
  --no-optdeps       Skip optional system dependencies (Fedora/Debian/Ubuntu/Mint)
  --skip-deps        Skip OS package manager step; install NC-UI files only
  --no-build         Reuse already-built nc-*.pkg.tar.zst packages on Arch Linux
  --no-setup         Do not run 'nc-ctl setup' automatically after install
  --no-restart       Do not restart running nc-bar / nc-ai daemons after install
  --wm <spec>        Compositor compat pack(s): auto (default), all, or comma-list (e.g. sway,hyprland)
  --boot <spec>      Bootloader compat pack(s): auto (default), all, none, or comma-list (e.g. grub,systemd)
  --with-ai          Also install optional AI assistant modules (nc-ai + nc-ai-gemini)
  --with-w365        Also install optional Windows 365 & Teams VDI modules (Arch Linux)
  --uninstall        Remove NC-UI files installed by this script (non-Arch; on Arch use pacman -R)
  -y, --yes          Non-interactive confirmation (passes --noconfirm on Arch)
  -h, --help         Show this help
EOF
}

while (( $# > 0 )); do
    case "$1" in
        -i|--interactive) OPT_INTERACTIVE=1 ;;
        --no-optdeps) OPT_NO_OPTDEPS=1 ;;
        --skip-deps)  OPT_SKIP_DEPS=1 ;;
        --no-build)   OPT_NO_BUILD=1 ;;
        --no-setup)   OPT_NO_SETUP=1 ;;
        --no-restart) OPT_NO_RESTART=1 ;;
        --wm)         shift; OPT_WM="${1:-auto}" ;;
        --wm=*)       OPT_WM="${1#--wm=}" ;;
        --boot)       shift; OPT_BOOT="${1:-auto}" ;;
        --boot=*)     OPT_BOOT="${1#--boot=}" ;;
        --with-ai)    OPT_WITH_AI=1 ;;
        --with-w365)  OPT_WITH_W365=1 ;;
        --uninstall)  OPT_UNINSTALL=1 ;;
        -y|--yes)     OPT_YES=1; ARCH_PASSTHROUGH+=(--noconfirm) ;;
        -h|--help)    usage; exit 0 ;;
        *)            ARCH_PASSTHROUGH+=("$1") ;;
    esac
    shift
done

SUDO=""
(( EUID != 0 )) && SUDO="sudo"

_TMP_PATHS=()
_cleanup_tmp() {
    (( ${#_TMP_PATHS[@]} )) && rm -rf "${_TMP_PATHS[@]}" || true
}
trap _cleanup_tmp EXIT

log_info() { printf '\033[1;96m[NC-UI]\033[0m %s\n' "$*"; }
log_warn() { printf '\033[1;93m[NC-UI]\033[0m %s\n' "$*" >&2; }
log_err()  { printf '\033[1;91m[NC-UI]\033[0m %s\n' "$*" >&2; }

detect_pkg_mgr() {
    if command -v pacman >/dev/null 2>&1 && [[ -f /etc/arch-release ]]; then
        echo "pacman"
    elif command -v dnf >/dev/null 2>&1; then
        echo "dnf"
    elif command -v apt-get >/dev/null 2>&1; then
        echo "apt"
    elif command -v pacman >/dev/null 2>&1; then
        echo "pacman"
    else
        echo "unknown"
    fi
}

resolve_wm_packs() {
    local spec="${OPT_WM:-auto}"
    local out=() wm
    if [[ "$spec" == "all" ]]; then
        printf '%s\n' "${KNOWN_WMS[@]}"
        return
    fi
    if [[ "$spec" == "none" ]]; then
        return
    fi
    if [[ "$spec" != "auto" ]]; then
        IFS=',' read -ra _req <<< "$spec"
        for wm in "${_req[@]}"; do
            wm="${wm#nc-wm-}"
            [[ -d "$REPO_DIR/packages/nc-ui-compositors/nc-wm-$wm" ]] && out+=("$wm")
        done
        (( ${#out[@]} )) && printf '%s\n' "${out[@]}"
        return
    fi
    # Auto-detect installed Wayland compositors on this host
    command -v niri >/dev/null 2>&1 && out+=(niri)
    command -v sway >/dev/null 2>&1 && out+=(sway)
    command -v Hyprland >/dev/null 2>&1 && out+=(hyprland)
    command -v river >/dev/null 2>&1 && out+=(river)
    command -v qtile >/dev/null 2>&1 && out+=(qtile)
    command -v wayfire >/dev/null 2>&1 && out+=(wayfire)
    command -v labwc >/dev/null 2>&1 && out+=(labwc)
    (( ${#out[@]} )) && printf '%s\n' "${out[@]}"
}

resolve_boot_packs() {
    local spec="${OPT_BOOT:-auto}"
    local out=() bl
    if [[ "$spec" == "all" ]]; then
        printf '%s\n' "${KNOWN_BOOTS[@]}"
        return
    fi
    if [[ "$spec" == "none" ]]; then
        return
    fi
    if [[ "$spec" != "auto" ]]; then
        IFS=',' read -ra _req <<< "$spec"
        for bl in "${_req[@]}"; do
            bl="${bl#nc-boot-}"
            [[ -d "$REPO_DIR/packages/nc-ui-bootloaders/nc-boot-$bl" ]] && out+=("$bl")
        done
        (( ${#out[@]} )) && printf '%s\n' "${out[@]}"
        return
    fi
    # Auto-detect installed bootloaders on this host
    if [[ -f /boot/limine.conf || -f /boot/limine/limine.conf || -f /efi/limine.conf || -f /efi/limine/limine.conf || -f /var/lib/ncui/limine.conf.cache ]]; then
        out+=(limine)
    fi
    if [[ -f /etc/default/grub || -f /boot/grub/grub.cfg || -f /boot/grub2/grub.cfg ]] || command -v grub-install >/dev/null 2>&1 || command -v grub2-install >/dev/null 2>&1; then
        out+=(grub)
    fi
    if [[ -f /efi/loader/loader.conf || -f /boot/efi/loader/loader.conf || -f /boot/loader/loader.conf ]] || { command -v bootctl >/dev/null 2>&1 && [[ -d /efi/loader || -d /boot/efi/loader || -d /boot/loader ]]; }; then
        # Skip false-positive systemd-boot on Fedora GRUB+BLS systems unless loader.conf exists
        if [[ -f /efi/loader/loader.conf || -f /boot/efi/loader/loader.conf || -f /boot/loader/loader.conf ]] || [[ ! -d /boot/grub2 && ! -L /etc/grub2.cfg && ! -L /etc/grub2-efi.cfg && ! -f /boot/grub2/grub.cfg ]]; then
            out+=(systemd)
        fi
    fi
    if [[ -f /efi/EFI/refind/refind.conf || -f /boot/efi/EFI/refind/refind.conf || -f /boot/EFI/refind/refind.conf ]]; then
        out+=(refind)
    fi
    (( ${#out[@]} )) && printf '%s\n' "${out[@]}"
}

run_interactive_wizard() {
    local pm="$1" ans def_ai="n" def_w365="n" det_wms det_boots
    det_wms="$(resolve_wm_packs | paste -sd',' -)"
    [[ -z "$det_wms" ]] && det_wms="none"
    det_boots="$(resolve_boot_packs | paste -sd',' -)"
    [[ -z "$det_boots" ]] && det_boots="none"
    if [[ "$pm" == "pacman" ]]; then
        pacman -Qq nc-ai >/dev/null 2>&1 && def_ai="y"
        pacman -Qq nc-win-w365 >/dev/null 2>&1 && def_w365="y"
    fi
    log_info "Interactive NC-UI installer ($pm)"
    read -r -p "Wayland compositor pack(s) [auto=${det_wms} / all / comma-list] (Enter=${OPT_WM}): " ans || true
    [[ -n "${ans:-}" ]] && OPT_WM="$ans"

    read -r -p "Bootloader compat pack(s) [auto=${det_boots} / all / none / comma-list] (Enter=${OPT_BOOT}): " ans || true
    [[ -n "${ans:-}" ]] && OPT_BOOT="$ans"

    read -r -p "Install AI Assistant modules (nc-ai + nc-ai-gemini)? [${def_ai^^}/$( [[ $def_ai == y ]] && echo n || echo y )]: " ans || true
    ans="${ans:-$def_ai}"
    [[ "${ans,,}" == y* ]] && OPT_WITH_AI=1 || OPT_WITH_AI=0

    if [[ "$pm" == "pacman" ]]; then
        read -r -p "Install Windows 365 & Teams VDI modules (nc-win-w365 + teams-redir)? [${def_w365^^}/$( [[ $def_w365 == y ]] && echo n || echo y )]: " ans || true
        ans="${ans:-$def_w365}"
        [[ "${ans,,}" == y* ]] && OPT_WITH_W365=1 || OPT_WITH_W365=0
    fi

    read -r -p "Run non-destructive 'nc-ctl setup' after install? [y/N]: " ans || true
    [[ "${ans,,}" == y* ]] && OPT_NO_SETUP=0 || OPT_NO_SETUP=1

    read -r -p "Restart active nc-bar and nc-ai workers after install? [Y/n]: " ans || true
    [[ "${ans,,}" == n* ]] && OPT_NO_RESTART=1 || OPT_NO_RESTART=0
}

restart_live_daemons() {
    (( OPT_NO_RESTART )) && return 0
    if pgrep -u "$(id -u)" -x nc-bar >/dev/null 2>&1; then
        log_info "Restarting active nc-bar daemon..."
        (cd "$HOME" && /usr/bin/nc-ctl bar restart >/dev/null 2>&1 || true)
    fi
    if /usr/bin/nc-ctl daemon status >/dev/null 2>&1; then
        log_info "Restarting pre-warmed nc-ui-daemon..."
        (cd "$HOME" && /usr/bin/nc-ctl daemon restart >/dev/null 2>&1 || true)
    fi
    if pgrep -u "$(id -u)" -f '(^|/)nc-ai[[:space:]]+(toggle|open|worker)' >/dev/null 2>&1; then
        log_info "Restarting background nc-ai workers..."
        pkill -u "$(id -u)" -f '(^|/)nc-ai[[:space:]]+(toggle|open|worker)' >/dev/null 2>&1 || true
        for _ in 1 2 3 4 5; do
            sleep 0.2
            pgrep -u "$(id -u)" -f '(^|/)nc-ai[[:space:]]+(toggle|open|worker)' >/dev/null 2>&1 || break
        done
        if pgrep -u "$(id -u)" -f '(^|/)nc-ai[[:space:]]+(toggle|open|worker)' >/dev/null 2>&1; then
            pkill -9 -u "$(id -u)" -f '(^|/)nc-ai[[:space:]]+(toggle|open|worker)' >/dev/null 2>&1 || true
            rm -f "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/ncui-ai/ui.sock" \
                  "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/ncui-ai/ui.pid"
        fi
    fi
}

install_arch() {
    if (( OPT_UNINSTALL )); then
        log_info "On Arch Linux, uninstall NC-UI via pacman: sudo pacman -Rs ncui"
        exit 0
    fi
    if (( EUID == 0 )); then
        log_err "Do not run ./install.sh as root on Arch (makepkg requires a regular user)."
        exit 1
    fi
    local cache_base="${XDG_CACHE_HOME:-$HOME/.cache}"
    mkdir -p "$cache_base"
    local local_builddir tmp
    local_builddir="$(mktemp -d "${cache_base}/ncui-makepkg.XXXXXX")"
    [[ -e /var/lib/pacman/db.lck ]] && { log_err "pacman is running (db.lck present)"; exit 1; }
    tmp="$(mktemp -d /tmp/ncui-repo.XXXXXX)"
    _TMP_PATHS+=("$tmp" "$local_builddir")

    if (( ! OPT_NO_BUILD )); then
        rm -f "$REPO_DIR"/nc-*.pkg.tar.zst
        BUILDDIR="$local_builddir" PKGDEST="$REPO_DIR" makepkg -sf --noconfirm
    fi
    mkdir -p "$tmp/pkgs"
    chmod 0755 "$tmp" "$tmp/pkgs"
    cp -f nc-*.pkg.tar.zst "$tmp/pkgs/"
    chmod 0644 "$tmp"/pkgs/*.pkg.tar.zst

    local pkg_names=(
        nc-ui nc-ui-core nc-ui-control-center nc-ui-bar nc-ui-notification
        nc-ui-input-daemons nc-resilience nc-bootloader nc-calendar
        nc-nftables nc-nut nc-print nc-asciifier nc-video-wallpaper nc-matrix
    ) wm bl pkg match
    while IFS= read -r wm; do
        [[ -n "$wm" ]] && pkg_names+=("nc-wm-$wm")
    done < <(resolve_wm_packs)
    while IFS= read -r bl; do
        [[ -n "$bl" ]] && pkg_names+=("nc-boot-$bl")
    done < <(resolve_boot_packs)
    (( OPT_WITH_AI )) && pkg_names+=(nc-ai nc-ai-gemini)
    (( OPT_WITH_W365 )) && pkg_names+=(nc-win-w365 nc-win-freerdp-teams-redir)

    local pkg_files=()
    shopt -s nullglob
    for pkg in "${pkg_names[@]}"; do
        for match in "$tmp/pkgs/${pkg}"-[0-9]*.pkg.tar.zst; do
            if [[ "$(basename "$match")" =~ ^${pkg}-[0-9]+(\.[0-9]+)*-[0-9]+-(any|x86_64)\.pkg\.tar\.zst$ ]]; then
                pkg_files+=("$match")
            fi
        done
    done
    shopt -u nullglob

    log_info "Arch pacman targets (${#pkg_files[@]}): ${pkg_names[*]}"
    sudo pacman -U \
        --overwrite '/usr/lib/ncui/*' \
        --overwrite '/usr/share/ncui/*' \
        --overwrite '/usr/lib/freerdp3/libteams-redir-client.so' \
        --overwrite '/usr/lib/freerdp3/teams-redir-video' \
        "${ARCH_PASSTHROUGH[@]}" "${pkg_files[@]}"

    if (( ! OPT_NO_SETUP )); then
        log_info "Running 'nc-ctl setup' for user '$USER'..."
        /usr/bin/nc-ctl setup || true
    fi
    restart_live_daemons
    log_info "NC-UI installation complete! Run 'nc-ctl doctor' to verify runtime status."
}

install_deps_fedora() {
    # shellcheck source=dependencies.sh
    source "$REPO_DIR/dependencies.sh"
    log_info "Installing Fedora core & nc-matrix build dependencies via dnf..."
    $SUDO dnf install -y "${NC_FEDORA_CORE_PKGS[@]}" "${NC_FEDORA_MATRIX_BUILD_PKGS[@]}"
    if (( ! OPT_NO_OPTDEPS )); then
        log_info "Installing Fedora optional dependencies (best-effort)..."
        $SUDO dnf install -y --skip-unavailable "${NC_FEDORA_OPT_PKGS[@]}" || true
    fi
}

install_deps_apt() {
    if [[ -r /etc/os-release ]]; then
        local _os_id="" _os_ver=""
        _os_id="$(. /etc/os-release && echo "${ID:-}")"
        _os_ver="$(. /etc/os-release && echo "${VERSION_ID:-0}")"
        if [[ "$_os_id" == "debian" ]] && [[ "${_os_ver%%.*}" =~ ^[0-9]+$ ]] && (( ${_os_ver%%.*} < 13 )); then
            log_err "Debian ${_os_ver} is not supported (missing gtk4-layer-shell and modern rustc). Minimum required: Debian 13 (trixie) or Ubuntu 24.04+."
            exit 1
        fi
    fi
    # shellcheck source=dependencies.sh
    source "$REPO_DIR/dependencies.sh"
    log_info "Updating apt package index..."
    $SUDO apt-get update -qq
    log_info "Installing Debian/Ubuntu/Mint core & nc-matrix build dependencies via apt-get..."
    $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y "${NC_DEBIAN_CORE_PKGS[@]}" "${NC_DEBIAN_MATRIX_BUILD_PKGS[@]}"
    if (( ! OPT_NO_OPTDEPS )); then
        log_info "Resolving available optional dependencies..."
        local avail=()
        mapfile -t avail < <(
            (apt-cache policy "${NC_DEBIAN_OPT_PKGS[@]}" 2>/dev/null || true) | awk '
                /^[^[:space:]].*:$/ { pkg = substr($1, 1, length($1)-1) }
                /^[[:space:]]+Candidate:/ && $2 != "(none)" && pkg != "" { print pkg; pkg = "" }
            '
        )
        if (( ${#avail[@]} > 0 )); then
            log_info "Installing ${#avail[@]} optional packages via apt-get..."
            $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${avail[@]}" || true
        fi
    fi
}

_stage_py_dir() {
    local stage="$1" src_dir="$2" rel_dst="$3"
    install -d "$stage/usr/lib/ncui/$rel_dst"
    local f
    for f in "$src_dir"/*.py; do
        [[ -f "$f" ]] || continue
        install -m644 "$f" "$stage/usr/lib/ncui/$rel_dst/$(basename "$f")"
    done
}

stage_ncui_files() {
    local stage="$1"
    local src="$REPO_DIR/packages"
    local rust_target="${CARGO_TARGET_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/ncui-rust-target}"
    local rust_tmp="${TMPDIR:-${XDG_CACHE_HOME:-$HOME/.cache}/ncui-tmp}"
    local rbin="$rust_target/release"

    if command -v cargo >/dev/null 2>&1; then
        mkdir -p "$rust_target" "$rust_tmp"
        log_info "Building native Rust workspace (nc-bar, nc-ctl, nc-asciifier, nc-pad-mapper, nc-macro-play, nc-video-wallpaper)..."
        if ! CARGO_TARGET_DIR="$rust_target" TMPDIR="$rust_tmp" \
             cargo build --offline --release --locked --manifest-path "$REPO_DIR/rust/Cargo.toml" --workspace 2>/dev/null; then
            CARGO_TARGET_DIR="$rust_target" TMPDIR="$rust_tmp" \
                cargo build --release --locked --manifest-path "$REPO_DIR/rust/Cargo.toml" --workspace
        fi
    else
        log_err "cargo (Rust toolchain) is required to build NC-UI native binaries."
        exit 1
    fi

    # nc-ui-core
    install -Dm755 "$rbin/nc-ctl" "$stage/usr/bin/nc-ctl"
    install -Dm755 "$src/nc-ui-core/bin/nc-ctl" "$stage/usr/lib/ncui/bin/nc-ctl-py"
    install -Dm644 "$REPO_DIR/dependencies.sh" "$stage/usr/share/ncui/dependencies.sh"
    _stage_py_dir "$stage" "$src/nc-ui-core/core" "core"
    _stage_py_dir "$stage" "$src/nc-ui-core/core/compositors" "core/compositors"
    _stage_py_dir "$stage" "$src/nc-ui-core/ui" "ui"
    _stage_py_dir "$stage" "$src/nc-ui-core/panels" "panels"

    install -d "$stage/usr/share/ncui/locales/help/en" "$stage/usr/share/ncui/locales/help/it"
    install -m644 "$src/nc-ui-core/locales/en.toml" "$src/nc-ui-core/locales/it.toml" \
        "$stage/usr/share/ncui/locales/"
    install -m644 "$src/nc-ui-core/locales/help/en.toml" "$src/nc-ui-core/locales/help/it.toml" \
        "$stage/usr/share/ncui/locales/help/"
    install -m644 "$src/nc-ui-core/locales/help/en"/*.toml "$stage/usr/share/ncui/locales/help/en/"
    install -m644 "$src/nc-ui-core/locales/help/it"/*.toml "$stage/usr/share/ncui/locales/help/it/"

    install -d "$stage/usr/share/ncui/assets/cursors/ncui-cursor"
    install -m644 "$src/nc-ui-core/assets/cursors/ncui-cursor"/* \
        "$stage/usr/share/ncui/assets/cursors/ncui-cursor/"
    if [[ -d "$src/nc-ui-core/assets/fonts" ]]; then
        install -d "$stage/usr/share/ncui/assets/fonts"
        install -m644 "$src/nc-ui-core/assets/fonts"/* "$stage/usr/share/ncui/assets/fonts/"
    fi
    install -m644 "$src/nc-ui-core/assets/logo.svg" "$src/nc-ui-core/assets/ascii_logo.txt" \
        "$stage/usr/share/ncui/assets/"

    install -d "$stage/usr/share/ncui/plugins"
    install -d "$stage/usr/share/ncui/config/ncui"
    install -m644 \
        "$src/nc-ui-core/config/ncui/config.toml" \
        "$src/nc-ui-core/config/ncui/theme.toml" \
        "$src/nc-ui-core/config/ncui/firewall_rules.json" \
        "$src/nc-ui-core/config/ncui/notifications_rules.json" \
        "$src/nc-ui-core/config/ncui/resilience.example.toml" \
        "$src/nc-ui-core/config/ncui/shortcuts_store.json" \
        "$src/nc-ui-core/config/ncui/sudoers_state.json" \
        "$stage/usr/share/ncui/config/ncui/"
    install -Dm644 "$src/nc-wallpapers/nc-matrix/LICENSE" "$stage/usr/share/licenses/nc-ui-core/LICENSE"

    # nc-ui-control-center
    install -Dm755 "$src/nc-ui-control-center/bin/nc-nightlight" "$stage/usr/bin/nc-nightlight"
    install -d "$stage/usr/lib/ncui/sbin"
    install -m755 \
        "$src/nc-ui-control-center/libexec/ncui/nc-disks" \
        "$src/nc-ui-control-center/libexec/ncui/nc-fan-profile" \
        "$src/nc-ui-control-center/libexec/ncui/nc-posture" \
        "$src/nc-ui-control-center/libexec/ncui/nc-usbguard" \
        "$stage/usr/lib/ncui/sbin/"
    _stage_py_dir "$stage" "$src/nc-ui-control-center/panels" "panels"

    # nc-ui-bar
    install -m755 \
        "$rbin/nc-bar" \
        "$src/nc-ui-bar/bin/nc-bar-agent" \
        "$src/nc-ui-bar/bin/nc-telegram-status" \
        "$stage/usr/bin/"
    _stage_py_dir "$stage" "$src/nc-ui-bar/bar" "bar"
    _stage_py_dir "$stage" "$src/nc-ui-bar/panels" "panels"
    install -d "$stage/usr/share/ncui/config/bar"
    install -m644 \
        "$src/nc-ui-bar/config/bar/config.jsonc" \
        "$src/nc-ui-bar/config/bar/style.css" \
        "$stage/usr/share/ncui/config/bar/"

    # nc-ui-notification
    install -m755 \
        "$src/nc-ui-notification/bin/nc-notify" \
        "$src/nc-ui-notification/bin/nc-notify-popup" \
        "$src/nc-ui-notification/bin/nc-record-notification" \
        "$stage/usr/bin/"
    _stage_py_dir "$stage" "$src/nc-ui-notification/panels" "panels"
    ln -sf "/usr/lib/ncui/panels/plugin_notifications.py" "$stage/usr/share/ncui/plugins/plugin_notifications.py"

    # nc-ui-input-daemons
    install -m755 \
        "$rbin/nc-macro-play" \
        "$rbin/nc-pad-mapper" \
        "$stage/usr/bin/"
    _stage_py_dir "$stage" "$src/nc-ui-input-daemons/core" "core"
    _stage_py_dir "$stage" "$src/nc-ui-input-daemons/panels" "panels"
    install -Dm755 "$src/nc-ui-input-daemons/libexec/ncui/nc-keyd" "$stage/usr/lib/ncui/sbin/nc-keyd"

    # nc-resilience
    install -m755 \
        "$src/nc-resilience/libexec/ncui/nc-chroot" \
        "$src/nc-resilience/libexec/ncui/nc-golden" \
        "$src/nc-resilience/libexec/ncui/nc-hanoi" \
        "$src/nc-resilience/libexec/ncui/nc-rescue" \
        "$src/nc-resilience/libexec/ncui/nc-snap" \
        "$src/nc-resilience/libexec/ncui/nc-vault" \
        "$stage/usr/lib/ncui/sbin/"
    install -m644 "$src/nc-resilience/libexec/ncui/nc-cli-ui.sh" "$stage/usr/lib/ncui/sbin/"
    local cli
    for cli in nc-chroot nc-golden nc-hanoi nc-rescue nc-snap nc-vault; do
        ln -sf "/usr/lib/ncui/sbin/$cli" "$stage/usr/bin/$cli"
    done
    _stage_py_dir "$stage" "$src/nc-resilience/panels" "panels"

    # nc-bootloader, nc-calendar, nc-nftables, nc-nut, nc-print
    _stage_py_dir "$stage" "$src/nc-ui-tools/nc-bootloader/panels" "panels"
    _stage_py_dir "$stage" "$src/nc-ui-tools/nc-bootloader/core/bootloaders" "core/bootloaders"
    install -Dm755 "$src/nc-ui-tools/nc-bootloader/libexec/ncui/nc-boot-ctl" \
        "$stage/usr/lib/ncui/sbin/nc-boot-ctl"
    install -d "$stage/usr/share/ncui/bootloaders"
    local bl bl_file bl_list=()
    while IFS= read -r bl; do
        [[ -n "$bl" ]] || continue
        bl_file="$src/nc-ui-bootloaders/nc-boot-$bl/core/bootloaders/$bl.py"
        if [[ -f "$bl_file" ]]; then
            install -Dm644 "$bl_file" "$stage/usr/lib/ncui/core/bootloaders/$bl.py"
            ln -sf "/usr/lib/ncui/core/bootloaders/$bl.py" "$stage/usr/share/ncui/bootloaders/$bl.py"
            bl_list+=("nc-boot-$bl")
        fi
    done < <(resolve_boot_packs)
    if (( ${#bl_list[@]} > 0 )); then
        log_info "Staged bootloader compatibility pack(s): ${bl_list[*]}"
    fi
    _stage_py_dir "$stage" "$src/nc-ui-tools/nc-calendar/panels" "panels"
    ln -sf "/usr/lib/ncui/panels/plugin_calendar.py" "$stage/usr/share/ncui/plugins/plugin_calendar.py"
    _stage_py_dir "$stage" "$src/nc-ui-tools/nc-nftables/panels" "panels"
    _stage_py_dir "$stage" "$src/nc-ui-tools/nc-nut/panels" "panels"
    ln -sf "/usr/lib/ncui/panels/plugin_ups.py" "$stage/usr/share/ncui/plugins/plugin_ups.py"
    _stage_py_dir "$stage" "$src/nc-ui-tools/nc-print/panels" "panels"
    ln -sf "/usr/lib/ncui/panels/plugin_printers.py" "$stage/usr/share/ncui/plugins/plugin_printers.py"

    # nc-asciifier & nc-video-wallpaper
    install -Dm755 "$rbin/nc-asciifier" "$stage/usr/lib/ncui/bin/nc-asciifier"
    _stage_py_dir "$stage" "$src/nc-wallpapers/nc-asciifier/core" "core"
    install -Dm755 "$rbin/nc-video-wallpaper" \
        "$stage/usr/bin/nc-video-wallpaper"

    # Selected Wayland compositor compatibility packs (nc-wm-*)
    install -d "$stage/usr/share/ncui/compositors"
    local wm wm_file wm_list=()
    while IFS= read -r wm; do
        [[ -n "$wm" ]] || continue
        wm_file="$src/nc-ui-compositors/nc-wm-$wm/core/compositors/$wm.py"
        if [[ -f "$wm_file" ]]; then
            install -Dm644 "$wm_file" "$stage/usr/lib/ncui/core/compositors/$wm.py"
            ln -sf "/usr/lib/ncui/core/compositors/$wm.py" "$stage/usr/share/ncui/compositors/$wm.py"
            wm_list+=("nc-wm-$wm")
        fi
    done < <(resolve_wm_packs)
    if (( ${#wm_list[@]} > 0 )); then
        log_info "Staged compositor compatibility pack(s): ${wm_list[*]}"
    else
        log_warn "No known Wayland compositor detected; using generic fallback (pass --wm <name> to install one)."
    fi

    # Build default animated wallpaper binary `nc-matrix`
    local mdeps=(gtk4 gtk4-layer-shell-0 pangocairo epoxy ncursesw gio-unix-2.0 wayland-client wayland-egl egl)
    if command -v gcc >/dev/null 2>&1 && command -v make >/dev/null 2>&1 && \
       command -v pkg-config >/dev/null 2>&1 && pkg-config --exists "${mdeps[@]}" 2>/dev/null; then
        local mbuild="$stage/.build-nc-matrix"
        cp -r "$src/nc-wallpapers/nc-matrix" "$mbuild"
        if make -C "$mbuild" OPT_FLAGS="-O2" TARGET=nc-matrix >/dev/null; then
            make -C "$mbuild" DESTDIR="$stage" PREFIX=/usr TARGET=nc-matrix install >/dev/null
            log_info "Built and staged default wallpaper engine: nc-matrix"
        else
            log_warn "Failed to build nc-matrix (check compiler/headers)."
        fi
        rm -rf "$mbuild"
    else
        log_warn "Skipping nc-matrix build (missing gcc/make or Wayland/GTK/EGL dev headers)."
    fi

    # Optional AI modules (--with-ai)
    if (( OPT_WITH_AI )); then
        local aisrc="$src/nc-ui-tools/nc-ai"
        install -Dm755 "$aisrc/bin/nc-ai" "$stage/usr/bin/nc-ai"
        _stage_py_dir "$stage" "$aisrc/core" "core"
        _stage_py_dir "$stage" "$aisrc/panels" "panels"
        ln -sf "/usr/lib/ncui/panels/plugin_ai.py" "$stage/usr/share/ncui/plugins/plugin_ai.py"
        install -d "$stage/usr/share/ncui/ai/skills" "$stage/usr/share/ncui/ai_providers"
        install -m644 "$aisrc/share/ai/skills"/*.md "$stage/usr/share/ncui/ai/skills/"
        install -Dm644 "$src/nc-ui-tools/nc-ai-gemini/share/ai/providers/gemini.py" \
            "$stage/usr/share/ncui/ai_providers/gemini.py"
    fi
}

uninstall_non_arch() {
    if [[ ! -f "$MANIFEST_PATH" ]]; then
        log_err "No install manifest found at $MANIFEST_PATH; nothing to uninstall."
        exit 1
    fi
    log_info "Removing NC-UI files listed in $MANIFEST_PATH..."
    $SUDO bash -s "$MANIFEST_PATH" <<'UNINSTALL_EOF'
set -euo pipefail
manifest="$1"
while IFS= read -r path; do
    [[ -n "$path" ]] || continue
    rm -f "$path"
done < "$manifest"
find /usr/lib/ncui -name '__pycache__' -type d -exec rm -rf {} + 2>/dev/null || true
rm -f "$manifest"
find /usr/lib/ncui /usr/share/ncui /usr/share/licenses/nc-ui-core -depth -type d -empty -delete 2>/dev/null || true
UNINSTALL_EOF
    log_info "NC-UI uninstalled cleanly. User configs in ~/.config/ncui and ~/.config/bar were preserved."
}

install_non_arch() {
    local pm="$1"
    if (( OPT_UNINSTALL )); then
        uninstall_non_arch
        exit 0
    fi

    if (( ! OPT_SKIP_DEPS )); then
        case "$pm" in
            dnf) install_deps_fedora ;;
            apt) install_deps_apt ;;
            *)
                log_err "Unsupported package manager. Install core deps manually (see dependencies.sh) and re-run with --skip-deps."
                exit 1
                ;;
        esac
    fi

    local stage
    stage="$(mktemp -d /tmp/ncui-stage.XXXXXX)"
    _TMP_PATHS+=("$stage")

    log_info "Staging NC-UI modules..."
    stage_ncui_files "$stage"

    # Build file manifest before copying to /usr
    (cd "$stage" && find usr \( -type f -o -type l \) -printf '/%p\n' | LC_ALL=C sort) \
        > "$stage/usr/share/ncui/.install-manifest"

    log_info "Installing NC-UI into /usr..."
    # Remove stale files from a previous non-Arch install if any disappeared
    if [[ -f "$MANIFEST_PATH" ]]; then
        local old_f
        while IFS= read -r old_f; do
            [[ -n "$old_f" ]] || continue
            if ! grep -Fxq "$old_f" "$stage/usr/share/ncui/.install-manifest"; then
                $SUDO rm -f "$old_f"
            fi
        done < "$MANIFEST_PATH"
    fi

    $SUDO bash -s "$stage" "$MANIFEST_PATH" <<'DEPLOY_EOF'
set -euo pipefail
stage="$1"
manifest="$2"
install -d -o root -g root -m 0755 /usr/share/ncui
while IFS= read -r rel; do
    [[ -n "$rel" ]] || continue
    src="${stage}${rel}"
    dst="${rel}"
    parent="$(dirname "$dst")"
    [[ -d "$parent" ]] || install -d -o root -g root -m 0755 "$parent"
    if [[ -L "$src" ]]; then
        ln -sfn "$(readlink "$src")" "$dst"
    else
        mode="0644"
        [[ -x "$src" ]] && mode="0755"
        install -o root -g root -m "$mode" "$src" "$dst"
    fi
done < "$stage/usr/share/ncui/.install-manifest"
install -o root -g root -m 0644 "$stage/usr/share/ncui/.install-manifest" "$manifest"
python3 -m compileall -q -f -d /usr/lib/ncui /usr/lib/ncui
PATH="$PATH:/usr/sbin:/sbin"
if command -v restorecon >/dev/null 2>&1; then
    restorecon -RF /usr/lib/ncui /usr/share/ncui /usr/share/licenses/nc-ui-core /usr/bin/nc-* 2>/dev/null || true
fi
DEPLOY_EOF

    if (( ! OPT_NO_SETUP )); then
        local target_user=""
        if (( EUID != 0 )); then
            target_user="$USER"
        elif [[ -n "${SUDO_USER:-}" && "$SUDO_USER" != "root" ]]; then
            target_user="$SUDO_USER"
        fi
        if [[ -n "$target_user" ]]; then
            log_info "Running 'nc-ctl setup' for user '$target_user'..."
            if (( EUID == 0 )); then
                sudo -u "$target_user" /usr/bin/nc-ctl setup || true
            else
                /usr/bin/nc-ctl setup || true
            fi
        else
            log_info "Installed as root; run 'nc-ctl setup' as your desktop user."
        fi
    fi

    restart_live_daemons
    log_info "NC-UI installation complete! Run 'nc-ctl doctor' to verify runtime status."
}

PM="$(detect_pkg_mgr)"
log_info "Detected package manager: $PM"
(( OPT_INTERACTIVE )) && run_interactive_wizard "$PM"
case "$PM" in
    pacman) install_arch ;;
    *)      install_non_arch "$PM" ;;
esac
