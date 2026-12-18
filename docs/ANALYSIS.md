# ps4linuxfpkg — repository analysis

Pinned to commit `fd666ab` ("Reinstall safety… bump to 1.01"), v1.01 in the Makefile.

## 1. What this is

A single fake PS4 package (`ps4-linux-installer.pkg`) that automates
[DionKill's manual PS4-Linux tutorial](https://dionkill.github.io/ps4-linux-tutorial/):
pick distro → pick drive → press X. The app downloads kernel + patched initramfs
+ rootfs, writes the boot files, drops a `ps4li.conf` install job, ships the
`ps4-linux-loader` payload to GoldHEN's PayLoader, and the patched initramfs
performs an unattended format/extract on the next boot.

Two coupled halves:

- **Console app** (`src/*.c`, ~3.3k lines C, OpenOrbis toolchain, SDL2 UI).
- **Patched initramfs** (`initramfs/*.sh`, POSIX shell, spliced into upstream
  `initramfs-ps4` by `scripts/initramfs_tool.py`).

The contract between them is the `ps4li.conf` job file, and `tests/test_job_conf.sh`
tests exactly that contract by parsing with the real `read_job()` from the
initramfs script.

## 2. Architecture

| module | role |
| --- | --- |
| `src/main.c` | screen state machine, install/boot orchestration, job writer, payload injector, log |
| `src/ui.c` | 1080p SDL canvas: glyph cache, background cache, blend, input poll |
| `src/net.c` | TCP, HTTPS GET via libSceHttp/libSceSsl, redirect resolution, file PUT |
| `src/ftp.c` | minimal FTP client used as the `/data` write fallback (GoldHEN :2121) |
| `src/storage.c` | statfs wrappers, mkdir -p, archive search, write probe |
| `src/catalog.h` | kernel + distro URL table |
| `initramfs/ps4li-auto.sh` | unattended install (read job, format, copy, extract, resume) |
| `initramfs/ps4li-rescue.sh` | guided/manual installer, `ps4li status` |
| `initramfs/hook.sh` | tiny `run_hooks autoinstall` shim |

Data flow for a first install:

```
UI ─ run_install()
  ├─ reinstall guard (kernel probe / ps4li.installed marker)
  ├─ download_to(bzImage)      → bootdir/bzImage
  ├─ put_file(INITRAMFS_LOCAL) → bootdir/initramfs.cpio.gz   (bundled, /app0/assets)
  ├─ download_to(distro)       → bootdir/distro.tar.xz
  ├─ write_bootargs / write_vram
  ├─ write_job                 → bootdir/ps4li.conf
  ├─ install_payload_files     → /data/payloads/ps4-linux-loader.elf
  └─ try_inject()              → TCP 9090 PayLoader, 3 attempts
next boot:
  kernel → initramfs hook → ps4li-auto.sh ⇒ consume_job → install_* → switch_root
```

`ui.c` is the hot path: every frame was re-rasterising glyphs until the glyph
cache landed; the release notes trace that fix (v1.0.2 → v1.0.3 frame format).

## 3. Strengths

- **Clean module boundaries.** `main.c` owns policy, the rest are leaf utilities.
  No import cycles (graph report: 0 cycles, 21 communities).
- **Atomic writes.** `sink_open/sink_write/sink_close` write to `*.part` and
  `rename()` on success; a failed download never leaves a half file in place.
- **Real diagnostics.** `log_persist()` keeps the last 8 KB at `/data/ps4li.log`,
  includes `errno` and byte counts on short writes, and dumps raw `statfs`
  counters — readable over GoldHEN FTP after a failure.
- **Correct statfs handling.** `fs_free()` falls back `f_bavail → f_bfree` because
  Orbis returns 0 `bavail` on FAT32 and PFS; this is a real bug fixed properly.
- **Reinstall safety.** Existing boot files (not just this app's marker) count as
  an install, so a second run refreshes boot files instead of re-erasing.
- **Tested job contract.** `tests/test_job_conf.sh` extracts and evals the real
  parser, and CI runs it before packaging.
- **CI is real.** Toolchain fetch → build → verify → checksum → artifact +
  rolling `latest` release. `verify-package.sh` gates the pkg.

## 4. Findings

### High

1. **No integrity verification of any download.** `bzImage`, `initramfs` (bundled,
   ok), and the 1–2 GB `distro.tar.xz` are fetched from third-party hosts
   (`gatto.fae5.de`, `ErkkolaMaitohappo/…`) with no `sha256`/signature check.
   `DistroEntry.size` is an *approximate* free-space hint, not a length check.
   A compromised release or a truncated transfer installs a rootfs the app never
   validated. `net_download` only detects short writes via the sink, not content.
   *Fix:* add a `sha256[32]` per catalog entry, hash on the fly in `sink_write`,
   and abort `sink_close` on mismatch.

2. **Hardcoded discovery host `192.168.18.16`.** `HOST_CANDIDATES` is the author's
   LAN IP plus `127.0.0.1`. On any other network the first probe burns the full
   10 s connect timeout before falling back to loopback, so app start can stall
   ~10–20 s. On the console itself `127.0.0.1` is always correct, so the LAN
   entry is dead weight.
   *Fix:* drop `192.168.18.16`, or probe loopback first and short-timeout the rest.

3. **No cancel during a multi-GB download.** `run_install()` blocks the main loop
   inside `net_download`; `progress_cb` redraws, but `ui_poll()` never runs until
   the transfer finishes or fails. A stuck 2 GB pull cannot be aborted from the
   pad. *Fix:* make `progress_cb` poll input for a cancel flag and return non-zero
   from the callback.

### Medium

4. **VRAM default contradicts the bundled payload.** `g_opts = {1, 2048, …}` sets
   a 2048 MB boot VRAM default, but `fetch-payload.sh` bundles the **1024 MB**
   loader build, and the README/release notes say "1 GB is what the guide requires
   for the first installation." `vram.txt` is read at runtime, but the first boot
   from a freshly-installed drive uses the loader's own default if the file is
   unreadable. *Fix:* default `boot_vram` to 1024, or bundle the matching variant.

5. **Version drift.** `Makefile VERSION := 1.01`, `docs/RELEASE_NOTES.md` says
   **v1.0.5**, git history bumps "to 1.01". Three version identities. CI tags
   `latest` and `dist/` checksums, so the pkg contents are traceable, but the
   human-facing version is ambiguous. *Fix:* one `VERSION` file consumed by
   Makefile and release notes.

6. **`catalog.h INITRAMFS_URL` is dead.** The app uses the bundled
   `INITRAMFS_LOCAL`; the build uses its own `UPSTREAM_URL` in
   `build-initramfs.sh`. Two copies of the same upstream URL that can rot
   independently. *Fix:* delete the define or source both from one place.

7. **`fs_find_archive()` returns the first match.** A USB with several archives
   (`*.tar.xz/.gz/.zst`) yields a nondeterministic pick from `readdir` order.
   *Fix:* require an explicit filename from the job, or sort and require one.

8. **Silent auto-install downgrade on reinstall.** In `run_install()` an existing
   install with `erase_existing` off sets `g_opts.auto_install = 0` and continues
   boot-only. That is the safe default, but it mutates the user's chosen option
   with no confirmation screen — the UI said "automatic", the run did boot-only.
   *Fix:* show a one-line confirm ("Existing Linux found — refresh boot files
   only?").

9. **`sink_open` FTP fallback on any `fopen` failure.** A bad path and a
   permission denial both route through GoldHEN FTP, which maps paths differently
   and may write to an unintended location (or 550). The log records the reason,
   but the fallback is unconditional. *Fix:* only fall back on
   `EACCES/EPERM/EROFS`, not on `ENOENT`/`ENOSPC`.

### Low

10. `snprintf`-heavy fixed buffers (`bootargs` 768/`extra` 192) are safe but
    truncate silently; a very long `bootargs.extra` is dropped without a log line.
11. `net.c` follows `Location` without scheme/host validation; all current URLs
    are `https`, so this is latent, not live.
12. `fetch-payload.sh` skips the fetch if both files exist, so a bumped `VERSION`
    will silently keep the old payload until the files are deleted.
13. `publish.sh` defaults to tag `v1.0.0` while CI publishes `latest`; running both
    creates divergent release tags.
14. No unit tests for `storage.c`, `net.c`, or `ftp.c`; the only automated test is
    the shell job-conf check. `net.c`'s redirect/HTTPS logic is untested outside
    a real console.
15. `ui.c` input is polled once per 16 ms frame; long multi-phase renders
    (`render_work_now` during install) do not poll, reinforcing finding 3.

## 5. Security posture (within the jailbroken-console threat model)

- Fake-package install is the intended mechanism; no privilege escalation beyond
  what GoldHEN already grants.
- GoldHEN FTP fallback is likely anonymous/plaintext on the LAN — acceptable for a
  home console, but it is a write path an attacker on the same LAN could race.
- The real exposure is the **unverified third-party payloads** (finding 1): kernel
  and rootfs are trusted purely on HTTPS to mutable GitHub/Mega-adjacent hosts.
- `ps4li-rescue.sh`/`ps4li-auto.sh` run as root in the initramfs; `sh -n` syntax
  checks run in `build-initramfs.sh`, which is good, but no shellcheck.

## 6. Recommended order of work

1. Add per-catalog `sha256` and enforce it in `sink_write`/`sink_close` (H1).
2. Make the download cancellable (H3) — it also fixes the frozen-pad report.
3. Fix the VRAM default or bundle the matching loader (M4).
4. Unify the version string (M5).
5. Add `shellcheck` to CI for the initramfs scripts.
6. Delete `catalog.h INITRAMFS_URL` or single-source it (M6).

## 7. Evidence

Read in full: `src/main.c` (1751), `src/net.c` (419), `src/ftp.c` (330),
`src/storage.c` (198), `src/ui.c` (600), `src/catalog.h` (69), `initramfs/hook.sh`,
`initramfs/ps4li-auto.sh` (340), `initramfs/ps4li-rescue.sh` (209),
`scripts/{build,build-initramfs,fetch-payload,publish,setup-toolchain,verify-package}.sh`,
`tests/test_job_conf.sh`, `Makefile`, `README.md`, `docs/RELEASE_NOTES.md`,
`.github/workflows/build.yml`, `graphify-out/GRAPH_REPORT.md`.

Didn't run the build (needs the OpenOrbis toolchain + network); findings are from
static reading and the CI configuration.
