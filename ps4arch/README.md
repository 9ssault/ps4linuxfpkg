# ps4arch — the OS image build (inside ps4linuxfpkg)

The installer repo also carries the ps4arch rootfs build (no separate repo).

- `packages-niri.txt` — explicit package seeds (closure = 518 pkgs, ~3.2 GiB).
  Niri + DMS (dux-shell/quickshell) + SDDM + PipeWire + flatpak/ostree + plymouth.
- `build-rootfs.sh [workdir]` — pacstrap rootfs (Arch + ps4-video), applies the
  overlay, creates user `ps4`, enables services, packs `../dist/distro.tar.xz`.
- `overlay/` — files copied into the rootfs:
  - `/etc/hostname` ps4arch, locale, vconsole, os-release
  - `/etc/sddm.conf.d/10-autologin.conf` (User=ps4, Session=niri)
  - `/etc/systemd/zram-generator.conf`, `/etc/sysctl.d/99-ps4.conf`
  - apu.service / apu-pin.timer / ps4-thermal-guard.service + apu tooling
  - `ps4arch-flatpak-init.service` + `/etc/profile.d/ps4-flatpak-mesa.sh`
  - `/home/ps4/.config/niri` + `/home/ps4/.config/dms` (session config)

Kernel stays Strawberry 7.1.3 (Aeolia/Belize). Initramfs is gaycorp/thebe-initramfs.
The distro tarball is the `distro.tar.xz` the installer's initramfs extracts.

Usage (as root, on the PS4 or any x86_64 Arch):
    ./ps4arch/build-rootfs.sh
    # -> dist/distro.tar.xz + dist/SHA256SUMS
