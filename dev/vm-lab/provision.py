#!/usr/bin/env python3
"""Automated KVM/libvirt VM provisioner for the 12-VM NC-UI multi-agent test farm."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
MANIFEST_PATH = REPO_ROOT / "dev" / "vm-lab" / "manifest.json"
LIBVIRT_URI = "qemu:///system"
OVMF_CODE = "/usr/share/edk2/x64/OVMF_CODE.4m.fd"
OVMF_VARS_TEMPLATE = "/usr/share/edk2/x64/OVMF_VARS.4m.fd"


def load_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def run_cmd(cmd: list[str], *, check: bool = True, capture: bool = False, timeout: float | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=check, capture_output=capture, text=True, timeout=timeout)


def virsh(*args: str, check: bool = False, timeout: float = 60.0) -> subprocess.CompletedProcess:
    return run_cmd(["sudo", "-n", "virsh", "-c", LIBVIRT_URI, *args], check=check, capture=True, timeout=timeout)


def sync_local_src(manifest: dict) -> Path:
    src_mirror = Path(manifest["storage_root"]) / "src"
    src_mirror.mkdir(parents=True, exist_ok=True)
    run_cmd([
        "rsync", "-a", "--delete",
        "--exclude", ".git",
        "--exclude", ".gnome-panels",
        "--exclude", "__pycache__",
        f"{REPO_ROOT}/",
        f"{src_mirror}/",
    ])
    return src_mirror


def make_seed_iso(manifest: dict, vm_name: str, hostname: str, seed_path: Path, extra_runcmd: list[str] | None = None) -> None:
    pub_key = Path(os.path.expanduser(manifest["ssh"]["key_path"] + ".pub")).read_text(encoding="utf-8").strip()
    user = manifest["ssh"]["user"]
    runcmds = [
        "mkdir -p /opt/ncui-src /opt/ncui-pkgs",
        "grep -q 'ncui-src' /etc/fstab || echo 'ncui-src /opt/ncui-src virtiofs ro,nofail,_netdev 0 0' >> /etc/fstab",
        "grep -q 'ncui-pkgs' /etc/fstab || echo 'ncui-pkgs /opt/ncui-pkgs virtiofs ro,nofail,_netdev 0 0' >> /etc/fstab",
        "mount /opt/ncui-src || true",
        "mount /opt/ncui-pkgs || true",
        "systemctl enable --now sshd || systemctl enable --now ssh || true",
        "systemctl enable --now qemu-guest-agent || true",
    ]
    if extra_runcmd:
        runcmds.extend(extra_runcmd)

    runcmd_yaml = "\n".join(f"  - {json.dumps(c)}" for c in runcmds)
    user_data = f"""#cloud-config
hostname: {hostname}
manage_etc_hosts: true
preserve_hostname: false
ssh_pwauth: true
users:
  - default
  - name: {user}
    gecos: NC-UI Test Agent
    shell: /bin/bash
    lock_passwd: false
    plain_text_passwd: tester
    sudo: ALL=(ALL) NOPASSWD:ALL
    ssh_authorized_keys:
      - {pub_key}
runcmd:
{runcmd_yaml}
"""
    meta_data = f"instance-id: {vm_name}-{int(time.time())}\nlocal-hostname: {hostname}\n"
    seed_path.parent.mkdir(parents=True, exist_ok=True)
    seed_path.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as td:
        (Path(td) / "user-data").write_text(user_data, encoding="utf-8")
        (Path(td) / "meta-data").write_text(meta_data, encoding="utf-8")
        if shutil.which("mkfs.vfat"):
            # Build a 2 MiB VFAT 'cidata' image (works on all cloud kernels including Debian genericcloud)
            seed_path.write_bytes(b"\x00" * (2 * 1024 * 1024))
            run_cmd(["mkfs.vfat", "-n", "cidata", str(seed_path)], capture=True)
            mnt = Path(td) / "mnt"
            mnt.mkdir()
            run_cmd(["sudo", "mount", "-o", "loop", str(seed_path), str(mnt)], capture=True)
            try:
                run_cmd(["sudo", "cp", str(Path(td) / "user-data"), str(Path(td) / "meta-data"), str(mnt)], capture=True)
            finally:
                run_cmd(["sudo", "umount", str(mnt)], check=False, capture=True)
        else:
            run_cmd([
                "xorriso", "-as", "mkisofs",
                "-output", str(seed_path),
                "-volid", "cidata",
                "-joliet", "-rock",
                td,
            ], capture=True)
        os.chmod(seed_path, 0o644)


def render_domain_xml(
    manifest: dict,
    *,
    name: str,
    description: str,
    disk_path: Path,
    seed_iso: Path | None,
    mac: str,
    ram_mb: int,
    vcpus: int,
    tpm: bool = False,
    dummy_disks: list[Path] | None = None,
    uefi: bool = True,
) -> str:
    root = Path(manifest["storage_root"])
    src_dir = root / "src"
    pkgs_dir = root / "pkgs"
    nvram_path = root / "disks" / f"{name}_VARS.qcow2"
    if uefi and not nvram_path.exists():
        run_cmd(["qemu-img", "convert", "-f", "raw", "-O", "qcow2", OVMF_VARS_TEMPLATE, str(nvram_path)], capture=True)
        os.chmod(nvram_path, 0o664)

    os_block = (
        f"""  <os>
    <type arch='x86_64' machine='q35'>hvm</type>
    <loader readonly='yes' type='pflash' format='raw'>{OVMF_CODE}</loader>
    <nvram format='qcow2'>{nvram_path}</nvram>
    <boot dev='hd'/>
  </os>"""
        if uefi
        else """  <os>
    <type arch='x86_64' machine='q35'>hvm</type>
    <boot dev='hd'/>
  </os>"""
    )

    extra_disks_xml = ""
    dev_letters = ["vdb", "vdc", "vdd", "vde"]
    for idx, dp in enumerate(dummy_disks or []):
        extra_disks_xml += f"""
    <disk type='file' device='disk'>
      <driver name='qemu' type='qcow2' discard='unmap'/>
      <source file='{dp}'/>
      <target dev='{dev_letters[idx]}' bus='virtio'/>
    </disk>"""

    cdrom_xml = ""
    if seed_iso is not None:
        cdrom_xml = f"""
    <disk type='file' device='disk'>
      <driver name='qemu' type='raw'/>
      <source file='{seed_iso}'/>
      <target dev='vdz' bus='virtio'/>
      <readonly/>
    </disk>"""

    tpm_xml = ""
    if tpm:
        tpm_xml = """
    <tpm model='tpm-crb'>
      <backend type='emulator' version='2.0'/>
    </tpm>"""

    return f"""<domain type='kvm'>
  <name>{name}</name>
  <description>{description}</description>
  <memory unit='MiB'>{ram_mb}</memory>
  <currentMemory unit='MiB'>{ram_mb}</currentMemory>
  <memoryBacking>
    <source type='memfd'/>
    <access mode='shared'/>
  </memoryBacking>
  <vcpu placement='static'>{vcpus}</vcpu>
{os_block}
  <features>
    <acpi/>
    <apic/>
  </features>
  <cpu mode='host-passthrough' check='none' migratable='on'/>
  <clock offset='utc'>
    <timer name='rtc' tickpolicy='catchup'/>
    <timer name='pit' tickpolicy='delay'/>
    <timer name='hpet' present='no'/>
  </clock>
  <on_poweroff>destroy</on_poweroff>
  <on_reboot>restart</on_reboot>
  <on_crash>destroy</on_crash>
  <devices>
    <emulator>/usr/bin/qemu-system-x86_64</emulator>
    <disk type='file' device='disk'>
      <driver name='qemu' type='qcow2' discard='unmap'/>
      <source file='{disk_path}'/>
      <target dev='vda' bus='virtio'/>
    </disk>{extra_disks_xml}{cdrom_xml}
    <filesystem type='mount' accessmode='passthrough'>
      <driver type='virtiofs'/>
      <source dir='{src_dir}'/>
      <target dir='ncui-src'/>
      <readonly/>
    </filesystem>
    <filesystem type='mount' accessmode='passthrough'>
      <driver type='virtiofs'/>
      <source dir='{pkgs_dir}'/>
      <target dir='ncui-pkgs'/>
      <readonly/>
    </filesystem>
    <interface type='network'>
      <mac address='{mac}'/>
      <source network='{manifest["network"]["name"]}'/>
      <model type='virtio'/>
    </interface>
    <serial type='pty'>
      <target type='isa-serial' port='0'/>
    </serial>
    <console type='pty'>
      <target type='serial' port='0'/>
    </console>
    <channel type='unix'>
      <target type='virtio' name='org.qemu.guest_agent.0'/>
    </channel>
    <channel type='spicevmc'>
      <target type='virtio' name='com.redhat.spice.0'/>
    </channel>
    <input type='tablet' bus='usb'/>
    <input type='keyboard' bus='virtio'/>
    <graphics type='spice' autoport='yes' listen='127.0.0.1'>
      <listen type='address' address='127.0.0.1'/>
      <image compression='off'/>
    </graphics>
    <graphics type='egl-headless'>
      <gl rendernode='/dev/dri/renderD128'/>
    </graphics>
    <sound model='ich9'/>
    <audio id='1' type='spice'/>
    <video>
      <model type='virtio' heads='1' primary='yes' vram='65536'>
        <acceleration accel3d='yes'/>
      </model>
    </video>{tpm_xml}
    <memballoon model='virtio'>
      <autodeflate>on</autodeflate>
    </memballoon>
    <rng model='virtio'>
      <backend model='random'>/dev/urandom</backend>
    </rng>
  </devices>
</domain>
"""


def define_and_start(xml_str: str, name: str) -> None:
    virsh("destroy", name)
    virsh("undefine", name, "--nvram", "--snapshots-metadata")
    with tempfile.NamedTemporaryFile("w", suffix=".xml", delete=False) as tf:
        tf.write(xml_str)
        xml_p = tf.name
    try:
        virsh("define", xml_p, check=True)
    finally:
        os.unlink(xml_p)
    virsh("start", name, check=True)


def ssh_cmd(manifest: dict, ip: str, remote_script: str, *, timeout: float = 900.0) -> subprocess.CompletedProcess:
    key = os.path.expanduser(manifest["ssh"]["key_path"])
    cmd = [
        "ssh", "-i", key,
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "LogLevel=ERROR",
        "-o", "ConnectTimeout=10",
        f"{manifest['ssh']['user']}@{ip}",
        "bash", "-s",
    ]
    return subprocess.run(cmd, input=remote_script, text=True, capture_output=True, timeout=timeout)


def wait_ssh(manifest: dict, ip: str, timeout_s: float = 180.0) -> None:
    deadline = time.monotonic() + timeout_s
    key = os.path.expanduser(manifest["ssh"]["key_path"])
    while time.monotonic() < deadline:
        r = subprocess.run([
            "ssh", "-i", key,
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null",
            "-o", "LogLevel=ERROR",
            "-o", "ConnectTimeout=4",
            f"{manifest['ssh']['user']}@{ip}",
            "true",
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            return
        time.sleep(2.5)
    raise RuntimeError(f"Timeout waiting for SSH on {ip}")


def wait_shutoff(name: str, timeout_s: float = 90.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        st = (virsh("domstate", name).stdout or "").strip()
        if st == "shut off":
            return
        time.sleep(2.0)
    virsh("destroy", name)


def wait_dhcp_ip(mac: str, net_name: str, timeout_s: float = 150.0) -> str:
    deadline = time.monotonic() + timeout_s
    mac_l = mac.lower()
    while time.monotonic() < deadline:
        r = virsh("net-dhcp-leases", net_name)
        for ln in (r.stdout or "").splitlines():
            if mac_l in ln.lower():
                parts = ln.split()
                for tok in parts:
                    if "/" in tok and tok.count(".") == 3:
                        return tok.split("/")[0]
        time.sleep(2.5)
    raise RuntimeError(f"No DHCP lease found for {mac} on {net_name}")


def _autologin_snippet(wm_exec: str, session: str) -> str:
    if session == "wayland":
        profile_block = f"""cat > /home/tester/.bash_profile <<'EOF'
[[ -f ~/.bashrc ]] && . ~/.bashrc
if [[ -z "$WAYLAND_DISPLAY" && "$(tty)" == "/dev/tty1" ]]; then
  export XDG_SESSION_TYPE=wayland
  export WLR_NO_HARDWARE_CURSORS=1
  export WLR_RENDERER_ALLOW_SOFTWARE=1
  exec {wm_exec} >> /tmp/ncui-wm.log 2>&1
fi
EOF"""
    else:
        profile_block = f"""cat > /home/tester/.xinitrc <<'EOF'
#!/bin/sh
export XDG_SESSION_TYPE=x11
exec {wm_exec}
EOF
chmod +x /home/tester/.xinitrc
cat > /home/tester/.bash_profile <<'EOF'
[[ -f ~/.bashrc ]] && . ~/.bashrc
if [[ -z "$DISPLAY" && "$(tty)" == "/dev/tty1" ]]; then
  exec startx -- -nolisten tcp >> /tmp/ncui-wm.log 2>&1
fi
EOF"""
    return f"""
sudo mkdir -p /etc/systemd/system/getty@tty1.service.d
sudo tee /etc/systemd/system/getty@tty1.service.d/autologin.conf >/dev/null <<'EOF'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin tester --noclear %I $TERM
EOF
{profile_block}
chown -R tester:tester /home/tester/.bash_profile /home/tester/.xinitrc 2>/dev/null || true
"""


def build_arch_niri_base(manifest: dict, force: bool = False) -> None:
    root = Path(manifest["storage_root"])
    base_out = root / "base" / "arch-niri-base.qcow2"
    if base_out.exists() and not force:
        print(f"[SKIP] {base_out} already exists.")
        return

    sync_local_src(manifest)
    bname = "ncui-arch-niri-builder"
    bmac = "52:54:00:4e:43:91"
    bdisk = root / "disks" / f"{bname}.qcow2"
    bseed = root / "seeds" / f"{bname}.iso"
    bdisk.unlink(missing_ok=True)
    run_cmd(["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", str(root / "base" / "arch-cloud.qcow2"), str(bdisk)])
    run_cmd(["qemu-img", "resize", str(bdisk), "32G"])
    make_seed_iso(manifest, bname, bname, bseed)

    xml = render_domain_xml(
        manifest, name=bname, description="Temporary Arch+Niri full base image builder",
        disk_path=bdisk, seed_iso=bseed, mac=bmac, ram_mb=4096, vcpus=4, tpm=True, uefi=True,
    )
    print("[STAGE 4] Booting Arch+Niri full builder...")
    define_and_start(xml, bname)
    ip = wait_dhcp_ip(bmac, manifest["network"]["name"])
    print(f"  Builder IP: {ip}, waiting for SSH...")
    wait_ssh(manifest, ip)

    # Full provisioning script inside Arch+Niri builder
    script = r"""set -euxo pipefail
sudo pacman-key --init
sudo pacman-key --populate archlinux
# Allow x86_64_v3 cached packages (awww) on Ryzen host-passthrough CPU
if ! grep -q 'x86_64_v3' /etc/pacman.conf; then
  sudo sed -i 's/^Architecture = auto/Architecture = x86_64 x86_64_v3/' /etc/pacman.conf
fi
sudo pacman -Syu --noconfirm

# Ensure virtiofs mounts are active
sudo mkdir -p /opt/ncui-src /opt/ncui-pkgs
mountpoint -q /opt/ncui-src || sudo mount -t virtiofs -o ro ncui-src /opt/ncui-src
mountpoint -q /opt/ncui-pkgs || sudo mount -t virtiofs -o ro ncui-pkgs /opt/ncui-pkgs

# Install base desktop, virtio-gpu software GL, test tools, and all repo-available NC-UI deps/optdepends
CORE_EXTRA=(
  niri mesa vulkan-swrast xdg-desktop-portal xdg-desktop-portal-gtk seatd
  qemu-guest-agent spice-vdagent ydotool grim slurp wl-clipboard cliphist
  networkmanager pipewire wireplumber pipewire-pulse pipewire-audio libpulse alsa-utils
  pacman-contrib shared-mime-info libvterm tmux sudo polkit xdg-utils iproute2 curl pciutils
  gsfonts ttf-nerd-fonts-symbols otf-font-awesome ttf-dejavu ttf-liberation noto-fonts
  testdisk ddrescue foremost btrfs-progs dosfstools e2fsprogs gptfdisk parted efibootmgr
  lvm2 cryptsetup rsync squashfs-tools arch-install-scripts pv zstd mkinitcpio
  python python-gobject python-cairo python-pillow gtk4 gtk4-layer-shell cairo pango
  swaync libnotify jq playerctl nftables nut freerdp sdl3 webkitgtk-6.0 bubblewrap openssh
  ffmpeg libpng gdk-pixbuf2 protobuf abseil-cpp
)
sudo pacman -S --needed --noconfirm "${CORE_EXTRA[@]}"

# Dynamically collect ALL optional dependencies from /opt/ncui-src/dependencies.sh
mapfile -t ALL_OPTS < <(python3 - <<'PY'
import re
txt = open("/opt/ncui-src/dependencies.sh", encoding="utf-8").read()
pkgs = set()
for m in re.finditer(r"NC_OPTDEPS_[A-Z0-9_]+=\((.*?)\n\)", txt, re.S):
    for item in re.findall(r"['\"]([a-zA-Z0-9@._+-]+):", m.group(1)):
        pkgs.add(item)
# Exclude conflicting / GPU-specific / meta-nc packages handled separately
skip = {"tlp", "nvidia-utils", "onnxruntime-opt-cuda", "brave-bin", "nc-win-w365", "nc-win-freerdp-teams-redir", "nc-ai", "nc-ai-gemini", "paru", "yay", "awww"}
print("\n".join(sorted(pkgs - skip)))
PY
)
AVAIL_OPTS=()
for pkg in "${ALL_OPTS[@]}"; do
  if pacman -Si "$pkg" >/dev/null 2>&1; then
    AVAIL_OPTS+=("$pkg")
  fi
done
echo "Installing ${#AVAIL_OPTS[@]} official optional dependencies..."
if [ "${#AVAIL_OPTS[@]}" -gt 0 ]; then
  sudo pacman -S --needed --noconfirm "${AVAIL_OPTS[@]}"
fi

# Install staged AUR packages (awww, paru) + all 19 NC-UI split packages
if ls /opt/ncui-pkgs/awww-*.pkg.tar.zst >/dev/null 2>&1; then
  sudo pacman -U --noconfirm --needed /opt/ncui-pkgs/awww-*.pkg.tar.zst
fi
if ls /opt/ncui-pkgs/paru-*.pkg.tar.zst >/dev/null 2>&1; then
  sudo pacman -U --noconfirm --needed /opt/ncui-pkgs/paru-*.pkg.tar.zst || true
fi
sudo pacman -U --noconfirm --needed /opt/ncui-pkgs/nc-*.pkg.tar.zst

# Enable system services so Control Center panels see live daemons
sudo systemctl enable NetworkManager cups avahi-daemon power-profiles-daemon qemu-guest-agent systemd-timesyncd seatd || true
sudo usermod -aG wheel,video,render,input,audio,seat,lp,sys tester || true

# Configure Niri + NC-UI user session
mkdir -p /home/tester/.config/niri /home/tester/.config/ncui
cat > /home/tester/.config/niri/config.kdl <<'EOF'
input {
    keyboard {
        xkb {
            layout "us"
        }
    }
}
output "Virtual-1" {
    mode "1920x1080@60.000"
    scale 1.0
}
spawn-at-startup "nc-bar"
include "ncui.kdl"
EOF
chown -R tester:tester /home/tester/.config
su - tester -c 'nc-ctl setup --force && sed -i "/^\/\/ ncui-workspaces:begin/,/^\/\/ ncui-workspaces:end/d" ~/.config/niri/ncui.kdl' || true
sudo systemctl mask systemd-networkd-wait-online.service systemd-time-wait-sync.service || true
""" + _autologin_snippet("niri --session", "wayland") + r"""

# Verify nc-ctl imports cleanly before sealing base image
python3 -c 'import sys; sys.path.insert(0, "/usr/lib/ncui"); import core.config, ui.kit; print("NCUI_BASE_OK")'

# Clean caches & instance-specific state so clones get fresh machine-id & SSH host keys
sudo pacman -Scc --noconfirm
sudo rm -f /etc/ssh/ssh_host_*
sudo truncate -s 0 /etc/machine-id
sudo cloud-init clean --logs || true
sync
sudo poweroff || true
"""
    r = ssh_cmd(manifest, ip, script, timeout=1200.0)
    print(r.stdout[-2500:] if r.stdout else "")
    if r.returncode not in (0, 255):
        print(r.stderr[-2500:], file=sys.stderr)
        raise RuntimeError(f"Builder provisioning failed (rc={r.returncode})")
    wait_shutoff(bname, timeout_s=90.0)
    virsh("undefine", bname, "--nvram")

    # Flatten builder disk into standalone immutable base image
    print("  Flattening arch-niri-base.qcow2...")
    tmp_base = base_out.with_suffix(".tmp.qcow2")
    run_cmd(["qemu-img", "convert", "-O", "qcow2", "-c", str(bdisk), str(tmp_base)])
    tmp_base.replace(base_out)
    os.chmod(base_out, 0o444)
    bdisk.unlink(missing_ok=True)
    bseed.unlink(missing_ok=True)
    print(f"[OK] Built immutable base: {base_out} ({base_out.stat().st_size // (1024*1024)} MiB)")


def build_arch_wm_base(manifest: dict, force: bool = False) -> None:
    root = Path(manifest["storage_root"])
    base_out = root / "base" / "arch-wm-base.qcow2"
    if base_out.exists() and not force:
        print(f"[SKIP] {base_out} already exists.")
        return

    sync_local_src(manifest)
    bname = "ncui-arch-wm-builder"
    bmac = "52:54:00:4e:43:92"
    bdisk = root / "disks" / f"{bname}.qcow2"
    bseed = root / "seeds" / f"{bname}.iso"
    bdisk.unlink(missing_ok=True)
    run_cmd(["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", str(root / "base" / "arch-cloud.qcow2"), str(bdisk)])
    run_cmd(["qemu-img", "resize", str(bdisk), "24G"])
    make_seed_iso(manifest, bname, bname, bseed)

    xml = render_domain_xml(
        manifest, name=bname, description="Temporary Arch WM shared base builder",
        disk_path=bdisk, seed_iso=bseed, mac=bmac, ram_mb=4096, vcpus=4, tpm=False, uefi=True,
    )
    print("[STAGE 5a] Booting Arch WM shared base builder...")
    define_and_start(xml, bname)
    ip = wait_dhcp_ip(bmac, manifest["network"]["name"])
    wait_ssh(manifest, ip)

    script = r"""set -euxo pipefail
sudo pacman-key --init
sudo pacman-key --populate archlinux
if ! grep -q 'x86_64_v3' /etc/pacman.conf; then
  sudo sed -i 's/^Architecture = auto/Architecture = x86_64 x86_64_v3/' /etc/pacman.conf
fi
sudo pacman -Syu --noconfirm
sudo mkdir -p /opt/ncui-src /opt/ncui-pkgs
mountpoint -q /opt/ncui-src || sudo mount -t virtiofs -o ro ncui-src /opt/ncui-src
mountpoint -q /opt/ncui-pkgs || sudo mount -t virtiofs -o ro ncui-pkgs /opt/ncui-pkgs

PKGS=(
  mesa vulkan-swrast seatd qemu-guest-agent spice-vdagent
  python python-gobject python-cairo python-pillow gtk4 gtk4-layer-shell cairo pango
  gsfonts ttf-nerd-fonts-symbols otf-font-awesome ttf-dejavu
  networkmanager pipewire wireplumber pipewire-pulse libpulse
  libvterm tmux sudo polkit xdg-utils wl-clipboard cliphist grim slurp ydotool
  playerctl jq swaync libnotify nftables iproute2 curl pciutils
)
sudo pacman -S --needed --noconfirm "${PKGS[@]}"
if ls /opt/ncui-pkgs/awww-*.pkg.tar.zst >/dev/null 2>&1; then
  sudo pacman -U --noconfirm --needed /opt/ncui-pkgs/awww-*.pkg.tar.zst
fi
# Install ALL 19 nc-* packages + all repo optional dependencies from dependencies.sh
mapfile -t ALL_OPTS < <(python3 - <<'PY'
import re
txt = open("/opt/ncui-src/dependencies.sh", encoding="utf-8").read()
pkgs = set()
for m in re.finditer(r"NC_OPTDEPS_[A-Z0-9_]+=\((.*?)\n\)", txt, re.S):
    for item in re.findall(r"['\"]([a-zA-Z0-9@._+-]+):", m.group(1)):
        pkgs.add(item)
pkgs -= {"tlp", "niri", "awww", "paru", "brave-bin", "waybar", "nvidia-utils", "onnxruntime-opt-cuda", "onnxruntime-cpu", "nc-win-w365", "nc-win-freerdp-teams-redir", "nc-ai", "nc-ai-gemini", "nc-bootloader", "nc-calendar", "nc-nftables", "nc-nut", "nc-print", "nc-asciifier", "nc-video-wallpaper", "nc-matrix", "nc-resilience", "nc-ui-input-daemons"}
for p in sorted(pkgs):
    print(p)
PY
)
REPO_OPTS=()
for p in "${ALL_OPTS[@]}"; do
  if pacman -Si "$p" >/dev/null 2>&1; then
    REPO_OPTS+=("$p")
  fi
done
if (( ${#REPO_OPTS[@]} > 0 )); then
  sudo pacman -S --needed --noconfirm "${REPO_OPTS[@]}" || true
fi
sudo pacman -U --noconfirm --needed $(ls /opt/ncui-pkgs/nc-*.pkg.tar.zst | grep -v '/nc-wm-') || \
  sudo pacman -U --noconfirm --needed --nodeps $(ls /opt/ncui-pkgs/nc-*.pkg.tar.zst | grep -v '/nc-wm-')

sudo systemctl enable NetworkManager qemu-guest-agent seatd || true
sudo systemctl mask systemd-networkd-wait-online.service systemd-time-wait-sync.service || true
sudo usermod -aG wheel,video,render,input,audio,seat tester || true
sudo pacman -Scc --noconfirm
sudo rm -f /etc/ssh/ssh_host_*
sudo truncate -s 0 /etc/machine-id
sudo cloud-init clean --logs || true
sync
sudo poweroff || true
"""
    r = ssh_cmd(manifest, ip, script, timeout=900.0)
    print(r.stdout[-1500:] if r.stdout else "")
    if r.returncode not in (0, 255):
        print(r.stderr[-1500:], file=sys.stderr)
        raise RuntimeError(f"Arch WM base builder failed (rc={r.returncode})")
    wait_shutoff(bname, timeout_s=90.0)
    virsh("undefine", bname, "--nvram")

    tmp_base = base_out.with_suffix(".tmp.qcow2")
    run_cmd(["qemu-img", "convert", "-O", "qcow2", "-c", str(bdisk), str(tmp_base)])
    tmp_base.replace(base_out)
    os.chmod(base_out, 0o444)
    bdisk.unlink(missing_ok=True)
    bseed.unlink(missing_ok=True)
    print(f"[OK] Built immutable Arch WM base: {base_out} ({base_out.stat().st_size // (1024*1024)} MiB)")


def create_and_snapshot_niri_clones(manifest: dict, force: bool = False) -> None:
    root = Path(manifest["storage_root"])
    base_img = root / "base" / "arch-niri-base.qcow2"
    if not base_img.is_file():
        raise RuntimeError(f"Missing {base_img}; run build-arch-niri-base first.")
    sync_local_src(manifest)
    snap_name = manifest["snapshot_name"]
    niri_vms = [v for v in manifest["vms"] if v["group"] == "niri"]

    def _setup_one(v: dict) -> str:
        name = v["name"]
        if not force and snap_name in (virsh("snapshot-list", name, "--name").stdout or ""):
            return f"SKIP {name}"
        disk = root / "disks" / f"{name}.qcow2"
        seed = root / "seeds" / f"{name}.iso"
        virsh("destroy", name)
        virsh("undefine", name, "--nvram", "--snapshots-metadata")
        disk.unlink(missing_ok=True)
        run_cmd(["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", str(base_img), str(disk)])

        dummies: list[Path] = []
        for idx, sz in enumerate(v.get("dummy_disks") or [], 1):
            dp = root / "dummy" / f"{name}-d{idx}.qcow2"
            dp.unlink(missing_ok=True)
            run_cmd(["qemu-img", "create", "-f", "qcow2", str(dp), sz])
            dummies.append(dp)

        make_seed_iso(manifest, name, name, seed)
        xml = render_domain_xml(
            manifest, name=name, description=v["description"],
            disk_path=disk, seed_iso=seed, mac=v["mac"],
            ram_mb=v["ram_mb"], vcpus=v["vcpus"], tpm=bool(v.get("tpm")),
            dummy_disks=dummies, uefi=True,
        )
        define_and_start(xml, name)
        wait_ssh(manifest, v["ip"], timeout_s=180.0)
        # Verify host identity, mounts, Niri/nc-ctl readiness
        check_s = (
            "set -e; hostname; lsblk -o NAME,SIZE,TYPE; "
            "ls /dev/tpmrm0 /opt/ncui-src/dev/nc-shot >/dev/null; "
            "for i in $(seq 1 20); do pgrep -u tester -x niri >/dev/null && break; sleep 1; done; "
            "echo NIRI_PID=$(pgrep -u tester -x niri || echo none); "
            "echo BAR_PID=$(pgrep -u tester -f nc-bar || echo none)"
        )
        r = ssh_cmd(manifest, v["ip"], check_s, timeout=90.0)
        # Shut down cleanly and create clean offline golden-ready snapshot
        ssh_cmd(manifest, v["ip"], "sync; sudo poweroff || true", timeout=30.0)
        wait_shutoff(name, timeout_s=60.0)
        virsh("snapshot-create-as", name, snap_name, "Clean golden-ready Arch+Niri clone", check=True)
        return f"OK {name} ({v['ip']}): {r.stdout.strip().splitlines()[-2:]}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_setup_one, v) for v in niri_vms]
        for f in concurrent.futures.as_completed(futs):
            print(" ", f.result())


def _wm_provision_script(v: dict) -> str:
    distro = v["distro"]
    wm = v["wm"]
    session = v["session"]

    if distro == "arch":
        if wm == "hyprland":
            pkg_line = "sudo pacman -S --needed --noconfirm hyprland kitty && sudo pacman -U --noconfirm --needed /opt/ncui-pkgs/nc-wm-hyprland-*.pkg.tar.zst"
            cfg = """mkdir -p /home/tester/.config/hypr
cp /usr/share/hypr/hyprland.lua /home/tester/.config/hypr/hyprland.lua
sed -i '/autogenerated/d; /hyprland-welcome/d' /home/tester/.config/hypr/hyprland.lua
cat >> /home/tester/.config/hypr/hyprland.lua <<'EOF'
hl.on("hyprland.start", function ()
  hl.exec_cmd("nc-bar")
  hl.exec_cmd("nc-ctl wallpaper restore")
end)
EOF
chown -R tester:tester /home/tester/.config/hypr"""
            exec_cmd = "start-hyprland"
        elif wm == "sway":
            pkg_line = "sudo pacman -S --needed --noconfirm sway foot && sudo pacman -U --noconfirm --needed /opt/ncui-pkgs/nc-wm-sway-*.pkg.tar.zst"
            cfg = """mkdir -p /home/tester/.config/sway
cat > /home/tester/.config/sway/config <<'EOF'
output * resolution 1920x1080
include ncui.conf
exec nc-bar
exec nc-ctl wallpaper restore
EOF
chown -R tester:tester /home/tester/.config/sway"""
            exec_cmd = "sway --unsupported-gpu"
        elif wm == "river":
            pkg_line = "sudo pacman -S --needed --noconfirm river-classic wlr-randr foot && sudo pacman -U --noconfirm --needed /opt/ncui-pkgs/nc-wm-river-*.pkg.tar.zst"
            cfg = """mkdir -p /home/tester/.config/river
cat > /home/tester/.config/river/init <<'EOF'
#!/bin/sh
riverctl default-layout rivertile
rivertile -view-padding 4 -outer-padding 4 &
[ -x "$HOME/.config/river/ncui.sh" ] && "$HOME/.config/river/ncui.sh" &
nc-bar &
nc-ctl wallpaper restore &
EOF
chmod +x /home/tester/.config/river/init
chown -R tester:tester /home/tester/.config/river"""
            exec_cmd = "river"
        else:  # qtile (Wayland)
            pkg_line = "sudo pacman -S --needed --noconfirm qtile xorg-xwayland wlr-randr foot && sudo pacman -U --noconfirm --needed /opt/ncui-pkgs/nc-wm-qtile-*.pkg.tar.zst"
            cfg = """mkdir -p /home/tester/.config/qtile
cat > /home/tester/.config/qtile/config.py <<'EOF'
import subprocess
from libqtile import hook, layout
from libqtile.config import Group, Key, Screen
from libqtile.lazy import lazy

mod = "mod4"
keys = [
    Key([mod], "Return", lazy.spawn("foot")),
    Key([mod], "i", lazy.spawn("nc-ctl settings")),
    Key([mod], "q", lazy.window.kill()),
]
groups = [Group(str(i)) for i in range(1, 5)]
layouts = [layout.MonadTall(margin=6), layout.Max()]
screens = [Screen()]

@hook.subscribe.startup_once
def _autostart():
    subprocess.Popen(["nc-bar"])
    subprocess.Popen(["nc-ctl", "wallpaper", "restore"])
EOF
chown -R tester:tester /home/tester/.config/qtile"""
            exec_cmd = "qtile start -b wayland"

        return f"""set -euxo pipefail
sudo pacman -Sy --noconfirm
{pkg_line}
{cfg}
{_autologin_snippet(exec_cmd, session)}
sudo pacman -Scc --noconfirm
sudo reboot || true
"""

    if distro == "fedora":
        return f"""set -euxo pipefail
sudo mkdir -p /opt/ncui-src /opt/ncui-pkgs
mountpoint -q /opt/ncui-src || sudo mount -t virtiofs -o ro ncui-src /opt/ncui-src || true
sudo dnf install -y sway foot qemu-guest-agent spice-vdagent mesa-dri-drivers gtk4 gtk4-layer-shell cargo rustc
bash /opt/ncui-src/install.sh
sudo systemctl enable --now NetworkManager qemu-guest-agent || true
mkdir -p /home/tester/.config/sway
cat > /home/tester/.config/sway/config <<'EOF'
output * resolution 1920x1080
include ncui.conf
exec nc-bar
exec nc-ctl wallpaper restore
EOF
chown -R tester:tester /home/tester/.config/sway
{_autologin_snippet("sway --unsupported-gpu", "wayland")}
sudo dnf clean all
"""

    if distro == "debian":
        return f"""set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive
sudo mkdir -p /opt/ncui-src /opt/ncui-pkgs
mountpoint -q /opt/ncui-src || sudo mount -t virtiofs -o ro ncui-src /opt/ncui-src || true
sudo apt-get update
sudo apt-get install -y linux-image-amd64 libgl1-mesa-dri libegl-mesa0 sway foot seatd qemu-guest-agent spice-vdagent
# Debian 12 (bookworm) lacks gtk4-layer-shell & modern rustc; require Debian 13+ (trixie) for install.sh
if [ "$(. /etc/os-release && echo "${{VERSION_ID%%.*}}")" -ge 13 ] 2>/dev/null; then
  bash /opt/ncui-src/install.sh
else
  echo "[SKIP] Debian < 13 lacks gtk4-layer-shell; skipping install.sh"
fi
sudo apt-get purge -y 'linux-image-*-cloud-amd64' linux-image-cloud-amd64 || true
sudo update-grub || true
sudo systemctl enable --now NetworkManager qemu-guest-agent seatd || true
sudo usermod -aG video,render,input,audio tester || true
mkdir -p /home/tester/.config/sway
cat > /home/tester/.config/sway/config <<'EOF'
output * resolution 1920x1080
include ncui.conf
exec nc-bar
exec nc-ctl wallpaper restore
EOF
chown -R tester:tester /home/tester/.config/sway
{_autologin_snippet("sway --unsupported-gpu", "wayland")}
sudo apt-get clean
"""

    if distro == "ubuntu":
        return f"""set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive
sudo mkdir -p /opt/ncui-src /opt/ncui-pkgs
mountpoint -q /opt/ncui-src || sudo mount -t virtiofs -o ro ncui-src /opt/ncui-src || true
sudo apt-get update
sudo apt-get install -y wayfire foot seatd qemu-guest-agent spice-vdagent gir1.2-gtk-4.0 gir1.2-gtk4layershell-1.0 libgtk4-layer-shell0 cargo rustc
bash /opt/ncui-src/install.sh
sudo systemctl enable --now NetworkManager qemu-guest-agent seatd || true
sudo usermod -aG video,render,input,audio,seat tester || true
cat > /home/tester/.config/wayfire.ini <<'EOF'
[core]
plugins = alpha animate autostart command decoration move place resize vswitch window-rules

[output:Virtual-1]
mode = 1920x1080@60000

[autostart]
autostart_wf_shell = false
bar = nc-bar
wallpaper = nc-ctl wallpaper restore
EOF
chown -R tester:tester /home/tester/.config/wayfire.ini
{_autologin_snippet("wayfire", "wayland")}
sudo apt-get clean
"""

    if distro == "mint":
        return f"""set -euxo pipefail
export DEBIAN_FRONTEND=noninteractive
sudo mkdir -p /opt/ncui-src /opt/ncui-pkgs
mountpoint -q /opt/ncui-src || sudo mount -t virtiofs -o ro ncui-src /opt/ncui-src || true
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg

# Bootstrap genuine Linux Mint 22.1 Xia repositories on Ubuntu 24.04 Noble base
MINT_MIRROR="https://mirrors.edge.kernel.org/linuxmint-packages"
KEY_DEB=$(curl -fsSL "$MINT_MIRROR/pool/main/l/linuxmint-keyring/" | grep -oE 'linuxmint-keyring_[0-9.]+_all\\.deb' | sort -V | tail -n1)
curl -fsSL "$MINT_MIRROR/pool/main/l/linuxmint-keyring/$KEY_DEB" -o /tmp/linuxmint-keyring.deb
sudo dpkg -i /tmp/linuxmint-keyring.deb
rm -f /tmp/linuxmint-keyring.deb

sudo tee /etc/apt/sources.list.d/official-package-repositories.list >/dev/null <<EOF
deb $MINT_MIRROR xia main upstream import backport
EOF
sudo tee /etc/apt/preferences.d/official-package-repositories.pref >/dev/null <<'EOF'
Package: *
Pin: origin mirrors.edge.kernel.org
Pin-Priority: 700
EOF

sudo apt-get update
sudo apt-get install -y -o Dpkg::Options::="--force-confold" mint-info-cinnamon mintsystem mint-common || \
  sudo apt-get install -y -o Dpkg::Options::="--force-confold" mintsystem mint-common
sudo apt-get install -y --allow-downgrades -o Dpkg::Options::="--force-confnew" base-files/xia || true
sudo apt-get install -y labwc foot seatd qemu-guest-agent spice-vdagent
bash /opt/ncui-src/install.sh
sudo systemctl enable --now NetworkManager qemu-guest-agent seatd || true
sudo usermod -aG video,render,input,audio,seat tester || true
mkdir -p /home/tester/.config/labwc
cat > /home/tester/.config/labwc/autostart <<'EOF'
nc-bar &
nc-ctl wallpaper restore &
EOF
chmod +x /home/tester/.config/labwc/autostart
chown -R tester:tester /home/tester/.config/labwc
{_autologin_snippet("labwc", "wayland")}
sudo apt-get clean
"""

    raise ValueError(f"Unsupported distro: {distro}")


def build_group_vms(manifest: dict, group: str, force: bool = False) -> None:
    root = Path(manifest["storage_root"])
    sync_local_src(manifest)
    snap_name = manifest["snapshot_name"]
    targets = [v for v in manifest["vms"] if v["group"] == group]

    def _build_one(v: dict) -> str:
        name = v["name"]
        if not force and snap_name in (virsh("snapshot-list", name, "--name").stdout or ""):
            return f"SKIP {name}"
        base_img = root / "base" / v["base_image"]
        if not base_img.is_file():
            raise RuntimeError(f"Missing base image {base_img}")
        disk = root / "disks" / f"{name}.qcow2"
        seed = root / "seeds" / f"{name}.iso"
        virsh("destroy", name)
        virsh("undefine", name, "--nvram", "--snapshots-metadata")
        disk.unlink(missing_ok=True)
        run_cmd(["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", str(base_img), str(disk)])
        if not v.get("cow_clone"):
            run_cmd(["qemu-img", "resize", str(disk), f"{v['disk_gb']}G"])

        make_seed_iso(manifest, name, name, seed)
        xml = render_domain_xml(
            manifest, name=name, description=v["description"],
            disk_path=disk, seed_iso=seed, mac=v["mac"],
            ram_mb=v["ram_mb"], vcpus=v["vcpus"], tpm=bool(v.get("tpm")),
            uefi=(v["distro"] != "fedora"),
        )
        print(f"  [{name}] Starting VM...")
        define_and_start(xml, name)
        wait_ssh(manifest, v["ip"], timeout_s=210.0)
        print(f"  [{name}] SSH ready at {v['ip']}, provisioning {v['distro']}/{v['wm']}...")
        r = ssh_cmd(manifest, v["ip"], _wm_provision_script(v), timeout=1200.0)
        if r.returncode not in (0, 255):
            tail = (r.stdout or "")[-1500:] + "\nSTDERR:\n" + (r.stderr or "")[-1500:]
            raise RuntimeError(f"{name} provisioning failed (rc={r.returncode}):\n{tail}")
        # Reboot cleanly so tty1 autologin launches the WM/compositor, then verify!
        if v["distro"] != "arch":
            ssh_cmd(manifest, v["ip"], "sync; sudo reboot || true", timeout=30.0)
        time.sleep(8.0)
        wait_ssh(manifest, v["ip"], timeout_s=180.0)
        verify_s = (
            "set -e; . /etc/os-release; echo OS=$ID:$VERSION_ID; "
            "ls /opt/ncui-src/packages/nc-ui-core/core/config.py >/dev/null; "
            "for i in $(seq 1 20); do pgrep -u tester -f 'Hyprland|sway|river|qtile|wayfire|labwc' >/dev/null && break; sleep 1; done; "
            "echo WM=$(pgrep -u tester -a -f 'Hyprland|sway|river|qtile|wayfire|labwc' | head -n1 || echo none)"
        )
        vr = ssh_cmd(manifest, v["ip"], verify_s, timeout=60.0)
        ssh_cmd(manifest, v["ip"], "sync; sudo poweroff || true", timeout=30.0)
        wait_shutoff(name, timeout_s=60.0)
        virsh("snapshot-create-as", name, snap_name, f"Clean golden-ready {v['distro']}/{v['wm']}", check=True)
        return f"OK {name} ({v['ip']}): {vr.stdout.strip().splitlines()}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(_build_one, v): v["name"] for v in targets}
        for f in concurrent.futures.as_completed(futs):
            print(" ", f.result())


def main() -> int:
    manifest = load_manifest()
    ap = argparse.ArgumentParser(description="Provision NC-UI 12-VM KVM test farm")
    ap.add_argument("stage", choices=["arch-niri-base", "niri-clones", "arch-wm-base", "arch-wms", "distros", "all"])
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    if args.stage in ("arch-niri-base", "all"):
        build_arch_niri_base(manifest, force=args.force)
    if args.stage in ("niri-clones", "all"):
        create_and_snapshot_niri_clones(manifest, force=args.force)
    if args.stage in ("arch-wm-base", "all"):
        build_arch_wm_base(manifest, force=args.force)
    if args.stage in ("arch-wms", "all"):
        build_group_vms(manifest, "arch-wm", force=args.force)
    if args.stage in ("distros", "all"):
        build_group_vms(manifest, "distro", force=args.force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
