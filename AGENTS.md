# AGENTS.md

## Project

This is a Windows-only Python 3.11+ Tkinter application for managing LDPlayer and MuMu emulator instances. The main UI, scheduling logic, and Windows integration live in `模拟器管理工具.pyw`; emulator discovery and instance operations live in `ld_instance_manager.py`.

## Development

- Use the local virtual environment when available: `.venv\Scripts\python.exe`.
- Run `python -m py_compile 模拟器管理工具.pyw ld_instance_manager.py` before packaging.
- Build with `模拟器管理工具.spec`.
- PyInstaller in the DeepSeek Harness may fail while creating isolated child-process pipes. In that environment use:

```powershell
.venv\Scripts\python.exe -c "import sys; sys._pyi_isolated_subprocess=True; from PyInstaller.__main__ import run; run(['--clean','--noconfirm','.\\模拟器管理工具.spec'])"
```

- The reproducible build output is `dist\模拟器管理工具.exe`.
- The root `模拟器管理工具.exe` is the tracked release artifact and should be replaced only after a successful build and launch smoke test.

## Safety

- Do not commit `instance_config.json`, `快照\`, runtime logs, `.venv\`, `build\`, or `dist\`.
- Do not call Windows power commands during tests.
- Keep long-running emulator discovery and process operations off the Tkinter main thread.
- UI callbacks and daemon threads must log unexpected exceptions.

## UI

The main window is a single window with a **top segmented tab bar** (not a `ttk.Notebook`, and no bottom nav bar): four pages named 实例, 任务, 诊断, 日志. The pages are plain `tk.Frame` objects in the `pages` dict, switched by `pack`/`pack_forget` in `_switch_page`.

- Theme: Windows 11 light. Colors come from the constants block in `模拟器管理工具.pyw` (`BG`, `CARD`, `TEXT`, `TEXT_SUB`, `TEXT_LIGHT`, `BORDER`, `PRIMARY` `#0067C0`, `GREEN`, `RED`, `YELLOW`, plus `INPUT_BG`, `TEXT_AREA`, `CARD_SUBTLE`, `SEGMENT_BG`). Do not hardcode hex values or `"white"` in widget options.
- Buttons: use `RoundedButton`, which is a self-drawn `tk.Canvas` rounded rectangle. Its public API (`set_text`, `config_bg`, `config(command=...)`) is unchanged, so existing call sites keep working. Fill color picks the visual level automatically: dark → filled, white/neutral → outlined with dark text, `TEXT_LIGHT` → grey busy state. Pass `variant="outline"`, `"outline-danger"`, `"outline-success"` or `"ghost"` to force one.
- Scrolling: each of 实例/任务/诊断 has exactly **one** scroll region created by `make_scroll_page()`. The 日志 page has no page-level scroll region — its `tk.Text` scrolls itself. Never put a scroll region inside another one.
- Wheel events: one global handler, `_global_mousewheel`, bound once with `root.bind_all`. It resolves the target by walking the widget's `master` chain for the `_scroll_canvas` marker set by `make_scroll_page`. Do not add per-widget `<MouseWheel>` bindings.
- Action buttons on the instance page are grouped by function: 查看 / 配置 / 危险, with the destructive 关闭全部实例 isolated on its own row.
- Preserve the existing task and instance widget attributes used by scheduling logic (`inst_rows_frame`, `shutdown_tasks_frame`, `launch_tasks_frame`, `self._inst_vars`, the task `vars` dict, `launch_interval_var`, `env_*`).

## MuMu detection

MuMu has two unrelated version numbers, and only the second one appears in the filesystem:

- **Product / installer version** — e.g. `6.3.0.0` in the uninstall key's `DisplayVersion`.
- **Engine version** — decides the instance directory name (`vms\MuMuPlayer-12.0-0`, `vms\MuMuPlayer-15.0-3`) and the `nx_device\<ver>` subdirectory.

The engine version changes on upgrade, so **never hardcode `12.0`**. Use the helpers in `ld_instance_manager.py`:

- `parse_mumu_vm_dir(name)` → `(version_tuple, index)` or `None` — match instance dirs with this instead of `startswith("MuMuPlayer-12.0-")`.
- `resolve_mumu_manager(path)` → accepts the exe, the install root, `nx_main`, or any shallow parent, and returns the `MuMuManager.exe` path. The 浏览 button asks for the **install folder**, not the exe, because the exe's name and location move between versions.
- `find_mumu_vms_dirs()` / `find_mumu_instances_on_disk()` / `find_mumu_instance_dir(index)` — version-agnostic discovery, de-duplicated by instance index keeping the highest engine version.
- `detect_mumu_from_registry()` — the authoritative source. The installer writes the install directory to the uninstall key's **`InstallLocation`**; the older field names (`InstallPath`, `Path`, `InstallDir`) are never populated there, which is why detection used to fall through to a full-disk walk.

`auto_detect_mumu()` must keep the registry lookup **first**: it answers in about 1 ms, whereas the process/WMIC probes cost ~15 s of timeouts and the drive walk is worse. `_log_info` is for informational lines — `_log_error` appends a traceback, and calling it outside an exception context used to write `NoneType: None` noise into the log.

MuMu's `vm_config.json` stores memory in **GB** (`"memory": "6"`), while LDPlayer's config stores **MB** (`4096`). Format MuMu values with `_format_mumu_memory()`.

## Batch scripts (关闭VBS.bat / 屏蔽MuMu模拟器更新.bat)

Both scripts are **GBK-encoded with `chcp 936`**. This is not stylistic:

- A UTF-8 `.bat` run under `chcp 65001` is mis-parsed by `cmd.exe` — multi-byte characters get split and whole lines (including real `if` commands, not just comments) get executed as bogus commands. Measured on this project: `关闭VBS.bat` as UTF-8 produced **8** such lines; the same file as GBK produced **0**.
- If you edit these files, **write them back as GBK with CRLF**. An editor that silently saves UTF-8 will reintroduce the bug. Verify with:

```powershell
python -c "from pathlib import Path; Path(r'关闭VBS.bat').read_bytes().decode('gbk')"
```

Two more `cmd` traps that bit us here:

- A `>` inside `rem` or `echo` still starts a redirection (`rem see a -> b` errors out). Keep `>`/`<`/`|` out of comment and echo text, or escape them with `^`.
- `echo %VAR%` where `VAR` is `Off` runs the **ECHO OFF** command and writes a 0-byte file. Use `echo(%VAR%` whenever you echo a variable that could hold a command keyword.

`关闭VBS.bat` saves the pre-change DeviceGuard/LsaCfgFlags/hypervisorlaunchtype values to `VBS状态备份/` next to the script and restores from that backup, so "恢复" reproduces the original state instead of imposing new values.

## Power commands (关机 / 重启)

`_force_shutdown_windows` is the only place that may shut the machine down. Two rules learned the hard way:

- **Never cancel the shutdown because closing emulators failed.** `graceful_kill_async` wraps the whole close sequence in one `try`, so an exception there used to jump straight to `except` and call `on_done` — silently skipping `if do_shutdown: _do_shutdown_countdown(...)`. The point of a scheduled shutdown is that the machine powers off; the `except` path must still attempt it (it does now). Keep it that way if you restructure that function.
- **Report the truth.** `_force_shutdown_windows` now checks each method's return code / API result and returns whether *any* method was accepted. Do not reintroduce an unconditional `return True`; it makes the UI claim "关机命令已执行" when nothing happened. It still tries all four methods even after one succeeds (redundancy was the original intent).

`do_shutdown` / `should_restart` come from the `关闭后关机` and `改为重启` checkboxes (persisted as `shutdown_always` / `restart_always`). **`should_restart` has no effect unless `do_shutdown` is also true.** The 测试 button honours those checkboxes and says so in its toast, because a user with `关闭后关机` unchecked will otherwise conclude the test is broken.

Also note the timing expectation: clicking 测试 waits 5 s, then *starts* the graceful-close sequence (which can legitimately take ~1–3 minutes of polling with `GRACEFUL_TIMEOUT` / `GRACEFUL_TIMEOUT_2` / `ADB_SHUTDOWN_WAIT` / `POST_FORCE_WAIT`), and only then runs a further `SHUTDOWN_CANCEL_WAIT` countdown before the power call. "5 秒后关机" was never what the code did.

## Tests

All test scripts live in `tests\`. They load the sources from the project root, so run them from anywhere.

- `tests\_ui_smoke.py` — headless structural test of the GUI (wheel math, log flushing, widget contracts, tab switching, instance list, dialogs, toast reuse, the real `_on_close` path). Stubs `_lazy_init` so it never probes for emulators or restores snapshots, and points the log at a temp file.
- `tests\_battest.py` — extracts the backup/restore subroutines out of `关闭VBS.bat` verbatim and exercises them against a scratch `HKCU` key. Never touches DeviceGuard or the real BCD.
- `tests\_shutdown_flow_test.py` — verifies the shutdown **control flow** with `_force_shutdown_windows`, `subprocess`, `user32`, `advapi32` and `_do_shutdown_countdown` all replaced by recorders. It cannot power off the machine; run it freely. Pass a path to test a different revision, e.g. `tests\_shutdown_flow_test.py _old_version.pyw`, which is how the "exception cancels the shutdown" regression was confirmed.
- `tests\_restore_snap_test.py` — restore_snapshot fault-tolerance matrix (cross-engine-version dirs, LDPlayer-less machines, empty/missing snapshots), fully sandboxed in a temp dir.
- `tests\_test_mumu_verify.py` — MuMu verify + watchdog suite. Sections [1]-[3]/[5] are safe; section [4] really boots MuMu instance 3 and shuts it down again (needs the emulator installed); [6]-[10] exercise the watchdog with stubs (debounce, stuck-boot force-restart, backoff, MuMuNxMain-level recovery).

```powershell
.venv\Scripts\python.exe -m py_compile 模拟器管理工具.pyw ld_instance_manager.py
.venv\Scripts\python.exe tests\_ui_smoke.py
.venv\Scripts\python.exe tests\_battest.py
.venv\Scripts\python.exe tests\_shutdown_flow_test.py
.venv\Scripts\python.exe tests\_restore_snap_test.py
.venv\Scripts\python.exe tests\_test_mumu_verify.py
```

## Threading contract

- Every Tk touch — widget methods and `tk.Variable` reads/writes — must happen on the main thread. Workers post back with `root.after(0, ...)`.
- Never read a `tk.Variable` from a worker. The launch interval is mirrored into `self._launch_interval_cache`; workers call `self._read_launch_interval()`.
- `_toast` may be called from any thread — it re-posts itself to the main thread.
- `auto_detect_paths()` / `auto_detect_mumu()` walk every drive and shell out to PowerShell/WMIC. Never call them from the main thread; that is what used to freeze the UI for tens of seconds.
- `_flush_log()` writes only the not-yet-flushed part of the buffer. Changing it back to "write the whole buffer" reintroduces the periodic freeze that gets worse the longer the app runs.

