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

## Tests

- `_ui_smoke.py` — headless structural test of the GUI (wheel math, log flushing, widget contracts, tab switching, instance list, dialogs, toast reuse, the real `_on_close` path). Stubs `_lazy_init` so it never probes for emulators or restores snapshots, and points the log at a temp file.
- `_battest.py` — extracts the backup/restore subroutines out of `关闭VBS.bat` verbatim and exercises them against a scratch `HKCU` key. Never touches DeviceGuard or the real BCD.

```powershell
.venv\Scripts\python.exe -m py_compile 模拟器管理工具.pyw ld_instance_manager.py
.venv\Scripts\python.exe _ui_smoke.py
.venv\Scripts\python.exe _battest.py
```

## Threading contract

- Every Tk touch — widget methods and `tk.Variable` reads/writes — must happen on the main thread. Workers post back with `root.after(0, ...)`.
- Never read a `tk.Variable` from a worker. The launch interval is mirrored into `self._launch_interval_cache`; workers call `self._read_launch_interval()`.
- `_toast` may be called from any thread — it re-posts itself to the main thread.
- `auto_detect_paths()` / `auto_detect_mumu()` walk every drive and shell out to PowerShell/WMIC. Never call them from the main thread; that is what used to freeze the UI for tens of seconds.
- `_flush_log()` writes only the not-yet-flushed part of the buffer. Changing it back to "write the whole buffer" reintroduces the periodic freeze that gets worse the longer the app runs.

