#!/usr/bin/env bash
# Fetches the ps4-linux-loader payload that gets bundled into the .pkg.
# The old ps4-linux/ps4-linux-loader repo is gone; the loader is now
# ArabPixel's firmware-agnostic mirror and its prebuilt payloads are served
# from the WebKitty repo's includes/payloads/Linux/ directory.
set -euo pipefail

cd "$(dirname "$0")/.."

ELF_URL="${ELF_URL:-https://raw.githubusercontent.com/ArabPixel/WebKitty/main/includes/payloads/Linux/linux-1024mb.elf}"

if [ -f ps4-linux-loader.elf ] && [ -f ps4-linux-loader.bin ]; then
  exit 0
fi

command -v objcopy >/dev/null 2>&1 || {
  echo "objcopy (binutils) is required to derive the .bin payload" >&2
  exit 1
}

curl -fsL -o ps4-linux-loader.elf "$ELF_URL"
objcopy ps4-linux-loader.elf \
  --only-section .text --only-section .data \
  --only-section .bss --only-section .rodata \
  -O binary ps4-linux-loader.bin

echo "fetched ps4-linux-loader (linux-1024mb.elf from ArabPixel/WebKitty)"
