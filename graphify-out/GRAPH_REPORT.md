# Graph Report - ps4linuxfpkg  (2026-11-04)

## Corpus Check
- 25 files · ~19,460 words
- Verdict: corpus is large enough that graph structure adds value.
- Unclassified: 8 file(s) not represented in the graph (top: (none) 3, .ttf 2, .prx 2)

## Summary
- 290 nodes · 610 edges · 21 communities (15 shown, 6 thin omitted)
- Extraction: 89% EXTRACTED · 11% INFERRED · 0% AMBIGUOUS · INFERRED: 69 edges (avg confidence: 0.85)
- Token cost: 0 input · 0 output

## Graph Freshness
- Built from commit: `321cd218`
- Run `git rev-parse HEAD` and compare to check if the graph is stale.
- Run `graphify update .` after code changes (no API cost).

## Community Hubs (Navigation)
- main.c
- storage.c
- ui.c
- run_install
- net.c
- with
- ftp.c
- initramfs_tool.py
- PS4 Linux Installer
- ps4li-rescue.sh
- PS4 Linux Installer v1.0.5
- ps4li-auto.sh
- make-icon.py
- build.sh
- verify-package.sh
- setup-toolchain.sh
- test_job_conf.sh
- hook.sh
- build-initramfs.sh
- fetch-payload.sh
- publish.sh

## God Nodes (most connected - your core abstractions)
1. `run_install()` - 17 edges
2. `header()` - 15 edges
3. `ui_text()` - 15 edges
4. `render()` - 14 edges
5. `PS4 Linux Installer` - 14 edges
6. `footer()` - 12 edges
7. `discover_targets()` - 12 edges
8. `main()` - 12 edges
9. `notify()` - 11 edges
10. `put_file()` - 11 edges

## Surprising Connections (you probably didn't know these)
- `render()` --calls--> `ui_present()`  [INFERRED]
  src/main.c → src/ui.c
- `sink_open()` --calls--> `ftp_begin()`  [INFERRED]
  src/main.c → src/ftp.c
- `sink_write()` --calls--> `ftp_write()`  [INFERRED]
  src/main.c → src/ftp.c
- `sink_close()` --calls--> `ftp_end()`  [INFERRED]
  src/main.c → src/ftp.c
- `put_file()` --calls--> `fs_size()`  [INFERRED]
  src/main.c → src/storage.c

## Import Cycles
- None detected.

## Communities (21 total, 6 thin omitted)

### Community 0 - "main.c"
Cohesion: 0.20
Nodes (22): draw_list(), fmt_size(), footer(), free_text(), header(), paragraph_draw(), pill(), render() (+14 more)

### Community 1 - "storage.c"
Cohesion: 0.09
Nodes (17): auto_pick(), cycle_option(), discover_targets(), fail_screen(), handle_input(), main(), target_free(), net_shutdown() (+9 more)

### Community 2 - "ui.c"
Cohesion: 0.16
Nodes (17): background(), blend_pixel(), div255(), draw_one_char(), draw_text(), face_for(), glyph_get(), glyph_width() (+9 more)

### Community 3 - "run_install"
Cohesion: 0.16
Nodes (27): download_to(), find_source_usb(), import_manual_distro(), install_payload_files(), log_line(), log_persist(), make_job_id(), notify() (+19 more)

### Community 4 - "net.c"
Cohesion: 0.11
Nodes (7): extract_location(), net_download(), net_init(), net_send_file(), net_tcp_probe(), set_err(), tcp_connect()

### Community 5 - "with"
Cohesion: 0.09
Nodes (21): jobs, package, name, on, push, workflow_dispatch, runs-on, steps (+13 more)

### Community 6 - "ftp.c"
Cohesion: 0.26
Nodes (16): ftp_begin(), ftp_end(), ftp_mkdir(), ftp_probe(), ftp_probe_host(), ftp_set_host(), ftp_write(), login() (+8 more)

### Community 7 - "initramfs_tool.py"
Cohesion: 0.21
Nodes (10): _align4(), cmd_extract(), cmd_list(), cmd_patch(), upsert(), Entry, find(), main() (+2 more)

### Community 8 - "PS4 Linux Installer"
Cohesion: 0.12
Nodes (16): Building, Changing kernel arguments without rebuilding, Credits, Distros, Features, Install the package, Kernels, Layout (+8 more)

### Community 9 - "ps4li-rescue.sh"
Cohesion: 0.37
Nodes (13): choose_mode(), cmd_guide(), cmd_install(), cmd_status(), die(), find_distro(), find_jobdir(), main() (+5 more)

### Community 10 - "PS4 Linux Installer v1.0.5"
Cohesion: 0.17
Nodes (11): Distros, Fixed in v1.0.2, Fixed in v1.0.3, Fixed in v1.0.4, Fixed in v1.0.5, Highlights, Install, Known limitations (+3 more)

### Community 11 - "ps4li-auto.sh"
Cohesion: 0.41
Nodes (10): consume_job(), fail(), find_job(), install_external(), install_internal(), job_already_done(), read_job(), say() (+2 more)

### Community 12 - "make-icon.py"
Cohesion: 0.27
Nodes (5): in_ellipse(), lerp(), main(), pixel(), triangle()

### Community 13 - "build.sh"
Cohesion: 0.33
Nodes (5): DOTNET_SYSTEM_GLOBALIZATION_INVARIANT, LD_LIBRARY_PATH, OO_PS4_TOOLCHAIN, PATH, build.sh script

### Community 14 - "verify-package.sh"
Cohesion: 0.40
Nodes (5): check(), DOTNET_SYSTEM_GLOBALIZATION_INVARIANT, LD_LIBRARY_PATH, OO_PS4_TOOLCHAIN, verify-package.sh script

## Knowledge Gaps
- **7 isolated node(s):** `OO_PS4_TOOLCHAIN`, `PATH`, `LD_LIBRARY_PATH`, `DOTNET_SYSTEM_GLOBALIZATION_INVARIANT`, `OO_PS4_TOOLCHAIN` (+2 more)
  These have ≤1 connection - possible missing edges or undocumented components. (Counts symbols only; 91 node(s) total have ≤1 connection when file, concept and rationale nodes are included.)
- **6 thin communities (<3 nodes) omitted from report** — run `graphify query` to explore isolated nodes.

## Suggested Questions
_Questions this graph is uniquely positioned to answer:_

- **Why does `main()` connect `storage.c` to `main.c`, `run_install`, `net.c`, `ftp.c`?**
  _High betweenness centrality (0.017) - this node is a cross-community bridge._
- **Are the 2 inferred relationships involving `run_install()` (e.g. with `fs_exists()` and `fs_join()`) actually correct?**
  _`run_install()` has 2 INFERRED edges - model-reasoned connections that need verification._
- **What connects `OO_PS4_TOOLCHAIN`, `PATH`, `LD_LIBRARY_PATH` to the rest of the system?**
  _7 weakly-connected nodes found - possible documentation gaps or missing edges._
- **Should `storage.c` be split into smaller, more focused modules?**
  _Cohesion score 0.09113300492610837 - nodes in this community are weakly interconnected._
- **Are the 2 inferred relationships involving `header()` (e.g. with `ui_heading()` and `ui_text()`) actually correct?**
  _`header()` has 2 INFERRED edges - model-reasoned connections that need verification._
- **Should `net.c` be split into smaller, more focused modules?**
  _Cohesion score 0.1067193675889328 - nodes in this community are weakly interconnected._
- **Are the 12 inferred relationships involving `ui_text()` (e.g. with `draw_list()` and `footer()`) actually correct?**
  _`ui_text()` has 12 INFERRED edges - model-reasoned connections that need verification._