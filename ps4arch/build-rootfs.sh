#!/usr/bin/env bash
# ps4arch — build the Niri + DMS rootfs and pack it as distro.tar.xz.
# Run as root on an x86_64 Arch box (the PS4 itself is fine).
#   ./ps4arch/build-rootfs.sh [workdir]
# Output: ../dist/distro.tar.xz + ../dist/SHA256SUMS
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="${1:-/var/tmp/ps4arch-rootfs}"
ROOT="$WORK/rootfs"
OUTDIR="${OUTDIR:-$HERE/../dist}"
OUT="$OUTDIR/distro.tar.xz"

say() { printf '\n== %s\n' "$*"; }
die() { echo "error: $*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root"
command -v pacstrap >/dev/null || die "pacstrap missing: pacman -S arch-install-scripts"

PACKAGES="$(grep -vE '^[[:space:]]*(#|$)' "$HERE/packages-niri.txt" | grep -vx 'sddm' | tr '\n' ' ')"

say "preparing $WORK"
mkdir -p "$WORK" "$OUTDIR"
rm -rf "$ROOT"
mkdir -p "$ROOT"

# Working pacman.conf: host's plus the ps4-video repo (the -ps4 GPU stack).
cp /etc/pacman.conf "$WORK/pacman.conf"
cat >> "$WORK/pacman.conf" <<'CONF'

[ps4-video]
SigLevel = Optional
Server = https://dionkill.github.io/ps4-video-archlinux/repo/
CONF

say "pacstrap (518-pkg closure, ~750 MiB download)"
pacstrap -C "$WORK/pacman.conf" -P -K -c "$ROOT" $PACKAGES

# Arch currently ships xorg-server 26.1.0-2 requiring xf86-input-libinput,
# whose own X-ABI-XINPUT_VERSION conflict rejects that xorg-server. Install
# xorg-server with the driver assumed (Wayland session needs no X input), then sddm.
say "xorg-server + sddm (work around the current xf86-input-libinput conflict)"
arch-chroot "$ROOT" pacman -S --noconfirm --assume-installed xf86-input-libinput=1.5.0-2 xorg-server
arch-chroot "$ROOT" pacman -S --noconfirm sddm

say "repo pin and IgnorePkg"
grep -q '^\[ps4-video\]' "$ROOT/etc/pacman.conf" || cat >> "$ROOT/etc/pacman.conf" <<'CONF'

[ps4-video]
SigLevel = Optional
Server = https://dionkill.github.io/ps4-video-archlinux/repo/
CONF
sed -i -E 's|^#?IgnorePkg[[:space:]]*=.*|IgnorePkg = mesa libdrm lib32-mesa lib32-libdrm|' "$ROOT/etc/pacman.conf"

say "locale"
sed -i 's|^#en_US.UTF-8 UTF-8|en_US.UTF-8 UTF-8|' "$ROOT/etc/locale.gen"
arch-chroot "$ROOT" locale-gen

say "overlay"
cp -a "$HERE/overlay/." "$ROOT/"

say "user ps4"
arch-chroot "$ROOT" useradd -m -u 1000 -G wheel,video,audio,input,render -s /usr/bin/fish ps4 2>/dev/null || true
printf 'ps4:ps4\n' | arch-chroot "$ROOT" chpasswd
arch-chroot "$ROOT" passwd -d root 2>/dev/null || true

# DMS autostart inside the niri session
mkdir -p "$ROOT/home/ps4/.config/systemd/user/niri.service.wants"
ln -sf /usr/lib/systemd/user/dms.service \
    "$ROOT/home/ps4/.config/systemd/user/niri.service.wants/dms.service"
chown -R 1000:1000 "$ROOT/home/ps4"

say "enabling services"
for s in sddm.service NetworkManager.service bluetooth.service apu.service \
         apu-pin.timer earlyoom.service systemd-timesyncd.service \
         ps4arch-flatpak-init.service; do
    arch-chroot "$ROOT" systemctl enable "$s" >/dev/null 2>&1 || echo "warn: could not enable $s"
done

say "cleaning the image pacman cache"
rm -rf "$ROOT/var/cache/pacman/pkg/"*

say "packing $OUT"
tar -cJf "$OUT" --numeric-owner -C "$ROOT" .
( cd "$OUTDIR" && sha256sum distro.tar.xz > SHA256SUMS )
ls -lh "$OUT" "$OUTDIR/SHA256SUMS"
