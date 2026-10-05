#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
模拟器管理工具 v4.4.1
- 保留全部原有功能：定时任务、模拟器检测、一键关闭
- 新增优化：优雅关闭（WM_CLOSE → 超时 → 强制）、自动关机、配置备份
- 新增：雷电模拟器实例管理（自动探测路径、设置编辑、间隔启动、配置快照）
- 新增：环境检测模块（Hyper-V/VMP/VBS 检测 + 一键修复）
- 浅色工作台主题 — 蓝色主色调
"""

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
import winreg
from datetime import datetime, timedelta
from tkinter import filedialog, messagebox, ttk
from tkinter.font import Font

try:
    import psutil
except ImportError:
    psutil = None

from ld_instance_manager import (
    SNAPSHOT_DIR,
    apply_all_fixes,
    auto_detect_mumu,
    check_running_instances,
    find_emulator_from_shortcuts,
    get_emulator_environment_report,
    get_instance_summary,
    launch_instance,
    list_snapshots,
    load_tool_config,
    restore_snapshot,
    save_snapshot,
    save_tool_config,
    scan_instances,
    scan_mumu_instances,
    shutdown_mumu_instance,
    staggered_launch,
    write_instance_config,
)

# ============================================================
# Windows API 常量 & 辅助
# ============================================================
WM_CLOSE = 0x0010

# -------------------- 日志 --------------------
import traceback as _traceback
from collections import deque as _deque
from pathlib import Path as _Path

import socket as _socket
try:
    _HOST_TAG = (_socket.gethostname() or "").strip() or "未知设备"
except Exception:
    _HOST_TAG = "未知设备"

LOG_BUFFER_MAX = 2000          # 日志面板最多保留的行数
LOG_FILE_MAX_BYTES = 1_048_576  # 超过 1MB 截断，保留后半段

_LOG_FILE = None
_LOG_PENDING = []                        # 已记录但尚未落盘的部分
_LOG_BUFFER = _deque(maxlen=LOG_BUFFER_MAX)  # 供日志面板显示，有界，防止无限增长
_LOG_TOTAL = 0                           # 历史累计条数（单调递增），面板据此算增量
_LOG_BUFFER_LOCK = threading.Lock()


def _get_log_path():
    global _LOG_FILE
    if _LOG_FILE:
        return _LOG_FILE
    try:
        if getattr(sys, 'frozen', False):
            _LOG_FILE = _Path(sys.executable).parent / f"模拟器管理工具_运行日志_{_HOST_TAG}.txt"
        else:
            _LOG_FILE = _Path(__file__).parent / f"模拟器管理工具_运行日志_{_HOST_TAG}.txt"
    except Exception:
        _LOG_FILE = _Path(f"模拟器管理工具_运行日志_{_HOST_TAG}.txt")
    return _LOG_FILE


def _log_append(entry):
    """线程安全追加一条日志：一份等待落盘，一份留给界面显示"""
    global _LOG_TOTAL
    with _LOG_BUFFER_LOCK:
        _LOG_PENDING.append(entry)
        _LOG_BUFFER.append(entry)
        _LOG_TOTAL += 1


def _log_error(context, exc_info=None):
    """记录错误"""
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if exc_info is None:
            exc_info = _traceback.format_exc()
            if not exc_info or exc_info.strip() == "NoneType: None":
                exc_info = ""  # 无异常时不要垃圾
        elif isinstance(exc_info, BaseException):
            exc_info = f"{type(exc_info).__name__}: {exc_info}"
        if exc_info:
            _log_append(f"[{ts}][{_HOST_TAG}] [{context}]\n{exc_info}\n---\n")
        else:
            _log_append(f"[{ts}][{_HOST_TAG}] [{context}]\n")
    except Exception:
        pass


def _log_info(msg):
    """记录一般信息"""
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _log_append(f"[{ts}][{_HOST_TAG}] {msg}\n")
    except Exception:
        pass


def _flush_log():
    """把尚未落盘的日志追加写入文件，并控制文件大小。

    只写新增部分。旧实现每次都把整个缓冲重新追加一遍且从不清理缓冲，
    于是主线程每 50 秒要写一次越来越长的文件，运行越久卡顿越明显。
    """
    with _LOG_BUFFER_LOCK:
        if not _LOG_PENDING:
            return
        count = len(_LOG_PENDING)
        content = "".join(_LOG_PENDING)
    try:
        log_path = _get_log_path()
        # 仅在文件不存在或为空时写入 header
        need_header = (not log_path.is_file()) or log_path.stat().st_size == 0
        header = f"\n模拟器管理工具 v4.4.1 运行日志（设备: {_HOST_TAG}）\n{'=' * 50}\n" if need_header else ""
        with log_path.open("a", encoding="utf-8") as f:
            f.write(header + content)
        # 超过 1MB 时截断，保留最后 500KB
        if log_path.is_file() and log_path.stat().st_size > LOG_FILE_MAX_BYTES:
            old = log_path.read_text(encoding="utf-8", errors="replace")
            log_path.write_text(old[-LOG_FILE_MAX_BYTES // 2:], encoding="utf-8")
    except Exception:
        return  # 写失败则保留待写内容，下次再试
    # 只移除确实写成功的部分：写入期间可能又有新日志进来
    with _LOG_BUFFER_LOCK:
        del _LOG_PENDING[:count]

# -------------------- 关机常量 --------------------

# ExitWindowsEx / InitiateShutdown 常量
EWX_SHUTDOWN   = 0x00000001
EWX_REBOOT     = 0x00000002
EWX_FORCE      = 0x00000004
EWX_POWEROFF   = 0x00000008

SHUTDOWN_FORCE_OTHERS = 0x00000001
SHUTDOWN_FORCE_SELF   = 0x00000002
SHUTDOWN_RESTART      = 0x00000004
SHUTDOWN_POWEROFF     = 0x00000008

# 特权常量
SE_SHUTDOWN_NAME = "SeShutdownPrivilege"
TOKEN_ADJUST_PRIVILEGES = 0x0020
TOKEN_QUERY = 0x0008
SE_PRIVILEGE_ENABLED = 0x00000002

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
advapi32 = ctypes.windll.advapi32
ntdll = ctypes.windll.ntdll

WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

# P0-4 修复: 绑定关键 API 签名，避免 64 位下指针被截断为 32 位
try:
    user32.SendMessageTimeoutW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint),
    ]
    user32.SendMessageTimeoutW.restype = ctypes.c_void_p
    user32.SendMessageW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p,
    ]
    user32.SendMessageW.restype = ctypes.c_void_p
    user32.EnumWindows.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.EnumWindows.restype = ctypes.c_bool
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)]
    user32.GetWindowThreadProcessId.restype = ctypes.c_uint
    user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    user32.IsWindowVisible.restype = ctypes.c_bool
except Exception:
    pass

SMTO_ABORTIFHUNG = 0x0002  # 目标窗口挂起时立即返回，不永久阻塞


def _send_wm_close_safe(hwnd, timeout_ms=3000):
    """带超时地发送 WM_CLOSE（P0-4: SendMessageW 遇到挂起窗口会永久阻塞定时线程）"""
    try:
        result = ctypes.c_uint()
        user32.SendMessageTimeoutW(
            hwnd, WM_CLOSE, 0, 0, SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result)
        )
    except Exception:
        try:
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", ctypes.c_ulong), ("HighPart", ctypes.c_long)]


class TOKEN_PRIVILEGES(ctypes.Structure):
    _fields_ = [
        ("PrivilegeCount", ctypes.c_ulong),
        ("Luid", LUID),
        ("Attributes", ctypes.c_ulong),
    ]


def _enable_shutdown_privilege():
    """获取关机特权（SeShutdownPrivilege）— 调用关机 API 前必须拥有"""
    try:
        h_token = ctypes.c_void_p()
        # 打开当前进程的访问令牌
        ok = advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(),
            TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY,
            ctypes.byref(h_token)
        )
        if not ok:
            return False

        luid = LUID()
        ok = advapi32.LookupPrivilegeValueW(None, SE_SHUTDOWN_NAME, ctypes.byref(luid))
        if not ok:
            kernel32.CloseHandle(h_token)
            return False

        tp = TOKEN_PRIVILEGES()
        tp.PrivilegeCount = 1
        tp.Luid = luid
        tp.Attributes = SE_PRIVILEGE_ENABLED

        # 之前不看返回值：权限没拿到也当成功，后面 API 失败就完全没有线索
        if not advapi32.AdjustTokenPrivileges(h_token, False, ctypes.byref(tp), 0, None, None):
            _log_error(f"启用 SeShutdownPrivilege 失败 (GetLastError={ctypes.get_last_error()})")
            kernel32.CloseHandle(h_token)
            return False
        kernel32.CloseHandle(h_token)
        return True
    except Exception:
        return False


def _force_shutdown_windows(should_restart):
    """
    多级强制关机/重启 — 确保真正关机，不被任何软件拦截，不进入休眠/睡眠

    会依次尝试所有方法（不因为某一个成功就跳过后面的），最后返回"是否有方法
    确认成功"。原实现无视各方法的返回码，走到最后无条件 return True，
    于是四个方法全失败时界面照样显示"关机命令已执行"，用户根本无从判断。

    注意：真关机成功时本进程通常先被系统结束，所以这个返回值只能算尽力判断；
    但只要所有方法都明确失败，就必须返回 False。
    """
    # 先获取关机特权
    _enable_shutdown_privilege()

    ok = False

    # ----- 方法1: shutdown.exe /f -----
    flag = '/r' if should_restart else '/s'
    try:
        r = subprocess.run(
            ['shutdown', flag, '/t', '0', '/f'],
            capture_output=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        if r.returncode == 0:
            ok = True
    except Exception as _e:
        pass

    # ----- 方法2: ExitWindowsEx API (EWX_FORCE) -----
    # EWX_FORCE | EWX_SHUTDOWN | EWX_POWEROFF = 0x0D
    # EWX_FORCE | EWX_REBOOT = 0x06
    try:
        if should_restart:
            flags = EWX_REBOOT | EWX_FORCE
        else:
            flags = EWX_SHUTDOWN | EWX_FORCE | EWX_POWEROFF
        if user32.ExitWindowsEx(flags, 0):
            ok = True
    except Exception as _e:
        pass

    # ----- 方法3: InitiateShutdown API (Windows Vista+) -----
    # 更底层，能绕过更多拦截
    try:
        if should_restart:
            dw_flags = SHUTDOWN_FORCE_OTHERS | SHUTDOWN_FORCE_SELF | SHUTDOWN_RESTART
        else:
            dw_flags = SHUTDOWN_FORCE_OTHERS | SHUTDOWN_FORCE_SELF | SHUTDOWN_POWEROFF
        if advapi32.InitiateShutdownW(None, None, 0, dw_flags, 0):
            ok = True
    except Exception as _e:
        pass

    # ----- 方法4: wmic os call -----
    try:
        if should_restart:
            # wmic os call reboot 无效，回退到 shutdown /r
            r = subprocess.run(
                ['shutdown', '/r', '/t', '0', '/f'],
                capture_output=True, timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW
            )
        else:
            r = subprocess.run(
                ['wmic', 'os', 'where', 'Primary=True', 'call', 'Shutdown'],
                capture_output=True, timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW
            )
        if r.returncode == 0:
            ok = True
    except Exception as _e:
        pass

    if ok:
        # 命令已被接受，给系统一点时间真正开始关机流程
        time.sleep(3)
    return ok


def get_process_windows(pid):
    """获取指定 PID 关联的所有可见顶层窗口句柄"""
    hwnds = []
    @WNDENUMPROC
    def callback(hwnd, _):
        w_pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(w_pid))
        if w_pid.value == pid and user32.IsWindowVisible(hwnd):
            hwnds.append(hwnd)
        return True
    user32.EnumWindows(callback, 0)
    return hwnds


# ============================================================
# 图标
# ============================================================

def _get_icon_path():
    """从 exe 同级目录加载图标，找不到则返回 None"""
    try:
        if getattr(sys, 'frozen', False):
            _dir = os.path.dirname(os.path.abspath(sys.executable))
        else:
            _dir = os.path.dirname(os.path.abspath(__file__))
        ico = os.path.join(_dir, "app_icon.ico")
        if os.path.isfile(ico):
            return ico
    except Exception as _e:
        pass
    return None


# ============================================================
# 配色方案 — Windows 11 浅色（Fluent Light）
# ============================================================
BG          = "#F3F3F3"   # 窗口底色
CARD        = "#FFFFFF"   # 卡片 / 面板
CARD_TOP    = "#FFFFFF"   # 顶部栏
CARD_SUBTLE = "#FAFAFA"   # 次级表面（分组头、列表行）
BG_LIGHT    = "#F7F7F7"   # 输入框 / 次级填充
INPUT_BG    = "#FFFFFF"   # 输入框内部
TEXT_AREA   = "#FAFAFA"   # 日志 / 详情文本区
SEGMENT_BG  = "#EDEDED"   # 分段控件槽底

TEXT        = "#1A1A1A"   # 主文字
TEXT_SUB    = "#616161"   # 次要文字
TEXT_LIGHT  = "#8A8A8A"   # 弱化文字（同时用作幽灵按钮）
BORDER      = "#E0E0E0"   # 边框 / 分隔线
BORDER_LIT  = "#C8C8C8"   # 高亮边框

PRIMARY       = "#0067C0"   # 主色（Windows 11 accent blue）
PRIMARY_HOVER = "#1A7BD1"
PRIMARY_PRESS = "#005BA1"
PRIMARY_DIM   = "#4A90D9"
ACCENT        = "#0F7B8A"   # 青绿（MuMu / 路径分组）
ACCENT_DIM    = "#0B5F6B"
GREEN         = "#0F7B0F"   # 成功
GREEN_DIM     = "#0A5C0A"
RED           = "#C42B1C"   # 危险
RED_DIM       = "#9E2214"
YELLOW        = "#9D5D00"   # 警告

WHITE       = "#FFFFFF"
SURFACE_ALT = "#F0F0F0"   # 中性按钮悬停

# toast 通知
TOAST_BG       = WHITE
TOAST_TITLE_BG = BG_LIGHT
TOAST_FG       = TEXT
TOAST_SUB_FG   = TEXT_SUB

# 兼容旧变量名
SLATE        = WHITE       # 中性按钮 → 白底描边
SLATE_DARK   = SURFACE_ALT
ORANGE_LIGHT = SLATE
ORANGE_DARK  = SLATE_DARK
MI_ORANGE    = PRIMARY
MI_ORANGE_LT = SLATE
MI_ORANGE_DK = SLATE_DARK

# 悬停色：浅色主题下加深而非提亮
HOVER_COLORS = {
    PRIMARY:     PRIMARY_HOVER,
    PRIMARY_DIM: "#6EA6DC",
    ACCENT:      "#128F9F",
    ACCENT_DIM:  "#0E93A5",
    GREEN:       "#148C14",
    GREEN_DIM:   "#0D700D",
    RED:         "#D63A29",
    RED_DIM:     "#B73325",
    YELLOW:      "#B86E00",
    SLATE:       SURFACE_ALT,
    SLATE_DARK:  SURFACE_ALT,
    TEXT_LIGHT:  SURFACE_ALT,
}


# ============================================================
# 进程检测 — 完全保留原有逻辑（雷电 + MuMu）
# ============================================================

LD_PROCESS_KEYWORDS = [
    "dnplayer", "dnmultiplayerex", "dnmultiplayer",
    "dnconsole", "dnmemu", "雷电模拟器", "leidian",
    "ldnews", "ldbox", "ldplayer"
]

MUMU_PROCESS_KEYWORDS = [
    "memevey", "mumuplayer", "mumuvmmgr", "mumugame",
    "nemuplayer", "nemu", "nemuservice", "mumu",
    "nemuheadless", "nemumultiplayer",
    "mumuemu", "mumuservice", "mumumanager",
    "mumu12", "mumu6",
]

IGNORED_PROCESS_KEYWORDS = [
    "mumuremote",
]


def scan_emulators_in_background(callback):
    """在后台线程中扫描模拟器，完成后通过 callback 传回结果"""
    def _scan():
        try:
            procs = _do_scan()
        except Exception:
            procs = []
        # P1 修复: 关闭窗口后主循环已退出，root.after 会抛 RuntimeError；
        # 回调失败要吞掉，不能让扫描线程带 traceback 暴死
        try:
            callback(procs)
        except RuntimeError:
            pass
    threading.Thread(target=_scan, daemon=True).start()


def _do_scan():
    """实际执行扫描（可能阻塞）"""
    if psutil is not None:
        return _scan_psutil()
    procs = _scan_wmic()
    if procs:
        return procs
    return _scan_tasklist()


def _scan_psutil():
    processes = []
    for proc in psutil.process_iter(['pid', 'name', 'exe', 'cmdline']):
        try:
            pinfo = proc.info
            name = (pinfo['name'] or '').lower()
            exe = (pinfo['exe'] or '').lower()
            cmdline = ' '.join([str(a).lower() for a in (pinfo['cmdline'] or [])])
            combined = f"{name} {exe} {cmdline}"

            if any(kw in combined for kw in IGNORED_PROCESS_KEYWORDS):
                continue

            matched_type = None
            for kw in LD_PROCESS_KEYWORDS:
                if kw in combined:
                    matched_type = 'ld'
                    break
            if matched_type is None:
                for kw in MUMU_PROCESS_KEYWORDS:
                    if kw in combined:
                        matched_type = 'mumu'
                        break

            if matched_type:
                processes.append({
                    'pid': pinfo['pid'],
                    'name': pinfo['name'] or 'Unknown',
                    'type': matched_type,
                })
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return processes


def _scan_wmic():
    processes = []
    try:
        result = subprocess.run(
            ['wmic', 'process', 'get', 'ProcessId,Name,ExecutablePath', '/format:csv'],
            capture_output=True, text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW
        )
        for line in result.stdout.strip().split('\n')[1:]:
            if not line.strip():
                continue
            parts = line.split(',')
            if len(parts) >= 3:
                # WMIC CSV 列顺序（字母序）: Node, ExecutablePath, Name, ProcessId
                name = parts[-2].lower()
                exe = parts[-3].lower() if len(parts) >= 4 else name
                pid_str = parts[-1].strip()
                combined = f"{name} {exe}"

                if any(kw in combined for kw in IGNORED_PROCESS_KEYWORDS):
                    continue

                matched_type = None
                for kw in LD_PROCESS_KEYWORDS:
                    if kw in combined:
                        matched_type = 'ld'
                        break
                if matched_type is None:
                    for kw in MUMU_PROCESS_KEYWORDS:
                        if kw in combined:
                            matched_type = 'mumu'
                            break

                if matched_type and pid_str.isdigit():
                    processes.append({
                        'pid': int(pid_str),
                        'name': name,
                        'type': matched_type,
                    })
    except Exception as _e:
        pass
    return processes


def _scan_tasklist():
    """使用 tasklist 扫描（WMIC 不可用时的备选方案）"""
    processes = []
    try:
        # tasklist 输出是系统 GBK：按字节取回再容错解码，
        # text=True 会在解码线程里炸 UnicodeDecodeError 并让 stdout 变 None
        result = subprocess.run(
            ['tasklist', '/FO', 'CSV', '/NH'],
            capture_output=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        stdout = (result.stdout or b"").decode("utf-8", errors="replace")
        for line in stdout.strip().split('\n'):
            if not line.strip():
                continue
            parts = line.split(',')
            if len(parts) >= 2:
                name = parts[0].strip('"').lower()
                pid_str = parts[1].strip('"') if len(parts) >= 2 else ''
                combined = name

                if any(kw in combined for kw in IGNORED_PROCESS_KEYWORDS):
                    continue

                matched_type = None
                for kw in LD_PROCESS_KEYWORDS:
                    if kw in combined:
                        matched_type = 'ld'
                        break
                if matched_type is None:
                    for kw in MUMU_PROCESS_KEYWORDS:
                        if kw in combined:
                            matched_type = 'mumu'
                            break

                if matched_type and pid_str.isdigit():
                    processes.append({
                        'pid': int(pid_str),
                        'name': name,
                        'type': matched_type,
                    })
    except Exception as _e:
        pass
    return processes


# ============================================================
# 优雅关闭引擎（替代原 kill_emulators_async / _kill_single_process）
# ============================================================

GRACEFUL_TIMEOUT = 90       # 优雅关闭等待最大秒数（一级）
GRACEFUL_TIMEOUT_2 = 40     # 二次等待秒数（dnconsole quit 后）
ADB_SHUTDOWN_WAIT = 15      # ADB 关机等待秒数
POST_FORCE_WAIT = 5         # 强制关闭后等待秒数
SHUTDOWN_CANCEL_WAIT = 5    # 关机前取消倒计时秒数
BACKUP_KEEP_COUNT = 20      # 备份保留最大份数


def _find_ldconsole(ld_path):
    """查找 LDPlayer 的命令行工具（新版叫 ldconsole.exe，旧版叫 dnconsole.exe）"""
    if not ld_path:
        return None
    for name in ['ldconsole.exe', 'dnconsole.exe']:
        fp = os.path.join(ld_path, name)
        if os.path.isfile(fp):
            return fp
    return None


def find_ldplayer_install_path(procs):
    """尝试找到雷电模拟器安装路径（用于 dnconsole quitall）"""
    candidates = [
        os.path.expandvars(r'%ProgramFiles%\LDPlayer\LDPlayer9'),
        os.path.expandvars(r'%ProgramFiles(x86)%\LDPlayer\LDPlayer9'),
        os.path.expandvars(r'%ProgramFiles%\LDPlayer\LDPlayer8'),
        os.path.expandvars(r'%ProgramFiles(x86)%\LDPlayer\LDPlayer8'),
        r'C:\LDPlayer\LDPlayer9', r'C:\LDPlayer\LDPlayer8',
        r'D:\LDPlayer\LDPlayer9', r'D:\LDPlayer\LDPlayer8',
    ]
    # 先从运行中的进程获取真实路径
    for proc in procs:
        if proc.get('name', '').lower() in ('ldplayer.exe', 'dnplayer.exe'):
            try:
                r = subprocess.run(
                    ['wmic', 'process', 'where', f'ProcessId={proc["pid"]}', 'get', 'ExecutablePath'],
                    capture_output=True, text=True, timeout=5,
                    creationflags=subprocess.CREATE_NO_WINDOW
                )
                for line in r.stdout.strip().split('\n'):
                    line = line.strip()
                    if line.lower().endswith(('ldplayer.exe', 'dnplayer.exe')) and os.path.exists(line):
                        return os.path.dirname(line)
            except Exception as _e:
                pass
    for path in candidates:
        if _find_ldconsole(path):
            return path
    return None


def find_vms_config_dir():
    """获取 LDPlayer VM 配置目录"""
    appdata = os.environ.get('APPDATA', '')
    if not appdata:
        return None
    for ver in ['LDPlayer9', 'LDPlayer8', 'LDPlayer']:
        d = os.path.join(appdata, 'LDPlayer', ver, 'vms')
        if os.path.exists(d):
            return d
    roaming = os.path.join(appdata, 'LDPlayer')
    if os.path.exists(roaming):
        for item in os.listdir(roaming):
            d = os.path.join(roaming, item, 'vms')
            if os.path.exists(d):
                return d
    return None


def _find_mumu_manager():
    """查找 MuMuManager.exe 路径（含自动检测的路径）"""
    candidates = [
        r'C:\Program Files\Netease\MuMuPlayer-12.0\shell\MuMuManager.exe',
        r'C:\Program Files\Netease\MuMuPlayer-12.0\MuMuManager.exe',
        r'C:\Program Files\MuMuPlayer-12.0\shell\MuMuManager.exe',
        r'C:\Program Files (x86)\Netease\MuMuPlayer-12.0\shell\MuMuManager.exe',
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    try:
        info = auto_detect_mumu()
        if info.get("manager_path"):
            return info["manager_path"]
    except Exception as _e:
        pass
    return None


def backup_config_files(backup_root, vms_dir=None):
    """备份雷电模拟器配置，返回 (备份目录路径, 消息)"""
    if not vms_dir:
        vms_dir = find_vms_config_dir()
    if not vms_dir or not os.path.exists(vms_dir):
        return None, "未找到雷电模拟器配置目录，跳过备份"
    timestamp = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    backup_dir = os.path.join(backup_root, f'雷电配置备份_{timestamp}')
    try:
        os.makedirs(backup_dir, exist_ok=True)
        # 直接复制整个配置目录（包含 .config 实例设置和 .cfg 等其他配置）
        count = 0
        for item in os.listdir(vms_dir):
            s = os.path.join(vms_dir, item)
            d = os.path.join(backup_dir, item)
            if os.path.isdir(s):
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copy2(s, d)
            count += 1
        return backup_dir, f"已备份 {count} 项配置到：{backup_dir}"
    except Exception as e:
        return None, f"备份失败：{str(e)}"


def graceful_kill_async(on_done, on_status=None, on_progress=None,
                         do_backup=False, do_shutdown=False, should_restart=False,
                         mumu_vms_dir=None, vms_config_dir=None, multiplayer_config_dir=None):
    """
    后台优雅关闭模拟器进程，替代原 kill_emulators_async
    
    Args:
        on_done: 完成后回调 fn(count, success, fail, failed_names, backup_msg, shutdown_executed)
        on_status: 状态更新回调 fn(text) （可选）
        on_progress: 进度回调 fn(current, total) （可选）
        do_backup: 是否备份配置
        do_shutdown: 是否关机/重启
        should_restart: True=重启 False=关机
        vms_config_dir: LDPlayer 实例配置目录（用户配置的路径，优先于自动检测）
        multiplayer_config_dir: 多开器配置目录
    """
    TOTAL = 60  # 总进度

    def _status(t):
        if on_status:
            try:
                on_status(t)
            except Exception as _e:
                pass

    def _progress(c, t=TOTAL):
        if on_progress:
            try:
                on_progress(c, t)
            except Exception as _e:
                pass

    def _work():
        start_ts = time.time()
        backup_msg = ""
        shutdown_executed = False

        try:
            # ---- 扫描 ----
            _status("正在扫描模拟器进程...")
            _progress(2)
            procs = _do_scan()
            count = len(procs)
            success = 0

            if not procs:
                _status("未检测到模拟器进程")
            else:
                _status(f"发现 {count} 个模拟器进程，准备安全关闭")
                _progress(5)

            # ---- 备份配置 ----
            if do_backup:
                _status("正在备份雷电模拟器配置...")
                _progress(8)
                backup_dir = os.path.join(_config_dir(), '备份')
                _, backup_msg = backup_config_files(backup_dir, vms_dir=vms_config_dir)
                _cleanup_old_backups(backup_dir)
                _status(backup_msg)

                # 也保存一份到快照目录，作为启动时的恢复点
                cfg_vms = vms_config_dir or find_vms_config_dir()
                if cfg_vms:
                    save_snapshot(cfg_vms, multiplayer_config_dir, SNAPSHOT_DIR, mumu_vms_dir=mumu_vms_dir)

            if not procs:
                _log_info("gka: 无进程, 直接走关机路径")
                elapsed = int(time.time() - start_ts)
                _progress(elapsed)
                if do_shutdown:
                    _log_info("gka: 开始关机倒计时...")
                    _do_shutdown_countdown(should_restart, _status, _progress, TOTAL, start_ts)
                    shutdown_executed = True
                    _log_info(f"gka: 关机倒计时结束, shutdown_executed={shutdown_executed}")
                _log_info("gka: 调用 on_done (count=0 success=0)")
                on_done(0, 0, 0, [], backup_msg, shutdown_executed)
                _log_info("gka: on_done 返回")
                return

            # ---- 阶段1：dnconsole quitall（LDPlayer 优雅关闭）----
            ld_path = find_ldplayer_install_path(procs)
            dnconsole_path = None
            if ld_path:
                dnconsole_path = _find_ldconsole(ld_path)
                if dnconsole_path and os.path.exists(dnconsole_path):
                    _status("通过 dnconsole quitall 优雅关闭 LDPlayer 实例...")
                    _progress(10)
                    try:
                        subprocess.run([dnconsole_path, 'quitall'], capture_output=True,
                                       text=True, timeout=15,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
                    except Exception as _e:
                        pass

            # ---- 阶段1b：MuMuManager（MuMu 优雅关闭）----
            has_mumu = any(p.get('type') == 'mumu' for p in procs)
            if has_mumu:
                # 搜索 MuMuManager.exe（含自动检测的路径）
                mumu_mgr = _find_mumu_manager()
                if not mumu_mgr:
                    # 从进程路径搜索
                    for proc in procs:
                        if proc.get('type') == 'mumu':
                            try:
                                r = subprocess.run(
                                    ['wmic', 'process', 'where', f'ProcessId={proc["pid"]}', 'get', 'ExecutablePath'],
                                    capture_output=True, text=True, timeout=5,
                                    creationflags=subprocess.CREATE_NO_WINDOW
                                )
                                for line in r.stdout.strip().split('\n'):
                                    line = line.strip()
                                    if 'MuMuManager' in line and os.path.isfile(line):
                                        mumu_mgr = line
                                        break
                            except Exception as _e:
                                pass
                if mumu_mgr:
                    _status("通过 MuMuManager 优雅关闭 MuMu 模拟器...")
                    try:
                        # 注意语法是 MuMuManager 的 control 子命令；
                        # 旧代码写的 'shutdown -n all' 是 LdConsole 语法，MuMu 根本不认，
                        # 导致 MuMu 实例从来没被优雅关闭过，全靠后续阶段强杀
                        # （强杀正是 MuMu 管理器状态错乱/识别不到实例的诱因）。
                        subprocess.run([mumu_mgr, 'control', '--vmindex', 'all', 'shutdown'],
                                       capture_output=True, text=True,
                                       encoding="utf-8", errors="replace",
                                       timeout=15,
                                       cwd=os.path.dirname(mumu_mgr),
                                       creationflags=subprocess.CREATE_NO_WINDOW)
                    except Exception as _e:
                        pass

            # ---- 等待阶段1完成（60秒）----
            _status("等待实例保存数据并退出...")
            deadline = time.time() + GRACEFUL_TIMEOUT
            while time.time() < deadline:
                remaining = _do_scan()
                exited_count = count - len(remaining)
                if not remaining:
                    _status(f"所有进程已安全关闭 ({count}/{count}) ✓")
                    success = count
                    break
                elapsed = int(time.time() - start_ts)
                _progress(min(elapsed + 5, 40))
                still = ', '.join(f"{p['name']}({p['pid']})" for p in remaining[:3])
                if len(remaining) > 3:
                    still += f"... 共{len(remaining)}个"
                _status(f"等待退出 ({exited_count}/{count})  剩余: {still}")
                time.sleep(1)
            else:
                _status(f"阶段1完成，剩余 {len(remaining)} 个进程，进入阶段2")

            # ---- 阶段2：逐个 dnconsole quit --index N（针对每个剩余实例）----
            remaining = _do_scan()
            if remaining and dnconsole_path and os.path.exists(dnconsole_path):
                _status("逐个发送 quit 指令到剩余实例...")
                _progress(42)
                for proc in remaining:
                    # 尝试从进程命令行提取实例名
                    try:
                        r = subprocess.run(
                            ['wmic', 'process', 'where', f'ProcessId={proc["pid"]}',
                             'get', 'CommandLine', '/format:csv'],
                            capture_output=True, text=True, timeout=5,
                            creationflags=subprocess.CREATE_NO_WINDOW
                        )
                        for line in r.stdout.splitlines():
                            if 'leidian' in line.lower() or 'dnplayer' in line.lower():
                                parts = line.split(',')
                                cmdline = parts[-1].lower() if len(parts) > 1 else ''
                                # 提取 --name 或 --index 参数
                                for marker in ['--name ', '--index ']:
                                    if marker in cmdline:
                                        val = cmdline.split(marker)[1].split()[0] if marker in cmdline else ''
                                        if val:
                                            idx = val
                                            subprocess.run(
                                                [dnconsole_path, 'quit', '--index', idx],
                                                capture_output=True, timeout=8,
                                                creationflags=subprocess.CREATE_NO_WINDOW
                                            )
                                            break
                    except Exception as _e:
                        pass

                # 等待第二阶段完成（40秒）
                _status("等待实例响应 quit 指令...")
                deadline2 = time.time() + GRACEFUL_TIMEOUT_2
                while time.time() < deadline2:
                    remaining = _do_scan()
                    exited = count - len(remaining)
                    if not remaining:
                        _status(f"所有进程已关闭 ({count}/{count}) ✓")
                        success = count
                        break
                    _progress(min(42 + int(time.time() - start_ts), 65))
                    _status(f"等待响应 ({exited}/{count})...")
                    time.sleep(1)
                else:
                    remaining = _do_scan()
                    _status(f"阶段2完成，剩余 {len(remaining)} 个进程")

            # ---- 阶段3：ADB 关机（让 Android 系统安全停止）----
            remaining = _do_scan()
            if remaining and dnconsole_path and os.path.exists(dnconsole_path):
                _status("通过 ADB 发送关机指令到 Android 系统...")
                _progress(65)
                # 获取实际运行中的实例名称列表
                running_names = []
                try:
                    r_list = subprocess.run(
                        [dnconsole_path, 'runninglist'],
                        capture_output=True, text=True, timeout=10,
                        creationflags=subprocess.CREATE_NO_WINDOW
                    )
                    if r_list.returncode == 0:
                        for line in r_list.stdout.strip().splitlines():
                            line = line.strip()
                            if line.startswith('leidian'):
                                running_names.append(line)
                except Exception as _e:
                    pass
                for inst_name in running_names:
                    try:
                        r = subprocess.run(
                            [dnconsole_path, 'adb', '--name', inst_name,
                             '--command', 'shell reboot -p'],
                            capture_output=True, text=True, timeout=10,
                            creationflags=subprocess.CREATE_NO_WINDOW
                        )
                    except Exception as _e:
                        pass
                _status(f"等待 ADB 关机生效（{ADB_SHUTDOWN_WAIT} 秒）...")
                for _ in range(ADB_SHUTDOWN_WAIT):
                    remaining = _do_scan()
                    if not remaining:
                        success = count
                        break
                    time.sleep(1)

            # ---- 阶段4：最后手段 — 非强制 taskkill（不带 /F）----
            remaining = _do_scan()
            if remaining:
                _status(f"发送关闭信号到 {len(remaining)} 个剩余进程...")
                _progress(80)
                for proc in remaining:
                    # 先发 WM_CLOSE（带超时，防止挂起窗口阻塞整个关闭流程）
                    hwnds = get_process_windows(proc['pid'])
                    for hw in hwnds:
                        _send_wm_close_safe(hw)
                    # 再发 taskkill（不带 /F，相当于再发一次 WM_CLOSE）
                    try:
                        subprocess.run(['taskkill', '/PID', str(proc['pid'])],
                                       capture_output=True, timeout=5,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
                    except Exception as _e:
                        pass

                # 等待进程响应
                _status("等待进程响应关闭信号...")
                for _ in range(20):
                    remaining = _do_scan()
                    if not remaining:
                        success = count
                        break
                    time.sleep(1)
                else:
                    remaining = _do_scan()
                    _status(f"仍有 {len(remaining)} 个进程未响应")

            # ---- 阶段5：最终强制关闭（仅清理僵尸进程）----
            remaining = _do_scan()
            if remaining:
                # 检查是否只剩僵死的 adb/exe 辅助进程，不是模拟器核心进程
                core_remaining = [p for p in remaining if 'adb' not in p['name'].lower()
                                 and 'dnconsole' not in p['name'].lower()]
                if core_remaining:
                    _status(f"⚠ 强制关闭 {len(core_remaining)} 个顽固进程（可能丢失数据）...")
                    _progress(88)
                    for proc in core_remaining:
                        try:
                            subprocess.run(['taskkill', '/F', '/PID', str(proc['pid'])],
                                           capture_output=True, timeout=8,
                                           creationflags=subprocess.CREATE_NO_WINDOW)
                            success += 1
                        except Exception as _e:
                            pass
                # 辅助进程也清理
                for proc in remaining:
                    if 'adb' in proc['name'].lower() or 'dnconsole' in proc['name'].lower():
                        try:
                            subprocess.run(['taskkill', '/F', '/PID', str(proc['pid'])],
                                           capture_output=True, timeout=5,
                                           creationflags=subprocess.CREATE_NO_WINDOW)
                            success += 1
                        except Exception as _e:
                            pass
            else:
                if success == 0:
                    success = count

            # ---- 等待清理 ----
            _status("等待系统清理完成...")
            for _ in range(POST_FORCE_WAIT):
                time.sleep(1)
                _progress(min(int(time.time() - start_ts) + 2, TOTAL - 8))

            # ---- 关机/重启 ----
            if do_shutdown:
                _do_shutdown_countdown(should_restart, _status, _progress, TOTAL, start_ts)
                shutdown_executed = True
            else:
                elapsed = int(time.time() - start_ts)
                _progress(elapsed)
                _status(f"操作完成 — 已关闭 {success}/{count} 个进程")

            failed_count = count - success
            failed_names = []
            if failed_count > 0:
                final = _do_scan()
                failed_names = [f"{p['name']}(PID:{p['pid']})" for p in final]
            try:
                on_done(count, success, failed_count, failed_names, backup_msg, shutdown_executed)
            except Exception as cb_err:
                _log_error(f"graceful_kill_async on_done 回调异常: {cb_err}")

        except Exception as e:
            _status(f"出错：{str(e)}")
            _log_error(f"gka: 关闭阶段异常: {e}")
            # 关闭阶段出错也必须继续执行关机/重启：定时关机的目的就是到点断电，
            # 不能因为某个实例关不掉，就让机器整晚开着。
            # 原实现这里直接去调 on_done，等于静默取消了关机。
            if do_shutdown and not shutdown_executed:
                _log_info("gka: 关闭阶段出错，仍继续执行关机路径")
                try:
                    _do_shutdown_countdown(should_restart, _status, _progress, TOTAL, start_ts)
                    shutdown_executed = True
                except Exception as _e2:
                    _log_error(f"gka: 异常路径下关机仍失败: {_e2}")
            try:
                on_done(0, 0, 1, [str(e)], backup_msg, shutdown_executed)
            except Exception as _e:
                pass

    threading.Thread(target=_work, daemon=True).start()


def _cleanup_old_backups(backup_root, keep_count=BACKUP_KEEP_COUNT):
    """清理超出保留数量的旧备份目录，只保留最新的 keep_count 个"""
    if not os.path.isdir(backup_root):
        return
    try:
        entries = []
        for name in os.listdir(backup_root):
            d = os.path.join(backup_root, name)
            if os.path.isdir(d) and name.startswith("雷电配置备份_"):
                entries.append((d, name))
        if len(entries) > keep_count:
            # 按时间排序（名称含时间戳），删除最旧的
            entries.sort(key=lambda x: x[1])
            for d, _ in entries[:-keep_count]:
                shutil.rmtree(d, ignore_errors=True)
    except Exception as _e:
        pass


def _do_shutdown_countdown(should_restart, _status, _progress, TOTAL, start_ts):
    """关机倒计时并执行 — 使用多级强制关机确保不被拦截"""
    action = '重启' if should_restart else '关机'
    _log_info(f"关机倒计时开始：{action}，{SHUTDOWN_CANCEL_WAIT} 秒后执行")
    for i in range(SHUTDOWN_CANCEL_WAIT, 0, -1):
        _status(f"即将{action} ({i} 秒后可取消)")
        _progress(TOTAL - i + 1, TOTAL)
        time.sleep(1)
    _status(f"正在{action}...")
    _progress(TOTAL, TOTAL)
    # 使用多级强制关机
    ok = _force_shutdown_windows(should_restart)
    _log_info(f"关机方法执行完毕：{action} ok={ok}")
    if ok:
        # 关机命令已发出，等待系统执行
        _status(f"{action}命令已执行")
    else:
        _log_error(f"关机失败：四种方法都未成功，请手动{action}")
        _status(f"❌ 所有关机方法均失败，请手动{action}")
        _progress(0, TOTAL)


# ============================================================
# 开机自启动管理（保留原样）
# ============================================================

REG_KEY_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run"
REG_ENTRY_NAME = "模拟器定时关闭工具"


def is_auto_start_enabled():
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY_NAME, 0, winreg.KEY_READ)
        winreg.QueryValueEx(key, REG_ENTRY_NAME)
        winreg.CloseKey(key)
        return True
    except Exception:
        return False


def cleanup_duplicate_autostart():
    """P0-1 附带修复: 清理指向本 exe 的其它历史自启项。
    旧版本可能用过不同条目名注册（残留多个 Run 键 → 开机同时拉起多个进程），
    启动时把非当前条目名的同类项删掉，只保留 REG_ENTRY_NAME 这一个。"""
    try:
        exe_path = os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else sys.argv[0]).lower()
        if not exe_path.endswith('.exe'):
            return
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY_NAME, 0, winreg.KEY_READ)
        names = []
        i = 0
        while True:
            try:
                names.append(winreg.EnumValue(key, i)[0])
                i += 1
            except OSError:
                break
        winreg.CloseKey(key)
        stale = []
        for name in names:
            if name == REG_ENTRY_NAME:
                continue
            try:
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY_NAME, 0, winreg.KEY_READ)
                val, _ = winreg.QueryValueEx(key, name)
                winreg.CloseKey(key)
                if isinstance(val, str) and exe_path in val.lower().replace('/', '\\'):
                    stale.append(name)
            except Exception:
                pass
        if stale:
            try:
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY_NAME, 0, winreg.KEY_SET_VALUE)
                for name in stale:
                    try:
                        winreg.DeleteValue(key, name)
                    except FileNotFoundError:
                        pass
                winreg.CloseKey(key)
                _log_info(f"已清理 {len(stale)} 个重复的开机自启项: {', '.join(stale)}")
            except Exception as _e:
                _log_error("清理重复自启项失败", _e)
    except Exception:
        pass


def set_auto_start(enable):
    exe_path = os.path.abspath(sys.executable if getattr(sys, 'frozen', False) else sys.argv[0])
    if not exe_path.lower().endswith('.exe'):
        return False, "当前运行的不是 exe 程序，请使用打包后的 exe 文件。"
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY_NAME, 0, winreg.KEY_SET_VALUE)
        if enable:
            winreg.SetValueEx(key, REG_ENTRY_NAME, 0, winreg.REG_SZ, f'"{exe_path}" --nowindow')
        else:
            try:
                winreg.DeleteValue(key, REG_ENTRY_NAME)
            except FileNotFoundError:
                pass
        winreg.CloseKey(key)
        return True, ""
    except Exception as e:
        return False, str(e)


# ============================================================
# 配置持久化（保留原样）
# ============================================================

def _config_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


# ============================================================
# GUI — RoundedButton（自绘按钮，带悬停效果）
# ============================================================

def _format_mumu_memory(value):
    """MuMu 的 vm_config 用 GB 记内存（LDPlayer 用 MB），显示时要区分。

    没有哪个实例的内存小于 64，所以小数按 GB、大数按 MB 处理，
    这样即使哪天写法从 "6" 变成 "6144" 也不会显示成 "6144G" 或 "6M"。
    """
    try:
        num = float(value)
    except (TypeError, ValueError):
        return str(value)
    if num < 64:
        return f"{int(round(num))}G" if abs(num - round(num)) < 0.05 else f"{num:g}G"
    return f"{int(num)}M"


def _darken_color(hex_color, factor=0.14):
    """将十六进制颜色调暗 factor（0-1）。浅色主题的悬停态是加深而不是提亮"""
    try:
        r = int(hex_color[1:3], 16)
        g = int(hex_color[3:5], 16)
        b = int(hex_color[5:7], 16)
        r = max(0, int(r * (1 - factor)))
        g = max(0, int(g * (1 - factor)))
        b = max(0, int(b * (1 - factor)))
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return hex_color


class RoundedButton(tk.Canvas):
    """Windows 11 风格圆角按钮。

    保持与旧实现一致的公开 API（set_text / config_bg / config(command=...)），
    因此所有既有调用点不需要改动。填充色自动决定视觉层级：
    深色 → 实心按钮；白色/中性色 → 白底描边；TEXT_LIGHT → 灰底忙碌态。
    """

    _font_cache = {}
    _shared_fonts = {}
    _text_width_cache = {}

    # 这些底色属于"浅底"，需要描边 + 深色文字，否则白字看不见
    _LIGHT_FILLS = {WHITE, SLATE, SLATE_DARK, SURFACE_ALT, CARD, CARD_SUBTLE,
                    BG_LIGHT, "#FFFFFF", "#F0F0F0", "#F7F7F7", "#EDEDED"}

    RADIUS = 6

    @classmethod
    def _get_shared_font(cls, font_spec):
        cache_key = str(font_spec)
        if cache_key not in cls._shared_fonts:
            cls._shared_fonts[cache_key] = Font(font=font_spec)
        return cls._shared_fonts[cache_key]

    @classmethod
    def _auto_variant(cls, bg):
        """没显式指定 variant 时按底色推断视觉层级"""
        if bg == TEXT_LIGHT:
            return "outline"          # 忙碌 / 次要
        if bg in cls._LIGHT_FILLS:
            return "outline"          # 白底描边
        return "filled"

    def __init__(self, parent, text, command=None, bg=PRIMARY, fg=None,
                 font=None, padx=14, pady=5, hover_bg=None, variant=None, **kwargs):
        self._cmd = command
        self._text = text
        self._font = font or ("Microsoft YaHei", 10)
        self._variant = variant

        cache_key = str(self._font)
        if cache_key not in self._font_cache:
            try:
                _f = self._get_shared_font(self._font)
                self._font_cache[cache_key] = _f.metrics("linespace")
            except Exception:
                self._font_cache[cache_key] = 20
        th = self._font_cache[cache_key]

        tw_key = (cache_key, text)
        if tw_key not in self._text_width_cache:
            try:
                _f = self._get_shared_font(self._font)
                self._text_width_cache[tw_key] = _f.measure(text)
            except Exception:
                self._text_width_cache[tw_key] = 60
        tw = self._text_width_cache[tw_key]

        # 父容器底色：圆角外的像素必须和父容器一致，否则会露出方块
        try:
            parent_bg = parent.cget("bg")
        except Exception:
            parent_bg = BG

        w = tw + padx * 2 + 12
        h = max(th + pady * 2 + 8, 22)

        super().__init__(parent, width=w, height=h, bg=parent_bg,
                         highlightthickness=0, bd=0, cursor="hand2", **kwargs)
        self._parent_bg = parent_bg

        self._apply_color(bg, hover_bg)

        self._shape = None
        self._text_id = None
        self._pressed = False
        self._redraw()

        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Configure>", lambda e: self._redraw())

    # ---------- 内部绘制 ----------

    def _apply_color(self, bg, hover_bg=None, variant=None):
        v = variant or self._variant or self._auto_variant(bg)
        self._bg = bg
        if v == "outline":
            self._fill = bg if bg in self._LIGHT_FILLS else WHITE
            self._text_color = TEXT
            self._outlined = True
        elif v == "outline-danger":
            self._fill, self._text_color, self._outlined = WHITE, RED, True
        elif v == "outline-success":
            self._fill, self._text_color, self._outlined = WHITE, GREEN, True
        elif v == "ghost":
            # 不填充，只留文字，用于"取消/关闭"这类最弱的操作
            self._fill, self._text_color, self._outlined = None, TEXT_SUB, False
        else:  # filled
            self._fill, self._text_color, self._outlined = bg, WHITE, False
        if hover_bg:
            self._hover_fill = hover_bg
        elif self._outlined or self._fill is None:
            self._hover_fill = SURFACE_ALT
        else:
            # 浅色主题的悬停是加深；未登记的颜色按明度自己推
            self._hover_fill = HOVER_COLORS.get(self._fill) or _darken_color(self._fill)
        self._press_fill = _darken_color(self._hover_fill, 0.10)

    def _rounded_points(self, x1, y1, x2, y2, r):
        """圆角矩形的多边形控制点（配合 smooth=True 得到圆角）"""
        return [
            x1 + r, y1, x2 - r, y1, x2, y1,
            x2, y1 + r, x2, y2 - r, x2, y2,
            x2 - r, y2, x1 + r, y2, x1, y2,
            x1, y2 - r, x1, y1 + r, x1, y1,
        ]

    def _redraw(self):
        try:
            w = self.winfo_width()
            h = self.winfo_height()
            if w <= 1 or h <= 1:
                w, h = int(self["width"]), int(self["height"])
            self.delete("all")
            r = max(0, min(self.RADIUS, h // 2 - 1, w // 2 - 1))
            fill = self._fill if self._fill is not None else self._parent_bg
            if self._pressed:
                fill = self._press_fill
            elif getattr(self, '_hovering', False):
                fill = self._hover_fill
            outline = BORDER if self._outlined else fill
            pts = self._rounded_points(1, 1, w - 1, h - 1, r)
            self._shape = self.create_polygon(
                pts, smooth=True, splinesteps=8,
                fill=fill, outline=outline, width=1)
            self._text_id = self.create_text(
                w / 2, h / 2, text=self._text, font=self._font,
                fill=self._text_color, anchor="center")
        except Exception as _e:
            _log_error("绘制按钮失败", _e)

    # ---------- 事件 ----------

    def _on_press(self, event):
        self._pressed = True
        self._redraw()

    def _on_release(self, event):
        was_pressed = self._pressed
        self._pressed = False
        self._redraw()
        if was_pressed and self._cmd:
            self._cmd()

    def _on_enter(self, event):
        self._hovering = True
        self._redraw()

    def _on_leave(self, event):
        self._hovering = False
        self._pressed = False
        self._redraw()

    # ---------- 公开 API（保持兼容） ----------

    def set_text(self, text):
        self._text = text
        self._text_width_cache.pop((str(self._font), text), None)
        if self._text_id is not None:
            try:
                self.itemconfigure(self._text_id, text=text)
            except Exception:
                self._redraw()

    def config_bg(self, color):
        # 换底色意味着调用方想切换观感（例如忙碌态→TEXT_LIGHT），
        # 所以清掉显式 variant，让它按新底色重新推断
        self._variant = None
        self._apply_color(color)
        self._redraw()

    def config(self, **kwargs):
        if 'command' in kwargs:
            self._cmd = kwargs.pop('command')
        if 'text' in kwargs:
            self.set_text(kwargs.pop('text'))
        if 'state' in kwargs:
            # 旧实现通过 config_bg(TEXT_LIGHT) 表达忙碌态，这里吞掉 state 保持兼容
            kwargs.pop('state')
        if 'bg' in kwargs:
            self._parent_bg = kwargs.pop('bg')
            super().config(bg=self._parent_bg)
        if kwargs:
            super().config(**kwargs)

    def configure(self, **kwargs):
        self.config(**kwargs)


# ============================================================
# 滚动区与全局滚轮分发
# ============================================================

SCROLL_PAGE_STEP = 60   # 一个标准滚轮刻度（delta=120）滚动的像素数

# 这些控件自带原生滚动（Tk 的 class binding 已处理），不要重复滚动
_NATIVE_SCROLL_CLASSES = ("Text", "Listbox", "Treeview")


def _wheel_pixels(event):
    """把 Windows 的 wheel delta 换算成要滚动的像素数（正数向下）。

    旧实现用 event.delta // 120，向下取整对负数是"进一"、对正数是"抹零"，
    触摸板/精密滚轮的 ±40、±80 小步长就表现为"往下能滚、往上不动"。
    这里按比例换算，并保证每次至少动一点。
    """
    delta = getattr(event, "delta", 0)
    if not delta:
        return 0
    pixels = int(-delta / 120 * SCROLL_PAGE_STEP)
    if pixels == 0:
        pixels = -12 if delta > 0 else 12
    return pixels


def _is_native_scroll_widget(widget):
    try:
        return widget.winfo_class() in _NATIVE_SCROLL_CLASSES
    except Exception:
        return False


def _native_scroll_has_room(widget, pixels):
    """原生控件朝该方向还能滚动吗？到边界了就交给外层页面"""
    try:
        first, last = widget.yview()
    except Exception:
        return False
    if first == last:      # 内容不足一屏，本身不可滚
        return False
    if pixels < 0:
        return first > 0.0
    return last < 1.0


def _find_scroll_canvas(widget):
    """沿 master 链向上找最近的可滚动容器"""
    hops = 0
    while widget is not None and hops < 40:
        canvas = getattr(widget, "_scroll_canvas", None)
        if canvas is not None:
            return canvas
        widget = getattr(widget, "master", None)
        hops += 1
    return None


def _global_mousewheel(event):
    """全程序唯一的滚轮处理器（只绑定一次，不会随列表重建累积）。

    事件先经过控件自身的 class binding，再走到 "all" 标签，所以这里：
    - 文本/列表控件还有滚动余量时直接返回，保持原生手感；
    - 其余情况沿父链找到页面滚动容器滚动；
    - 都没有就什么都不做，避免"滚轮乱跳"。
    """
    widget = getattr(event, "widget", None)
    if widget is None:
        return
    pixels = _wheel_pixels(event)
    if not pixels:
        return
    if _is_native_scroll_widget(widget) and _native_scroll_has_room(widget, pixels):
        return
    canvas = _find_scroll_canvas(widget)
    if canvas is None:
        return
    try:
        canvas.yview_scroll(pixels, "units")
    except Exception:
        pass


def make_scroll_page(parent, bg=BG):
    """创建单层滚动区，返回 (canvas, inner)。

    主界面每个页面只有一个滚动容器，不做 Canvas 套 Canvas（AGENTS.md 约束）。
    滚轮不在各页面单独绑定，统一由 _global_mousewheel 分发。
    """
    holder = tk.Frame(parent, bg=bg)
    holder.pack(fill="both", expand=True)
    canvas = tk.Canvas(holder, bg=bg, highlightthickness=0, bd=0,
                       yscrollincrement=1)
    sb = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
    inner = tk.Frame(canvas, bg=bg)
    window_id = canvas.create_window((0, 0), window=inner, anchor="nw")
    state = {"sb_visible": True}

    def _sync_scrollregion(_event=None):
        try:
            box = canvas.bbox("all")
            canvas.configure(scrollregion=box)
            # 内容没超过一屏就把滚动条收起来（Windows 11 的自动隐藏观感）
            need = bool(box) and (box[3] - box[1]) > canvas.winfo_height() + 1
            if need and not state["sb_visible"]:
                sb.pack(side="right", fill="y")
                state["sb_visible"] = True
            elif not need and state["sb_visible"]:
                sb.pack_forget()
                state["sb_visible"] = False
        except Exception:
            pass

    def _sync_width(event):
        try:
            canvas.itemconfigure(window_id, width=event.width)
        except Exception:
            pass

    inner.bind("<Configure>", _sync_scrollregion)
    canvas.bind("<Configure>", _sync_width)
    canvas.configure(yscrollcommand=sb.set)
    canvas.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")

    # 滚轮分发靠这个标记沿父链定位
    canvas._scroll_canvas = canvas
    inner._scroll_canvas = canvas
    canvas.after_idle(_sync_scrollregion)
    return canvas, inner


# ============================================================
# 主界面 — 保留原有全部功能 + 新增安全关机
# ============================================================

class EmulatorShutdownApp:
    def __init__(self, root):
        self.root = root
        self.root.title("模拟器管理工具 v4.4.1")
        try:
            ico = _get_icon_path()
            if ico:
                self.root.iconbitmap(ico)
        except Exception as _e:
            pass
        self.root.geometry("1120x760")
        self.root.minsize(980, 680)
        self.root.configure(bg=BG)

        # 窗口居中
        self.root.update_idletasks()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = max(0, (sw - 1120) // 2)
        y = max(0, (sh - 760) // 2)
        self.root.geometry(f"1120x760+{x}+{y}")

        # 关闭任务
        self.shutdown_tasks: list = []
        self.next_shutdown_id = 1
        # 启动任务
        self.launch_tasks: list = []
        self.next_launch_id = 1
        # 通用
        self.scan_timer_id = None
        self._emu_procs_cache = []
        self._emu_scan_pending = False

        # 关机相关状态
        self._shutdown_running = False
        self._kill_status_var = tk.StringVar(value="")

        # 实例管理
        self._ld_paths = {}
        self._instances = []
        self._inst_vars = []
        # MuMu 相关
        self._mumu_path = None
        self._mumu_instances = []
        # MuMu 看护：index -> 期望运行(True/False)；校验中的实例看护让路
        self._mumu_watch = {}
        self._mumu_watch_verify = set()
        self._mumu_watch_miss = {}
        self._mumu_watch_cooldown = {}
        # 卡启动恢复：进程在但长时间不就绪也要强停重启（2026-10-02 盲区修复）
        self._mumu_watch_stall = {}      # index -> 首次发现卡启动的时刻
        self._mumu_fail_streak = {}      # index -> 连续自动恢复失败次数
        self._mumu_watch_backoff = {}    # index -> 当前恢复冷却秒数（失败翻倍）
        self._mumu_svc_last_restart = 0.0
        self._mumu_watch_lock = threading.Lock()
        # 路径搜索锁（防止重复启动全盘搜索）
        self._path_search_running = False

        self.auto_start_var = tk.BooleanVar(value=is_auto_start_enabled())
        self.auto_launch_var = tk.BooleanVar(value=False)
        self._auto_launch_instances = set()
        self._startup_launch_done = False

        self._destroyed = False
        self._config_loaded = False
        self._config_save_lock = threading.Lock()
        self._rescan_timer_id = None      # 合并后的实例列表重建定时器
        self._snapshot_busy = False       # 快照读写互斥（在后台线程执行）
        self._inst_signature = None       # 实例列表内容签名，未变则不重建
        self._toast_win = None            # 复用的通知窗口（只允许存在一个）
        self._toast_title = None
        self._toast_msg = None
        self._toast_timer = None
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        # 未捕获的回调异常不能被静默吞掉（.pyw 运行没有控制台可看）
        self.root.report_callback_exception = self._report_callback_exception
        self._build_ui_v2()
        self.root.after_idle(self._lazy_init)

    def _report_callback_exception(self, exc_type, exc_value, exc_tb):
        """Tk 回调里未捕获的异常：写日志并提示，避免界面像卡死一样毫无反应"""
        try:
            detail = "".join(_traceback.format_exception(exc_type, exc_value, exc_tb))
            _log_append(f"\n[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}][{_HOST_TAG}] [Tk 回调异常]\n{detail}\n---\n")
            _flush_log()
        except Exception:
            pass
        try:
            self._toast("程序内部错误",
                        f"{exc_type.__name__}: {exc_value}", 6000)
        except Exception:
            pass

    def _lazy_init(self):
        """UI 显示后的延迟初始化"""
        try:
            from ld_instance_manager import TOOL_CONFIG_FILE as _CFG_PATH
            _log_info("程序启动，开始加载配置...")
            # 启动时打印实际读到的配置文件路径和内容快照
            _raw_cfg = load_tool_config()
            _raw_launch = _raw_cfg.get("launch_tasks", [])
            _raw_shutdown = _raw_cfg.get("shutdown_tasks", [])
            _log_info(f"配置来源: {_CFG_PATH}")
            _log_info(f"配置文件原始内容 — 关闭任务: {len(_raw_shutdown)}个, 启动任务: {len(_raw_launch)}个")
            if _raw_launch:
                _log_info(f"启动任务详情: {json.dumps(_raw_launch, ensure_ascii=False)[:200]}")
            _flush_log()

            self._init_instance_manager()
            self._load_tasks_config()
            self._config_loaded = True
            cfg = load_tool_config()
            self._log_refresh_id = None
            _log_info(f"配置加载完成：关闭任务 {len(self.shutdown_tasks)} 个，启动任务 {len(self.launch_tasks)} 个")

            # MuMu 看护：把已在运行的实例纳入看护，并启动巡检线程
            threading.Thread(target=self._mumu_sync_watch_from_running, daemon=True).start()
            self._start_mumu_watchdog()

            # 开机自动恢复最新快照（后台线程，不阻塞主线程）
            # P0-2 修复: 仅当用户明确开启 "启动时自动恢复快照" 且非首次运行，且经确认后，才允许恢复，
            # 避免程序每次启动静默用旧快照覆盖真实配置。
            def _bg_restore():
                try:
                    from ld_instance_manager import list_snapshots, restore_snapshot
                    # 从工具配置中读取开关（默认关闭，避免静默覆盖真实配置）
                    _tool_cfg = load_tool_config()
                    if not _tool_cfg.get("auto_restore_snapshot", False):
                        return  # 用户未开启自动恢复，跳过
                    snaps = list_snapshots(SNAPSHOT_DIR)
                    if not snaps:
                        return
                    latest = snaps[0]
                    _log_info(f"发现 {len(snaps)} 个快照，自动恢复最新: {latest['timestamp']}")
                    vms = self._ld_paths.get("vms_config_dir")
                    mp = self._ld_paths.get("multiplayer_path")
                    if not vms or not mp:
                        from ld_instance_manager import auto_detect_paths
                        detected = auto_detect_paths()
                        if not vms and detected.get("vms_config_dir"):
                            vms = detected["vms_config_dir"]
                        if not mp and detected.get("multiplayer_path"):
                            mp = detected["multiplayer_path"]
                    mp_cfg = os.path.join(mp, "vms", "config") if mp and os.path.isdir(os.path.join(mp, "vms", "config")) else None
                    count, msg = restore_snapshot(latest["path"], vms, mp_cfg, mumu_vms_dir=self._get_mumu_vms_dir())
                    if count > 0:
                        _log_info(f"快照恢复成功: {msg}")
                        self.root.after(0, self._scan_and_display_instances)
                except Exception as e:
                    _log_error(f"开机自动恢复快照失败: {e}")
            threading.Thread(target=_bg_restore, daemon=True).start()
            self._start_scan_loop()
            # 立即触发首次实例扫描，不依赖后台线程完成
            self.root.after(0, self._scan_and_display_instances)
            self.root.after(5000, self._refresh_log_display)
            _flush_log()
        except Exception as _e:
            _log_error("_lazy_init初始化异常", _e)
            _flush_log()

    # ---------- UI 构建 ----------

    def _schedule_expired_check(self):
        """主线程 fallback：检测后台线程无法调 root.after 时留下的过期标记"""
        try:
            for tlist in [self.shutdown_tasks, self.launch_tasks]:
                for t in tlist:
                    if t.pop('_pending_expired', None):
                        # 找到对应的时间到回调，执行
                        pass  # 实际在 _make_loop_fn 已用 root_after 调度，这里保留标记用于 debug
                    if t.get('_pending_update'):
                        pass
        except Exception:
            pass
        if not self._destroyed:
            self.root.after(2000, self._schedule_expired_check)

    def _build_ui_v2(self):
        """Windows 11 浅色 — 顶部分段标签、卡片式面板、按键按功能分组。"""
        root = self.root
        root.configure(bg=BG)

        # ---- ttk 样式 ----
        style = ttk.Style(root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Dark.TEntry", fieldbackground=INPUT_BG, foreground=TEXT,
                        insertcolor=TEXT, bordercolor=BORDER, lightcolor=BORDER,
                        darkcolor=BORDER)
        style.configure("Dark.TCombobox", fieldbackground=INPUT_BG, foreground=TEXT,
                        background=CARD, selectbackground=PRIMARY, selectforeground=WHITE,
                        bordercolor=BORDER, arrowcolor=TEXT_SUB, arrowsize=14)
        style.configure("Dark.TSpinbox", fieldbackground=INPUT_BG, foreground=TEXT,
                        background=CARD, bordercolor=BORDER, arrowcolor=TEXT_SUB,
                        arrowsize=12)
        style.configure("TScrollbar", background=SURFACE_ALT, troughcolor=BG,
                        bordercolor=BG, arrowcolor=TEXT_SUB, relief="flat")

        # ---- 字体 ----
        self.f_title     = Font(family="Microsoft YaHei", size=14, weight="bold")
        self.f_sec       = Font(family="Microsoft YaHei", size=11, weight="bold")
        self.f_body      = Font(family="Microsoft YaHei", size=10)
        self.f_body_bold = Font(family="Microsoft YaHei", size=10, weight="bold")
        self.f_small     = Font(family="Microsoft YaHei", size=9)

        # ================================================================
        # 顶栏 — 标题 + 运行状态 + 最小化
        # ================================================================
        top_bar = tk.Frame(root, bg=CARD_TOP)
        top_bar.pack(fill="x")
        tk.Label(top_bar, text="模拟器管理工具", font=self.f_title,
                 bg=CARD_TOP, fg=TEXT).pack(side="left", padx=(18, 0), pady=11)
        tk.Label(top_bar, text="v4.4.1", font=self.f_small,
                 bg=CARD_TOP, fg=TEXT_LIGHT).pack(side="left", padx=(8, 0), pady=11)
        RoundedButton(top_bar, text="最小化", command=self._minimize_to_tray,
                      bg=SLATE, font=self.f_small, padx=10, pady=2
                      ).pack(side="right", padx=(0, 14), pady=9)
        tk.Label(top_bar, text="运行中", font=self.f_small,
                 bg=CARD_TOP, fg=GREEN).pack(side="right", padx=(0, 6), pady=11)
        self._status_dot = tk.Frame(top_bar, bg=GREEN, width=8, height=8)
        self._status_dot.pack(side="right", pady=11)
        self._status_dot.pack_propagate(False)

        tk.Frame(root, bg=BORDER, height=1).pack(fill="x")

        # ================================================================
        # 分段标签 — 顶部一行切换页面（替代旧底部 62px 大字导航条）
        # ================================================================
        tabs_bar = tk.Frame(root, bg=BG)
        tabs_bar.pack(fill="x", padx=14, pady=(10, 4))
        seg = tk.Frame(tabs_bar, bg=SEGMENT_BG)
        seg.pack(side="left")

        # 内容区：各页面通过 pack/pack_forget 切换
        content = tk.Frame(root, bg=BG)
        content.pack(fill="both", expand=True)

        pages = {}
        page_names = ["实例", "任务", "诊断", "日志"]
        for name in page_names:
            pages[name] = tk.Frame(content, bg=BG)

        # 实例/任务/诊断三页统一套一层滚动区；日志页让文本框自己滚，
        # 页面不再套滚动区，避免出现嵌套滚轮区域。
        scroll_inner = {}
        for name in ("实例", "任务", "诊断"):
            _cv, _inner = make_scroll_page(pages[name], bg=BG)
            scroll_inner[name] = _inner

        # ---- 无边框色条改为 1px 描边卡片 ----
        def panel(parent, title="", accent=PRIMARY):
            outer = tk.Frame(parent, bg=BORDER)
            outer.pack(fill="x", padx=14, pady=(10, 4))
            inner = tk.Frame(outer, bg=CARD, padx=16, pady=12)
            inner.pack(fill="both", expand=True, padx=1, pady=1)
            if title:
                head = tk.Frame(inner, bg=CARD)
                head.pack(fill="x", pady=(0, 10))
                tk.Frame(head, bg=accent, width=3, height=14).pack(side="left", padx=(0, 8))
                tk.Label(head, text=title, font=self.f_sec,
                         bg=CARD, fg=TEXT).pack(side="left")
            return inner

        def group_label(parent, text):
            """功能分组的小标题"""
            tk.Label(parent, text=text, font=self.f_small, bg=CARD,
                     fg=TEXT_LIGHT, width=6, anchor="w").pack(side="left")

        # ================================================================
        # 实例页
        # ================================================================
        p = scroll_inner["实例"]

        # 路径面板
        paths = panel(p, "模拟器路径", ACCENT)
        for title, attr, selector, color in [
            ("雷电模拟器", "ld", self._manual_select_ld_path, PRIMARY),
            ("MuMu 模拟器", "mumu", self._manual_select_mumu_path, ACCENT),
        ]:
            row = tk.Frame(paths, bg=CARD); row.pack(fill="x", pady=3)
            tk.Label(row, text=title, font=self.f_small, bg=CARD,
                     fg=TEXT_SUB, width=12, anchor="w").pack(side="left")
            var = tk.StringVar(value="")
            entry = tk.Entry(row, textvariable=var, font=("Consolas", 9),
                             bg=INPUT_BG, fg=TEXT, relief="flat", bd=0,
                             highlightthickness=1, highlightbackground=BORDER,
                             highlightcolor=PRIMARY, insertbackground=TEXT)
            entry.pack(side="left", fill="x", expand=True, ipady=5)
            RoundedButton(row, text="浏览", command=selector, bg=color,
                          font=self.f_small, padx=8, pady=2
                          ).pack(side="left", padx=(6, 0))
            if attr == "ld":
                self.ld_path_var, self.ld_path_entry, self._ld_placeholder = var, entry, False
                entry.bind("<Return>", lambda e: self._on_ld_path_enter())
                entry.bind("<FocusOut>", lambda e: self._on_ld_path_enter())
            else:
                self.mumu_path_var, self.mumu_path_entry, self._mumu_placeholder = var, entry, False
                entry.bind("<Return>", lambda e: self._on_mumu_path_enter())
                entry.bind("<FocusOut>", lambda e: self._on_mumu_path_enter())

        # ---- 操作面板：按功能分成 查看 / 配置 / 危险 三组 ----
        ops = panel(p, "实例操作", PRIMARY)

        # 查看（只读，随时可点）
        row_view = tk.Frame(ops, bg=CARD); row_view.pack(fill="x", pady=(0, 6))
        group_label(row_view, "查看")
        RoundedButton(row_view, text="扫描", command=self._refresh_instances,
                      bg=PRIMARY, font=self.f_body, padx=12
                      ).pack(side="left", padx=(0, 6))
        self._kill_status_var = tk.StringVar(value="")
        tk.Label(row_view, textvariable=self._kill_status_var, font=self.f_small,
                 bg=CARD, fg=TEXT_SUB).pack(side="left", padx=8)

        # 配置（改设置、动文件）
        row_cfg = tk.Frame(ops, bg=CARD); row_cfg.pack(fill="x", pady=(0, 6))
        group_label(row_cfg, "配置")
        RoundedButton(row_cfg, text="编辑设置", command=self._edit_instance_settings,
                      bg=SLATE, font=self.f_body, padx=12
                      ).pack(side="left", padx=(0, 6))
        RoundedButton(row_cfg, text="保存快照", command=self._save_snapshot,
                      bg=SLATE, font=self.f_body, padx=12
                      ).pack(side="left", padx=(0, 6))
        RoundedButton(row_cfg, text="恢复快照", command=self._restore_snapshot,
                      bg=SLATE, font=self.f_body, padx=12
                      ).pack(side="left", padx=(0, 6))

        # 危险（单独一行，红字描边，点击二次确认）
        row_danger = tk.Frame(ops, bg=CARD); row_danger.pack(fill="x", pady=(2, 0))
        group_label(row_danger, "危险")
        RoundedButton(row_danger, text="关闭全部实例", command=self._on_kill_now,
                      bg=RED, font=self.f_body, padx=12
                      ).pack(side="left", padx=(0, 6))

        # ---- 启动设置：间隔、批量启动、开机行为 ----
        launch_panel = panel(p, "启动设置", GREEN)
        batch = tk.Frame(launch_panel, bg=CARD); batch.pack(fill="x", pady=(0, 6))
        tk.Label(batch, text="启动间隔", font=self.f_small, bg=CARD,
                 fg=TEXT_SUB).pack(side="left")
        self.launch_interval_var = tk.StringVar(value="5")
        ttk.Spinbox(batch, from_=1, to=60, width=3,
                    textvariable=self.launch_interval_var,
                    font=("Consolas", 9), style="Dark.TSpinbox").pack(side="left", padx=6)
        # 间隔值镜像到普通变量：工作线程不能读 Tk 变量
        self._launch_interval_cache = 5
        self.launch_interval_var.trace_add("write", self._on_launch_interval_changed)
        tk.Label(batch, text="秒", font=self.f_small, bg=CARD, fg=TEXT_SUB).pack(side="left")
        self.launch_btn = RoundedButton(batch, text="启动选中", command=self._on_staggered_launch,
                                        bg=GREEN, font=self.f_body, padx=12)
        self.launch_btn.pack(side="left", padx=(14, 0))
        self.launch_status_var = tk.StringVar(value="")
        tk.Label(batch, textvariable=self.launch_status_var, font=self.f_small,
                 bg=CARD, fg=TEXT_SUB).pack(side="left", padx=8)

        # 开关：开机行为（shutdown_var / restart_var 在任务页创建）
        switches = tk.Frame(launch_panel, bg=CARD)
        switches.pack(fill="x", pady=(4, 0))
        self.auto_launch_var = tk.BooleanVar(value=False)
        tk.Checkbutton(switches, text="开机后自动启动已勾选的实例",
                       variable=self.auto_launch_var, command=self._save_tasks_config,
                       font=self.f_small, bg=CARD, fg=TEXT_SUB,
                       selectcolor=CARD, activebackground=CARD,
                       activeforeground=TEXT).pack(side="left", padx=(0, 18))
        tk.Checkbutton(switches, text="开机自启本工具",
                       variable=self.auto_start_var, command=self._on_auto_start_toggle,
                       font=self.f_small, bg=CARD, fg=TEXT_SUB,
                       selectcolor=CARD, activebackground=CARD,
                       activeforeground=TEXT).pack(side="left")

        # 开关：启动校验 + 掉线看护（值镜像到普通 dict，工作线程不能读 Tk 变量）
        verify_row = tk.Frame(launch_panel, bg=CARD)
        verify_row.pack(fill="x", pady=(4, 0))
        self._verify_cache = {"enabled": True, "timeout": 300, "retries": 2, "watchdog": True}
        self.launch_verify_var = tk.BooleanVar(value=True)
        tk.Checkbutton(verify_row, text="启动后校验就绪，失败自动重启",
                       variable=self.launch_verify_var,
                       font=self.f_small, bg=CARD, fg=TEXT_SUB,
                       selectcolor=CARD, activebackground=CARD,
                       activeforeground=TEXT).pack(side="left", padx=(0, 12))
        tk.Label(verify_row, text="就绪超时", font=self.f_small, bg=CARD,
                 fg=TEXT_SUB).pack(side="left")
        self.verify_timeout_var = tk.StringVar(value="300")
        ttk.Spinbox(verify_row, from_=60, to=900, increment=30, width=4,
                    textvariable=self.verify_timeout_var,
                    font=("Consolas", 9), style="Dark.TSpinbox").pack(side="left", padx=4)
        tk.Label(verify_row, text="秒  重试", font=self.f_small, bg=CARD,
                 fg=TEXT_SUB).pack(side="left")
        self.verify_retries_var = tk.StringVar(value="2")
        ttk.Spinbox(verify_row, from_=0, to=5, width=2,
                    textvariable=self.verify_retries_var,
                    font=("Consolas", 9), style="Dark.TSpinbox").pack(side="left", padx=4)
        tk.Label(verify_row, text="次", font=self.f_small, bg=CARD,
                 fg=TEXT_SUB).pack(side="left")
        self.mumu_watchdog_var = tk.BooleanVar(value=True)
        tk.Checkbutton(verify_row, text="运行中掉线自动拉起",
                       variable=self.mumu_watchdog_var,
                       font=self.f_small, bg=CARD, fg=TEXT_SUB,
                       selectcolor=CARD, activebackground=CARD,
                       activeforeground=TEXT).pack(side="left", padx=(12, 0))
        for _v in (self.launch_verify_var, self.mumu_watchdog_var,
                   self.verify_timeout_var, self.verify_retries_var):
            _v.trace_add("write", self._on_verify_setting_changed)

        # 实例列表
        list_panel = panel(p, "实例列表", ACCENT)
        # 表头列宽必须和 _display_instances 里的行一致，否则列会对不齐：
        # 勾选(3 字符 + 左内边距) / 实例(18 字符) / 配置(18 字符) / 状态(80px) / 操作(右侧按钮)
        ih = tk.Frame(list_panel, bg=CARD); ih.pack(fill="x")
        tk.Label(ih, text="", width=3, font=self.f_small, bg=CARD,
                 fg=TEXT_LIGHT).pack(side="left", padx=(8, 0))
        tk.Label(ih, text="实例", width=18, anchor="w", font=self.f_small,
                 bg=CARD, fg=TEXT_LIGHT).pack(side="left")
        tk.Label(ih, text="配置", width=18, anchor="w", font=self.f_small,
                 bg=CARD, fg=TEXT_LIGHT).pack(side="left")
        status_head = tk.Frame(ih, bg=CARD, width=80, height=18)
        status_head.pack(side="left")
        status_head.pack_propagate(False)
        tk.Label(status_head, text="状态", anchor="w", font=self.f_small,
                 bg=CARD, fg=TEXT_LIGHT).pack(side="left", padx=(2, 0))
        tk.Label(ih, text="操作", font=self.f_small, bg=CARD,
                 fg=TEXT_LIGHT).pack(side="right", padx=(0, 34))
        tk.Frame(list_panel, bg=BORDER, height=1).pack(fill="x", pady=(6, 2))
        self.inst_rows_frame = tk.Frame(list_panel, bg=CARD)
        self.inst_rows_frame.pack(fill="x")

        # ================================================================
        # 任务页
        # ================================================================
        p = scroll_inner["任务"]

        # 定时关闭
        sd_panel = panel(p, "定时关闭", RED)
        self.shutdown_tasks_frame = tk.Frame(sd_panel, bg=CARD)
        self.shutdown_tasks_frame.pack(fill="x")
        s_act = tk.Frame(sd_panel, bg=CARD); s_act.pack(fill="x", pady=(10, 0))
        RoundedButton(s_act, text="新建任务", command=lambda: self._add_task("shutdown"),
                      bg=RED, font=self.f_body, padx=12).pack(side="left", padx=(0, 6))
        RoundedButton(s_act, text="全部启动", command=lambda: self._start_all("shutdown"),
                      bg=SLATE, font=self.f_small, padx=10).pack(side="left", padx=(0, 6))
        RoundedButton(s_act, text="全部停止", command=lambda: self._stop_all("shutdown"),
                      bg=SLATE, font=self.f_small, padx=10).pack(side="left")
        # 关闭后行为：用户明确要求留在任务页
        self.shutdown_var = tk.BooleanVar(value=True)
        self.restart_var = tk.BooleanVar(value=False)
        tk.Checkbutton(s_act, text="改为重启", variable=self.restart_var,
                       command=self._save_tasks_config, font=self.f_small,
                       bg=CARD, fg=TEXT_SUB, selectcolor=CARD, activebackground=CARD,
                       activeforeground=TEXT).pack(side="right", padx=6)
        tk.Checkbutton(s_act, text="关闭后关机", variable=self.shutdown_var,
                       command=self._save_tasks_config, font=self.f_small,
                       bg=CARD, fg=TEXT_SUB, selectcolor=CARD, activebackground=CARD,
                       activeforeground=TEXT).pack(side="right")

        # 定时启动
        ln_panel = panel(p, "定时启动", GREEN)
        self.launch_tasks_frame = tk.Frame(ln_panel, bg=CARD)
        self.launch_tasks_frame.pack(fill="x")
        l_act = tk.Frame(ln_panel, bg=CARD); l_act.pack(fill="x", pady=(10, 0))
        RoundedButton(l_act, text="新建任务", command=self._add_launch_task,
                      bg=GREEN, font=self.f_body, padx=12).pack(side="left", padx=(0, 6))
        RoundedButton(l_act, text="全部启动", command=self._start_all_launch,
                      bg=SLATE, font=self.f_small, padx=10).pack(side="left", padx=(0, 6))
        RoundedButton(l_act, text="全部停止", command=self._stop_all_launch,
                      bg=SLATE, font=self.f_small, padx=10).pack(side="left")

        # ================================================================
        # 诊断页
        # ================================================================
        p = scroll_inner["诊断"]
        env = panel(p, "运行环境诊断", ACCENT)
        self.env_score_var = tk.StringVar(value="待检测")
        # 评分标签此前只有变量没有控件，_update_env_display 直接 .config() 会抛
        # AttributeError（被静默 except 吞掉），诊断页因此一直半更新。
        self.env_score_lbl = tk.Label(env, textvariable=self.env_score_var,
                                      font=self.f_sec, bg=CARD, fg=TEXT_SUB,
                                      anchor="w")
        self.env_score_lbl.pack(fill="x", pady=(0, 8))
        self.env_frame = tk.Frame(env, bg=CARD); self.env_frame.pack(fill="x")
        self._rebuild_env_ui([])
        env_btns = tk.Frame(env, bg=CARD); env_btns.pack(fill="x", pady=(12, 0))
        self.env_scan_btn = RoundedButton(env_btns, text="开始检测", command=self._on_env_scan,
                                          bg=ACCENT, font=self.f_body, padx=12)
        self.env_scan_btn.pack(side="left", padx=(0, 6))
        self.env_fix_btn = RoundedButton(env_btns, text="一键修复", command=self._on_env_fix,
                                         bg=RED, font=self.f_body, padx=12)
        self.env_fix_btn.pack_forget()
        self.env_status_var = tk.StringVar(value="点击「开始检测」查看兼容性")
        tk.Label(env_btns, textvariable=self.env_status_var, font=self.f_small,
                 bg=CARD, fg=TEXT_SUB).pack(side="left", padx=8)
        # 详情区
        detail_panel = panel(p, "检测详情", TEXT_SUB)
        self.env_detail_text = tk.Text(detail_panel, font=("Consolas", 9),
                                        bg=TEXT_AREA, fg=TEXT, height=10, wrap="word",
                                        relief="flat", bd=0, highlightthickness=0,
                                        insertbackground=TEXT, padx=10, pady=8)
        self.env_detail_text.pack(fill="both", expand=True)
        self.env_detail_text.insert("1.0", "等待检测...")
        self.env_detail_text.config(state="disabled")

        # ================================================================
        # 日志页 — 文本框自己滚动，页面不再套滚动区
        # ================================================================
        p = pages["日志"]
        log_outer = tk.Frame(p, bg=BORDER)
        log_outer.pack(fill="both", expand=True, padx=14, pady=(10, 10))
        log_panel = tk.Frame(log_outer, bg=CARD)
        log_panel.pack(fill="both", expand=True, padx=1, pady=1)
        log_head = tk.Frame(log_panel, bg=CARD)
        log_head.pack(fill="x", padx=16, pady=(12, 8))
        tk.Frame(log_head, bg=TEXT_SUB, width=3, height=14).pack(side="left", padx=(0, 8))
        tk.Label(log_head, text="运行日志", font=self.f_sec,
                 bg=CARD, fg=TEXT).pack(side="left")
        RoundedButton(log_head, text="复制", command=self._copy_log,
                      bg=SLATE, font=self.f_small, padx=10, pady=1
                      ).pack(side="right", padx=(6, 0))
        RoundedButton(log_head, text="清空", command=self._clear_log_display,
                      bg=SLATE, font=self.f_small, padx=10, pady=1
                      ).pack(side="right")
        tk.Frame(log_panel, bg=BORDER, height=1).pack(fill="x")
        log_area = tk.Frame(log_panel, bg=CARD)
        log_area.pack(fill="both", expand=True)
        self._log_text = tk.Text(log_area, bg=TEXT_AREA, fg=TEXT_SUB,
                                  font=("Consolas", 9), bd=0, wrap="word",
                                  state="disabled", relief="flat",
                                  highlightthickness=0, insertbackground=TEXT,
                                  padx=12, pady=10)
        log_sb = ttk.Scrollbar(log_area, orient="vertical", command=self._log_text.yview)
        self._log_text.configure(yscrollcommand=log_sb.set)
        log_sb.pack(side="right", fill="y")
        self._log_text.pack(side="left", fill="both", expand=True)

        # ================================================================
        # 分段标签交互
        # ================================================================
        nav_btns = {}
        nav_labels = ["实例", "任务", "诊断", "日志"]

        def _switch_page(name):
            """切换页面并更新分段标签选中态"""
            for n, pg in pages.items():
                if n == name:
                    pg.pack(fill="both", expand=True, in_=content)
                else:
                    pg.pack_forget()
            for n, w in nav_btns.items():
                active = (n == name)
                w["frame"].configure(bg=CARD if active else SEGMENT_BG)
                w["label"].configure(bg=CARD if active else SEGMENT_BG,
                                     fg=PRIMARY if active else TEXT_SUB,
                                     font=self.f_body_bold if active else self.f_body)

        for name in nav_labels:
            btn_frame = tk.Frame(seg, bg=SEGMENT_BG, cursor="hand2")
            btn_frame.pack(side="left", padx=2, pady=2)
            text_lbl = tk.Label(btn_frame, text=name, font=self.f_body, width=6,
                                bg=SEGMENT_BG, fg=TEXT_SUB, cursor="hand2",
                                padx=8, pady=6)
            text_lbl.pack()
            nav_btns[name] = {"frame": btn_frame, "label": text_lbl}
            for wgt in (btn_frame, text_lbl):
                wgt.bind("<Button-1>", lambda e, n=name: _switch_page(n))

        # 滚轮只需要在启动时绑定一次：所有页面靠 canvas 上的标记被统一分发
        root.bind_all("<MouseWheel>", _global_mousewheel)

        # 默认显示实例页
        _switch_page("实例")

        # 为兼容旧代码：self._workspace 指向一个假对象
        # 旧代码用 self._workspace.select(log_page) 切到日志页
        class _FakeWorkspace:
            def __init__(self, switch_fn, log_p):
                self._switch = switch_fn
                self._log = log_p
            def select(self, _=None):
                self._switch("日志")
        self._workspace = _FakeWorkspace(_switch_page, pages["日志"])


    # ---------- 任务共享逻辑 ----------

    def _create_task_ui(self, parent, task, data, color, on_en_toggle, on_delete, make_extra_widget=None):
        """构建任务行的通用 UI 组件（复用于定时关闭和定时启动）
        返回: {"frame", "row", "h_spin", "m_spin", "cd_spin", "st_lbl", "act_btn", "en_var", "mode_var"}
        """
        mode = data.get("mode", "fixed")
        hour = data.get("hour", 22)
        minute = data.get("minute", 0)
        cd_min = data.get("countdown_min", 30)
        enabled = data.get("enabled", True)

        frame = tk.Frame(parent, bg=CARD, bd=0)
        frame.pack(fill="x")
        tk.Frame(frame, bg=BORDER, height=1).pack(fill="x", side="bottom")

        row = tk.Frame(frame, bg=CARD)
        row.pack(fill="x", pady=4)

        # 启用勾选
        en_var = tk.BooleanVar(value=enabled)
        tk.Checkbutton(row, variable=en_var, bg=CARD,
                       activebackground=CARD, selectcolor=CARD,
                       command=lambda: on_en_toggle(task, en_var)).pack(side="left", padx=(0, 3))

        # 模式
        mode_var = tk.StringVar(value="定点" if mode == "fixed" else "倒计时")
        mode_combo = ttk.Combobox(row, textvariable=mode_var,
                                   values=["定点", "倒计时"], width=4,
                                   state="readonly", font=("Microsoft YaHei", 9),
                                   style="Dark.TCombobox")
        mode_combo.pack(side="left", padx=(0, 6))

        # 时间输入
        tf = tk.Frame(row, bg=CARD)
        tf.pack(side="left")
        ff = tk.Frame(tf, bg=CARD)
        h_spin = ttk.Spinbox(ff, from_=0, to=23, width=2, style="Dark.TSpinbox",
                              font=("Consolas", 9), format="%02.0f")
        h_spin.pack(side="left")
        h_spin.set(f"{hour:02d}")
        tk.Label(ff, text=":", font=("Consolas", 9), bg=CARD, fg=TEXT).pack(side="left")
        m_spin = ttk.Spinbox(ff, from_=0, to=59, width=2, style="Dark.TSpinbox",
                              font=("Consolas", 9), format="%02.0f")
        m_spin.pack(side="left")
        m_spin.set(f"{minute:02d}")

        cf = tk.Frame(tf, bg=CARD)
        cd_spin = ttk.Spinbox(cf, from_=1, to=999, width=3,
                              style="Dark.TSpinbox", font=("Consolas", 9))
        cd_spin.pack(side="left")
        cd_spin.set(str(cd_min))
        tk.Label(cf, text="分", font=("Microsoft YaHei", 9),
                 bg=CARD, fg=TEXT_SUB).pack(side="left", padx=2)

        def _switch_mode():
            m = mode_var.get()
            task["mode"] = "countdown" if m == "倒计时" else "fixed"
            if task["mode"] == "fixed":
                cf.pack_forget(); ff.pack(side="left")
            else:
                ff.pack_forget(); cf.pack(side="left")
            self._save_tasks_config()

        mode_combo.bind("<<ComboboxSelected>>", lambda e: _switch_mode())
        if mode == "fixed":
            ff.pack(side="left"); cf.pack_forget()
        else:
            ff.pack_forget(); cf.pack(side="left")

        if make_extra_widget is not None:
            make_extra_widget(row)

        # 状态
        st_lbl = tk.Label(row, text="待启动", font=("Microsoft YaHei", 9),
                          fg=TEXT_LIGHT, bg=CARD, anchor="w")
        st_lbl.pack(side="left", padx=(8, 0))

        # 按钮（command 稍后由调用方绑定）
        act_btn = RoundedButton(row, text="启动",
                                 bg=color, font=self.f_small, padx=10, pady=1)
        act_btn.pack(side="right", padx=(4, 0))
        RoundedButton(row, text="删除", command=lambda: on_delete(),
                      bg=WHITE, variant="outline-danger",
                      font=self.f_small, padx=10, pady=1
                      ).pack(side="right", padx=(6, 0))

        task["en_var"] = en_var
        task["frame"] = frame
        return {
            "frame": frame, "row": row,
            "h_spin": h_spin, "m_spin": m_spin, "cd_spin": cd_spin,
            "st_lbl": st_lbl, "act_btn": act_btn,
            "en_var": en_var, "mode_var": mode_var,
        }

    @staticmethod
    def _calc_timestamp(mode, h_spin, m_spin, cd_spin):
        """计算任务目标时间戳（定点/倒计时通用）"""
        try:
            if mode == "fixed":
                h, m = int(float(h_spin.get())), int(float(m_spin.get()))
                t = datetime.now().replace(hour=h, minute=m, second=0, microsecond=0)
                if t <= datetime.now():
                    t += timedelta(days=1)
                return t.timestamp()
            else:
                return (datetime.now() + timedelta(minutes=int(float(cd_spin.get())))).timestamp()
        except (ValueError, TypeError):
            return None

    def _make_loop_fn(self, t, time_up_fn, update_fn):
        """创建任务倒计时循环（通用）"""
        root_after = self.root.after  # 线程安全：只捕获 bound method，不访问 self.root
        def _loop():
            try:
                while t["running"]:
                    rem = int(t["target_ts"] - time.time())
                    if rem <= 0:
                        _log_info(f"计时器到期: id={t.get('id')} type={t.get('type')} target_ts={t.get('target_ts')}")
                        _flush_log()
                        # 用局部变量调度到主线程，精确控制哪个任务触发
                        try:
                            root_after(0, lambda t=t, fn=time_up_fn: fn(t))
                        except RuntimeError:
                            t["_pending_expired"] = True
                        break
                    t["remaining"] = rem
                    if not t.get("_pending_update"):
                        t["_pending_update"] = True
                        # 用局部变量调度，避免线程冲突
                        try:
                            root_after(0, lambda t=t, fn=update_fn: do_update(t, fn))
                        except RuntimeError:
                            pass
                    time.sleep(0.5)
            except Exception as _e:
                _log_error(f"定时器循环异常 id={t.get('id')}", _e)
                _flush_log()
                t["running"] = False
        
        def do_update(t, fn):
            try:
                t["_pending_update"] = False
                fn(t)
            except Exception:
                pass
        
        return _loop
    def _start_task(self, t, color, time_up_fn, update_fn):
        """启动任务（通用逻辑）"""
        if t["running"] or not t["enabled"] or t.get("_executing"):
            return
        # P0 修复: 启动前清除尚未触发的"自动重置到明天"回调，
        # 防止它与手动重启并存形成双定时循环（同一任务两条线程同时倒计时）
        if t.get("auto_reset_id"):
            try:
                self.root.after_cancel(t["auto_reset_id"])
            except Exception:
                pass
            t["auto_reset_id"] = None
        ts = self._calc_timestamp(t["mode"], t["vars"]["h_spin"], t["vars"]["m_spin"], t["vars"]["cd_spin"])
        if ts is None:
            return
        t["running"] = True
        t["target_ts"] = ts
        t["remaining"] = int(ts - time.time())
        t["thread"] = threading.Thread(target=self._make_loop_fn(t, time_up_fn, update_fn), daemon=True)
        t["thread"].start()
        t["vars"]["act_btn"].config_bg(TEXT_LIGHT); t["vars"]["act_btn"].set_text("暂停")
        update_fn(t)
        self._save_tasks_config()

    def _stop_task(self, t, color):
        """停止任务（通用逻辑）"""
        t["running"] = False
        t["_executing"] = False
        for k in ("update_id", "auto_reset_id"):
            if t.get(k):
                try: self.root.after_cancel(t[k])
                except Exception as _e:
                    pass
                t[k] = None
        t["thread"] = None
        t["vars"]["act_btn"].config_bg(color); t["vars"]["act_btn"].set_text("启动")
        t["vars"]["st_lbl"].config(text="待启动", fg=TEXT_LIGHT)
        self._save_tasks_config()

    def _inline_start_task(self, t, color, time_up_fn, update_fn):
        """外部启动任务（从配置加载时调用，通用逻辑）"""
        if t["running"] or not t["enabled"]:
            return
        # 确保回调不为空（从 task dict 回退取）
        if time_up_fn is None:
            time_up_fn = t.get("_time_up_fn")
        if update_fn is None:
            update_fn = t.get("_update_fn")
        if update_fn is None or time_up_fn is None:
            _log_error("_inline_start_task", "回调函数为空，无法启动任务")
            return
        try:
            if t["mode"] == "fixed":
                h = int(float(t["vars"]["h_spin"].get()))
                m = int(float(t["vars"]["m_spin"].get()))
                target = datetime.now().replace(hour=h, minute=m, second=0, microsecond=0)
                if target <= datetime.now():
                    target += timedelta(days=1)
                ts = target.timestamp()
            else:
                ts = (datetime.now() + timedelta(minutes=int(float(t["vars"]["cd_spin"].get())))).timestamp()
        except (ValueError, TypeError) as e:
            _log_error("_inline_start_task", f"时间解析失败: {e}")
            return
        t["running"] = True; t["target_ts"] = ts
        t["remaining"] = int(ts - time.time())  # 预计算剩余时间，让 update_fn 立刻显示正确倒计时
        _log_info(f"任务启动: id={t.get('id')} 模式={t['mode']} 类型={t.get('type')} target_ts={ts} remaining={t['remaining']}")
        _flush_log()
                # 用局部变量捕获回调，避免闭包问题
        _tu_fn = time_up_fn
        _upd_fn = update_fn
        t["thread"] = threading.Thread(target=self._make_loop_fn(t, _tu_fn, _upd_fn), daemon=True)
        t["thread"].start()
        t["vars"]["act_btn"].config_bg(TEXT_LIGHT)
        t["vars"]["act_btn"].set_text("暂停")
        _upd_fn(t)
        self._save_tasks_config()

    def _auto_reset_task(self, t, color, status_fg):
        """定时定点模式自动重置到明天（通用逻辑）"""
        # 先取消旧的 pending after 回调
        if t.get("auto_reset_id"):
            try: self.root.after_cancel(t["auto_reset_id"])
            except Exception as _e:
                pass
        t["auto_reset_id"] = None
        if not t["enabled"]:
            return
        # P0 修复: 若任务已被手动重启或仍在执行，放弃本次自动重置
        if t["running"] or t.get("_executing"):
            return
        try:
            h, m = int(float(t["vars"]["h_spin"].get())), int(float(t["vars"]["m_spin"].get()))
        except (ValueError, TypeError):
            return
        # P1 修复: 用"今天的目标时刻，若已过则 +1 天"代替"now+1天"，
        # 防止 after 回调跨过午夜后把下一次执行推到后天（漏跑一整天）
        now = datetime.now()
        target = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        t["target_ts"] = target.timestamp()
        t["running"] = True
        t["thread"] = threading.Thread(target=self._make_loop_fn(t, t["_time_up_fn"], t["_update_fn"]), daemon=True)
        t["thread"].start()
        t["vars"]["act_btn"].config_bg(TEXT_LIGHT); t["vars"]["act_btn"].set_text("暂停")
        t["vars"]["st_lbl"].config(text=f"{target.strftime('%m-%d')} {h:02d}:{m:02d}", fg=status_fg)
        self._save_tasks_config()

    def _on_en_toggle_generic(self, task, en_var, color):
        """启用/禁用切换（通用逻辑）"""
        task["enabled"] = en_var.get()
        if not task["enabled"] and task["running"]:
            task["running"] = False
            # 取消 pending after 回调，防止禁用后仍自动重启
            for k in ("update_id", "auto_reset_id"):
                if task.get(k):
                    try: self.root.after_cancel(task[k])
                    except Exception as _e:
                        pass
                    task[k] = None
            task["vars"]["act_btn"].config_bg(color)
            task["vars"]["act_btn"].set_text("启动")
            task["vars"]["st_lbl"].config(text="已禁用", fg=TEXT_LIGHT)

        self._save_tasks_config()

    def _stop_all_generic(self, tasks_list, color):
        """停止指定列表中所有任务（通用逻辑）"""
        for t in tasks_list:
            if t.get("auto_reset_id"):
                try: self.root.after_cancel(t["auto_reset_id"])
                except Exception as _e:
                    pass
                t["auto_reset_id"] = None
            if t["running"]:
                t["running"] = False
                t["vars"]["act_btn"].config_bg(color)
                t["vars"]["act_btn"].set_text("启动")
                t["vars"]["st_lbl"].config(text="已停止", fg=TEXT_LIGHT)

        self._save_tasks_config()

    # ---------- 任务组件（使用共享逻辑） ----------

    def _make_task_row(self, parent, task_id, data, task_type):
        """构建单个定时关闭任务行"""
        task = {
            "id": task_id, "type": task_type,
            "running": False, "thread": None,
            "remaining": 0, "target_ts": 0, "enabled": data.get("enabled", True),
            "mode": data.get("mode", "fixed"), "hour": data.get("hour", 22),
            "minute": data.get("minute", 0), "cd_min": data.get("countdown_min", 30),
            "update_id": None, "auto_reset_id": None, "_pending_update": False,
        }
        color = RED

        def _update_status(t):
            t["_pending_update"] = False
            if not t["enabled"]:
                t["vars"]["st_lbl"].config(text="已禁用", fg=TEXT_LIGHT); return
            if t["running"]:
                rem = t["remaining"]
                h, m, s = rem // 3600, (rem % 3600) // 60, rem % 60
                if t["mode"] == "fixed":
                    ts = datetime.fromtimestamp(t["target_ts"]).strftime("%H:%M")
                    t["vars"]["st_lbl"].config(text=f"{ts} {h:02d}:{m:02d}:{s:02d}", fg=YELLOW)
                else:
                    t["vars"]["st_lbl"].config(text=f"{h:02d}:{m:02d}:{s:02d}", fg=YELLOW)
            else:
                t["vars"]["st_lbl"].config(text="待启动", fg=TEXT_LIGHT)

        def _time_up(t):
            if not t["running"]:
                return
            _log_info(f"定时执行: id={t.get('id')} 类型={t.get('type')}")
            t["running"] = False
            t["_executing"] = True
            t["vars"]["act_btn"].set_text("处理中")
            t["vars"]["st_lbl"].config(text="执行中...", fg=YELLOW)
            self._save_tasks_config()

            should_shutdown = self.shutdown_var.get()
            _log_info(f"定时执行: should_shutdown={should_shutdown}")
            # 定时关闭会把模拟器进程直接杀掉：先解除 MuMu 看护，避免掉线拉起和关机打架
            with self._mumu_watch_lock:
                for _wi in list(self._mumu_watch):
                    self._mumu_watch[_wi] = False
                self._mumu_watch_miss.clear()
            def _on_done(count, success, fail_count, failed_names, _, shutdown_executed):
                _log_info(f"定时执行完成: id={t.get('id')} count={count} success={success} shutdown_executed={shutdown_executed}")
                def _ui():
                    t["_executing"] = False
                    t["vars"]["st_lbl"].config(
                        text=f"完成 {success}/{count}" if count > 0 else "无进程",
                        fg=GREEN if fail_count == 0 else YELLOW)
                    if shutdown_executed:
                        t["vars"]["st_lbl"].config(text="关机中...", fg=RED)
                        t["vars"]["act_btn"].config_bg(color); t["vars"]["act_btn"].set_text("启动")
                    elif t["mode"] == "fixed":
                        # P0 修复: 若执行期间用户已手动重启该任务，跳过自动重置，避免双循环
                        if not t["running"] and not t.get("_executing"):
                            t["auto_reset_id"] = self.root.after(2000, lambda: self._auto_reset_task(t, RED, PRIMARY))
                    self._save_tasks_config()
                self.root.after(0, _ui)
            graceful_kill_async(on_done=_on_done, do_backup=True, do_shutdown=should_shutdown,
                               should_restart=self.restart_var.get(),
                               mumu_vms_dir=self._get_mumu_vms_dir())

        # 存储回调供 _auto_reset_task 使用
        task["_time_up_fn"] = _time_up
        task["_update_fn"] = _update_status

        def _toggle():
            if task.get("_executing"):
                return
            _stop() if task["running"] else _start()

        def _start():
            self._start_task(task, color, _time_up, _update_status)

        def _stop():
            self._stop_task(task, color)

        def _delete():
            if task["running"]:
                _stop()
            task["frame"].destroy()
            for i, t in enumerate(self.shutdown_tasks):
                if t["id"] == task_id:
                    self.shutdown_tasks.pop(i); break
            self._save_tasks_config()

        ui = self._create_task_ui(parent, task, data, color,
                                   on_en_toggle=lambda t, v: self._on_en_toggle_generic(t, v, RED),
                                   on_delete=_delete)
        ui["act_btn"].config(command=_toggle)
        task["vars"] = ui

        # 5秒测试按钮（完全独立，不碰原任务状态）
        def _test_5s():
            # 关机与否完全由「关闭后关机 / 改为重启」两个勾选决定。
            # 这里必须把当前状态说清楚：以前只说"5秒后执行优雅关闭"，
            # 用户没勾"关闭后关机"时会以为测试坏了，其实是本来就不会关机。
            want_restart = bool(self.restart_var.get())
            want_shutdown = bool(self.shutdown_var.get())
            if want_restart and want_shutdown:
                tip = "5 秒后开始关闭模拟器；全部关闭后再重启（重启前有 5 秒可取消）"
            elif want_shutdown:
                tip = "5 秒后开始关闭模拟器；全部关闭后再关机（关机前有 5 秒可取消）"
            elif want_restart:
                tip = "5 秒后只关闭模拟器，不会重启 —— 「关闭后关机」没勾上"
            else:
                tip = "5 秒后只关闭模拟器，不会关机 —— 未勾选「关闭后关机」"
            self._toast("测试-关闭任务", tip, 6000)

            # 测试关闭也会杀掉模拟器进程：解除 MuMu 看护
            with self._mumu_watch_lock:
                for _wi in list(self._mumu_watch):
                    self._mumu_watch[_wi] = False
                self._mumu_watch_miss.clear()

            def _done(c, s, fc, fn, _backup, se):
                if se:
                    tail = "已执行重启" if want_restart else "已执行关机"
                elif want_shutdown or want_restart:
                    tail = "关机/重启未执行"
                else:
                    tail = "未勾选「关闭后关机」，未执行关机"
                self._toast("测试完成", f"进程: {s}/{c} {tail}", 7000)

            self.root.after(5000, lambda: graceful_kill_async(
                on_done=_done,
                do_backup=False,
                do_shutdown=want_shutdown,
                should_restart=want_restart,
                mumu_vms_dir=self._get_mumu_vms_dir(),
            ))
        RoundedButton(ui["row"], text="测试", command=_test_5s,
                      bg=PRIMARY, fg="white",
                      font=("Microsoft YaHei", 9), padx=4, pady=0).pack(side="right", padx=(2, 0))
        return task

    # ---------- 任务管理 ----------

    def _add_task(self, task_type, data=None):
        if data is None:
            data = {}
        tid = self.next_shutdown_id; self.next_shutdown_id += 1
        widget = self._make_task_row(self.shutdown_tasks_frame, tid, data, task_type)
        self.shutdown_tasks.append(widget)
        self._save_tasks_config()

    def _start_all(self, task_type):
        for t in self.shutdown_tasks:
            if t["enabled"] and not t["running"]:
                self._inline_start(t)

    def _inline_start(self, t):
        self._inline_start_task(t, RED, t.get("_time_up_fn"), t.get("_update_fn"))

    def _stop_all(self, task_type):
        self._stop_all_generic(self.shutdown_tasks, RED)

    # ---------- 定时启动任务 ----------

    def _add_launch_task(self, data=None):
        """添加一个定时启动任务"""
        if data is None:
            data = {}
        tid = self.next_launch_id
        self.next_launch_id += 1
        _log_info(f"_add_launch_task: 开始创建 tid={tid}")
        try:
            widget = self._make_launch_task_row(tid, data)
            _log_info("_add_launch_task: _make_launch_task_row 成功")
        except Exception as e:
            _log_error(f"_add_launch_task _make_launch_task_row 异常: {type(e).__name__}: {e}")
            return
        self.launch_tasks.append(widget)
        _log_info(f"_add_launch_task: append 后 launch_tasks 数量={len(self.launch_tasks)}")
        self._save_tasks_config()

    def _make_launch_task_row(self, task_id, data):
        """构建定时启动任务行"""
        inst_names = data.get("instances", [])
        color = GREEN

        task = {
            "id": task_id, "type": "launch",
            "running": False, "thread": None,
            "remaining": 0, "target_ts": 0, "enabled": data.get("enabled", True),
            "mode": data.get("mode", "fixed"), "hour": data.get("hour", 8),
            "minute": data.get("minute", 0), "cd_min": data.get("countdown_min", 30),
            "instances": list(inst_names),
            "update_id": None, "auto_reset_id": None, "_pending_update": False,
        }

        def _update_status(t):
            t["_pending_update"] = False
            if not t["enabled"]:
                t["vars"]["st_lbl"].config(text="已禁用", fg=TEXT_LIGHT); return
            if t["running"]:
                rem = t["remaining"]
                h, m, s = rem // 3600, (rem % 3600) // 60, rem % 60
                if t["mode"] == "fixed":
                    ts = datetime.fromtimestamp(t["target_ts"]).strftime("%H:%M")
                    t["vars"]["st_lbl"].config(text=f"{ts} {h:02d}:{m:02d}:{s:02d}", fg=YELLOW)
                else:
                    t["vars"]["st_lbl"].config(text=f"{h:02d}:{m:02d}:{s:02d}", fg=YELLOW)
            else:
                t["vars"]["st_lbl"].config(text="待启动", fg=TEXT_LIGHT)

        def _time_up(t):
            if not t["running"]:
                _log_info(f"_time_up 跳过: id={t.get('id')} running=False")
                return
            _log_info(f"定时执行(启动): id={t.get('id')} 实例数={len(t.get('instances',[]))}")
            t["running"] = False
            t["_executing"] = True
            t["vars"]["act_btn"].set_text("处理中")
            t["vars"]["st_lbl"].config(text="启动中...", fg=YELLOW)
            self._save_tasks_config()

            instances = t["instances"][:]
            if not instances:
                _log_error(f"_time_up: 无实例 task instances={t.get('instances')}")
                t["vars"]["st_lbl"].config(text="无实例可选", fg=TEXT_LIGHT)
                t["_executing"] = False
                return

            # 区分 LD 和 MuMu 实例
            ld_names = [n for n in instances if not n.startswith("mumu_")]
            mumu_keys = [n for n in instances if n.startswith("mumu_")]

            def _set_status(text, color):
                """工作线程回主线程更新状态标签"""
                try:
                    self.root.after(0, lambda: t["vars"]["st_lbl"].config(text=text, fg=color))
                except Exception:
                    pass

            def _work():
                try:
                    # 读路径：自动检测（不依赖配置文件，跨电脑可用）。
                    # auto_detect_paths / auto_detect_mumu 会全盘遍历并调用 PowerShell，
                    # 放在主线程会把界面卡住几十秒，必须在这里解析。
                    dnconsole = self._ld_paths.get("dnconsole") if self._ld_paths else None
                    mumu_path = self._mumu_path
                    # auto_detect_paths / auto_detect_mumu 会全盘遍历并调用 PowerShell，
                    # 缓存过期后一次可达十几秒：只在本任务真正用到对应模拟器且路径缺失时
                    # 才探测，MuMu-only 任务不再因 dnconsole 缺失而白跑一遍 LD 全量探测
                    _need_ld = bool(ld_names) and not (dnconsole and os.path.isfile(dnconsole))
                    _need_mumu = bool(mumu_keys) and not (mumu_path and os.path.isfile(mumu_path))
                    if _need_ld or _need_mumu:
                        _detected = {}
                        if _need_ld:
                            from ld_instance_manager import auto_detect_paths
                            _detected = auto_detect_paths()
                            dnconsole = _detected.get("dnconsole", "") or dnconsole
                        if _need_mumu:
                            if _detected.get("mumu_manager_path"):
                                mumu_path = _detected["mumu_manager_path"]
                            if not (mumu_path and os.path.isfile(mumu_path)):
                                from ld_instance_manager import auto_detect_mumu
                                info = auto_detect_mumu()
                                if info.get("manager_path"):
                                    mumu_path = info["manager_path"]
                        _log_info(f"_time_up: 自动探测 dnconsole={dnconsole}, mumu_path={mumu_path}")

                    # 仅在有 LD 实例时才需要 dnconsole
                    if ld_names and not (dnconsole and os.path.isfile(dnconsole)):
                        _log_error(f"_time_up: 有 LD 实例({len(ld_names)}个)但 dnconsole 不可用，跳过启动")
                        _set_status("未找到 dnconsole", RED)
                        self.root.after(0, lambda: t.__setitem__("_executing", False))
                        return
                    if ld_names:
                        self._ld_paths["dnconsole"] = dnconsole
                        _log_info(f"_time_up: 路径就绪 dnconsole={dnconsole}")
                    if mumu_path:
                        self._mumu_path = mumu_path
                    _log_info(f"_time_up: 路径确认 ld_names={len(ld_names)}个 mumu_keys={len(mumu_keys)}个 dnconsole={bool(dnconsole)} mumu_path={bool(mumu_path)}")

                    total = len(instances)
                    ok = 0

                    # 读取启动间隔（LD 和 MuMu 共用；读镜像值，工作线程不碰 Tk 变量）
                    _interval = self._read_launch_interval()

# LDPlayer
                    if ld_names:
                        results = staggered_launch(
                            dnconsole, ld_names, interval_seconds=_interval,
                            on_status=lambda s: self.root.after(0, lambda: t["vars"]["st_lbl"].config(text=s[:30], fg=YELLOW)),
                        )
                        ok += sum(1 for _, s, _ in results if s)

                    # MuMu（间隔放在实例之间而非最后一个之后，避免收尾白等一个周期）
                    # 错峰下发启动后并行校验就绪；未就绪自动重启重试，直到落定
                    if mumu_keys and mumu_path:
                        from ld_instance_manager import launch_mumu_instances_verified
                        _mumu_idx = []
                        for k in mumu_keys:
                            try:
                                _mumu_idx.append(int(k.replace("mumu_", "")))
                            except ValueError:
                                pass
                        if _mumu_idx:
                            with self._mumu_watch_lock:
                                self._mumu_watch_verify.update(_mumu_idx)

                            def _on_mu_status(s):
                                self.root.after(0, lambda: t["vars"]["st_lbl"].config(text=str(s)[:30], fg=YELLOW))

                            _verify = self._read_launch_verify()
                            if _verify.get("enabled", True):
                                _res = launch_mumu_instances_verified(
                                    mumu_path, _mumu_idx, stagger=_interval,
                                    timeout=_verify.get("timeout", 300),
                                    max_retries=_verify.get("retries", 2),
                                    on_status=_on_mu_status)
                            else:
                                # 校验关闭：保持旧版行为，只下发启动
                                from ld_instance_manager import launch_mumu_instance
                                _res = {}
                                for _mi, _i in enumerate(_mumu_idx):
                                    if _mi:
                                        time.sleep(_interval)
                                    try:
                                        _ok, _msg = launch_mumu_instance(mumu_path, _i)
                                        _res[_i] = {"ok": bool(_ok), "msg": _msg, "stage": "no_verify"}
                                    except Exception as _e_mu:
                                        _res[_i] = {"ok": False, "msg": str(_e_mu), "stage": "exception"}
                            with self._mumu_watch_lock:
                                for _i, _r in _res.items():
                                    self._mumu_watch_verify.discard(_i)
                                    # 无论成败都记为“期望运行”，掉线交给看护兜底（带冷却与防抖）
                                    self._mumu_watch[_i] = True
                                    if _r.get("ok"):
                                        ok += 1
                                        _log_info(f"_time_up _work: MuMu {_i} 已就绪")
                                    else:
                                        _log_error(f"_time_up _work: MuMu {_i} 启动校验失败: {_r.get('msg')}")

                    def _ui():
                        t["_executing"] = False
                        t["vars"]["st_lbl"].config(
                            text=f"完成 {ok}/{total}", fg=GREEN if ok == total else YELLOW)
                        self._scan_and_display_instances()
                        if t["mode"] == "fixed":
                            # P0 修复: 执行期间用户已手动重启则跳过自动重置，避免双循环
                            if not t["running"] and not t.get("_executing"):
                                t["auto_reset_id"] = self.root.after(2000, lambda: self._autoreset_launch(t))
                        self._save_tasks_config()
                    self.root.after(0, _ui)
                except Exception as _e_w:
                    _log_error(f"_time_up _work 异常: {_e_w}")
                    _flush_log()
                    self.root.after(0, lambda: t["vars"]["st_lbl"].config(text="启动异常", fg=RED))
                    self.root.after(0, lambda: t.__setitem__("_executing", False))

            threading.Thread(target=_work, daemon=True).start()

        # 存储回调供 _autoreset_launch 使用
        task["_time_up_fn"] = _time_up
        task["_update_fn"] = _update_status

        def _toggle():
            if task.get("_executing"):
                return
            _stop() if task["running"] else _start()

        def _start():
            if task["running"] or not task["enabled"]:
                return
            if not task["instances"]:
                self._toast("定时启动", "请先点击「选择实例」勾选要启动的实例")
                return
            self._start_task(task, color, _time_up, _update_status)

        def _stop():
            self._stop_task(task, color)

        def _delete():
            if task["running"]:
                _stop()

            task["frame"].destroy()
            for i, t in enumerate(self.launch_tasks):
                if t["id"] == task_id:
                    self.launch_tasks.pop(i); break
            self._save_tasks_config()

        _inst_btn_ref = [None]

        def _make_extra(row):
            inst_btn = RoundedButton(row, text=f"选择实例 ({len(task['instances'])})",
                                     command=lambda: self._pick_instances(task, inst_btn),
                                     bg=GREEN, fg="white", font=self.f_small,
                                     padx=6, pady=1)
            inst_btn.pack(side="left", padx=(4, 0))
            _inst_btn_ref[0] = inst_btn
            return inst_btn

        ui = self._create_task_ui(self.launch_tasks_frame, task, data, color,
                                   on_en_toggle=lambda t, v: self._on_en_toggle_generic(t, v, GREEN),
                                   on_delete=_delete,
                                   make_extra_widget=_make_extra)
        ui["act_btn"].config(command=_toggle)
        task["vars"] = ui
        if not inst_names:
            task["vars"]["st_lbl"].config(text="需要实例", fg=YELLOW)
        if _inst_btn_ref[0]:
            task["vars"]["inst_btn"] = _inst_btn_ref[0]

        # 5秒测试按钮（完全独立，不碰原任务状态）
        def _test_5s():
            instances = task.get("instances", [])
            if not instances:
                self._toast("测试-启动", "请先选择实例", 3000)
                return
            self._toast("测试-启动", f"5秒后启动 {len(instances)} 个实例", 3000)
            self.root.after(5000, lambda: self._exec_test_launch(instances))
        RoundedButton(ui["row"], text="测试", command=_test_5s,
                      bg=PRIMARY, fg="white",
                      font=("Microsoft YaHei", 9), padx=4, pady=0).pack(side="right", padx=(2, 0))
        return task

    def _pick_instances(self, task, btn):
        """弹出实例选择对话框（含 LDPlayer + MuMu）"""
        if not self._instances and not self._mumu_instances:
            messagebox.showinfo("提示", "未检测到实例，请先扫描")
            return

        total = len(self._instances or []) + len(self._mumu_instances or [])
        # 窗口高度按实例数自适应，最小 300，最大 520
        height = min(max(300, total * 44 + 120), 520)

        win = tk.Toplevel(self.root)
        win.title("选择实例")
        win.geometry(f"380x{height}")
        win.minsize(380, 300)
        win.configure(bg=BG)
        win.transient(self.root)
        win.grab_set()

        tk.Label(win, text="勾选要启动的实例:", font=self.f_sec,
                 bg=BG, fg=TEXT).pack(pady=(8, 4))

        f = tk.Frame(win, bg=BG)
        f.pack(fill="both", expand=True, padx=12)

        # Canvas + 滚动条
        canvas = tk.Canvas(f, bg=CARD, highlightthickness=1,
                           highlightbackground=BORDER, yscrollincrement=1)
        sb = ttk.Scrollbar(f, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=CARD)

        def _set_dialog_sr(e=None, c=canvas):
            try:
                b = c.bbox("all")
                if b:
                    c.configure(scrollregion=b)
            except Exception:
                pass

        def _set_dialog_width(event, c=canvas):
            try:
                c.itemconfigure("inner", width=event.width)
            except Exception:
                pass

        inner.bind("<Configure>", _set_dialog_sr)
        canvas.bind("<Configure>", _set_dialog_width)
        canvas.create_window((0, 0), window=inner, anchor="nw", tags="inner")
        canvas.configure(yscrollcommand=sb.set)

        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # 交给全局滚轮分发：旧的本地绑定在鼠标悬停于勾选行上时不生效
        # （Tk 事件不会从子控件冒泡到父 Frame），是"滚轮时灵时不灵"的根源
        canvas._scroll_canvas = canvas
        inner._scroll_canvas = canvas

        vars_dict = {}

        # LDPlayer 实例
        if self._instances:
            tk.Label(inner, text="  雷电模拟器", font=("Microsoft YaHei", 9, "bold"),
                     bg=CARD, fg=PRIMARY, anchor="w").pack(fill="x", padx=8, pady=(4, 1))
            for inst in self._instances:
                checked = inst['name'] in task['instances']
                var = tk.BooleanVar(value=checked)
                display = inst['name']
                summary = get_instance_summary(inst.get('settings', {}))
                if summary.get('name'):
                    display = f"{inst['name']} ({summary['name']})"
                cb = tk.Checkbutton(inner, text=display, variable=var,
                                    bg=CARD, fg=TEXT, activebackground=CARD,
                                    selectcolor=CARD, anchor="w")
                cb.pack(fill="x", padx=8, pady=1)
                vars_dict[inst['name']] = var

        # MuMu 实例
        if self._mumu_instances:
            tk.Frame(inner, bg=BORDER, height=1).pack(fill="x", padx=8, pady=2)
            tk.Label(inner, text="  MuMu 模拟器", font=("Microsoft YaHei", 9, "bold"),
                     bg=CARD, fg=ACCENT, anchor="w").pack(fill="x", padx=8, pady=(2, 1))
            for inst in self._mumu_instances:
                inst_key = f"mumu_{inst['index']}"
                checked = inst_key in task['instances']
                var = tk.BooleanVar(value=checked)
                display = f"MuMu-{inst['index']} {inst['name']}"
                cb = tk.Checkbutton(inner, text=display, variable=var,
                                    bg=CARD, fg=TEXT, activebackground=CARD,
                                    selectcolor=CARD, anchor="w")
                cb.pack(fill="x", padx=8, pady=1)
                vars_dict[inst_key] = var

        def _confirm():
            selected = [name for name, var in vars_dict.items() if var.get()]
            if not selected:
                messagebox.showinfo("提示", "请至少选一个实例")
                return
            task['instances'] = selected
            btn.set_text(f"选择实例 ({len(selected)})")
            self._save_tasks_config()
            win.destroy()

        RoundedButton(win, text="确定", command=_confirm,
                      bg=GREEN, fg="white", font=("Microsoft YaHei", 9),
                      padx=16).pack(pady=(6, 10))

    def _start_all_launch(self):
        """全部启动所有定时启动任务"""
        started = 0
        for t in self.launch_tasks:
            if t["enabled"] and not t["running"]:
                if not t.get("instances"):
                    _log_info(f"全部启动：任务 id={t.get('id')} 无实例，跳过")
                    continue
                self._inline_start_launch(t)
                started += 1
                _log_info(f"全部启动：任务 id={t.get('id')} 已调用启动")
        if started == 0:
            _log_info("全部启动：没有可启动的任务（全部无实例或已在运行）")

    def _inline_start_launch(self, t):
        if t["running"] or not t["enabled"]:
            return
        if not t.get("instances"):
            return  # 无实例时静默跳过，不弹窗阻塞
        self._inline_start_task(t, GREEN, t.get("_time_up_fn"), t.get("_update_fn"))
    def _autoreset_launch(self, t):
        self._auto_reset_task(t, GREEN, YELLOW)

    def _exec_test_launch(self, instances):
        """5s测试启动：直接启动选中的实例（LDPlayer + MuMu）"""
        import threading as _th
        def _work():
            try:
                ld_names = [n for n in instances if not n.startswith("mumu_")]
                mumu_keys = [n for n in instances if n.startswith("mumu_")]
                total = len(instances)
                succ = 0

                # ---- 自动探测路径（与 _time_up 一致，不依赖后台线程是否完成）----
                dnconsole = self._ld_paths.get("dnconsole") if self._ld_paths else None
                mumu_path = self._mumu_path
                if (not dnconsole or not os.path.isfile(dnconsole)) \
                   or (mumu_keys and (not mumu_path or not os.path.isfile(mumu_path))):
                    from ld_instance_manager import auto_detect_paths, auto_detect_mumu
                    _detected = auto_detect_paths()
                    if not dnconsole or not os.path.isfile(dnconsole):
                        dnconsole = _detected.get("dnconsole", "") or dnconsole
                    if mumu_keys and (not mumu_path or not os.path.isfile(mumu_path)):
                        mumu_path = _detected.get("mumu_manager_path", "") or mumu_path
                    if mumu_keys and (not mumu_path or not os.path.isfile(mumu_path)):
                        info = auto_detect_mumu()
                        if info.get("manager_path"):
                            mumu_path = info["manager_path"]

                # LDPlayer
                if ld_names:
                    from ld_instance_manager import staggered_launch
                    if dnconsole and os.path.isfile(dnconsole):
                        self._ld_paths["dnconsole"] = dnconsole
                        results = staggered_launch(dnconsole, ld_names, interval_seconds=5)
                        succ += sum(1 for _, ok, _ in results if ok)
                    else:
                        for _ in ld_names:
                            _log_error("测试启动: dnconsole 不可用，跳过 LDPlayer 实例")

                # MuMu：与定时启动一致，走就绪校验 + 失败自动重启
                if mumu_keys and mumu_path:
                    self._mumu_path = mumu_path
                    from ld_instance_manager import launch_mumu_instances_verified
                    _mumu_idx = []
                    for k in mumu_keys:
                        try:
                            _mumu_idx.append(int(k.replace("mumu_", "")))
                        except ValueError:
                            pass
                    if _mumu_idx:
                        with self._mumu_watch_lock:
                            self._mumu_watch_verify.update(_mumu_idx)
                        _verify = self._read_launch_verify()
                        _res = launch_mumu_instances_verified(
                            mumu_path, _mumu_idx, stagger=3,
                            timeout=_verify.get("timeout", 300),
                            max_retries=_verify.get("retries", 2),
                            on_status=lambda s: self.root.after(0, lambda: self.launch_status_var.set(str(s)[:40])))
                        with self._mumu_watch_lock:
                            for _i, _r in _res.items():
                                self._mumu_watch_verify.discard(_i)
                                self._mumu_watch[_i] = True
                                if _r.get("ok"):
                                    succ += 1
                                else:
                                    _log_error(f"测试启动 MuMu {_i} 校验失败: {_r.get('msg')}")

                fail = total - succ
                self.root.after(0, lambda: self._toast(
                    "测试完成", f"启动: {succ}/{total} 个实例" + (f" 失败{fail}" if fail else ""), 5000))
            except Exception as e:
                _log_error(f"测试启动异常: {e}")
                self.root.after(0, lambda e=e: self._toast("测试失败", str(e)[:60], 5000))
        _th.Thread(target=_work, daemon=True).start()

    def _stop_all_launch(self):
        """停止所有定时启动任务"""
        self._stop_all_generic(self.launch_tasks, GREEN)

    # ---------- 立即关闭（原有按钮，使用优雅关闭） ----------

    def _on_kill_now(self):
        procs = list(self._emu_procs_cache)
        if not procs:
            messagebox.showinfo("提示", "未检测到模拟器进程。")
            return

        # 立即设标记，防止快速双击绕过守卫
        if self._shutdown_running:
            self._kill_status_var.set("关闭中，请勿重复点击")
            return
        self._shutdown_running = True

        should_shutdown = self.shutdown_var.get()
        # 直接执行，不再弹确认框
        # 立即关闭是主动行为：解除 MuMu 看护，避免被重新拉起
        with self._mumu_watch_lock:
            for _wi in list(self._mumu_watch):
                self._mumu_watch[_wi] = False
            self._mumu_watch_miss.clear()

        graceful_kill_async(
            on_done=lambda count, success, fail_count, failed_names, backup_msg, shutdown_executed: None if self._destroyed else self.root.after(0, lambda: self._on_kill_done(
                count, success, fail_count, failed_names, backup_msg, shutdown_executed)),
            do_backup=True,
            do_shutdown=should_shutdown,
            should_restart=self.restart_var.get(),
            mumu_vms_dir=self._get_mumu_vms_dir(),
        )

    def _on_kill_done(self, count, success, fail_count, failed_names, backup_msg, shutdown_executed):
        """关闭模拟器完成后的回调"""
        self._shutdown_running = False
        if count == 0:
            return
        msg = f"已关闭 {success}/{count} 个模拟器"
        if fail_count > 0:
            msg += f"\n{fail_count} 个失败: {', '.join(failed_names[:5])}"
        if backup_msg:
            msg += f"\n{backup_msg}"
        self._kill_status_var.set(msg)

    def _on_auto_start_toggle(self):
        enable = self.auto_start_var.get()
        ok, err = set_auto_start(enable)
        if not ok:
            messagebox.showerror("设置失败", f"开机自启动设置失败：\n{err}")
            self.auto_start_var.set(not enable)

    # ---------- 模拟器扫描 ----------

    def _start_scan_loop(self):
        self._trigger_scan()
        # 定期扫描改为后台执行，不阻塞主线程
        # 取消旧 timer 后再注册新 timer，防止叠加
        if hasattr(self, 'scan_timer_id') and self.scan_timer_id:
            try:
                self.root.after_cancel(self.scan_timer_id)
            except Exception as _e:
                pass
        self.scan_timer_id = self.root.after(30000, self._start_scan_loop)

    def _trigger_scan(self):
        if self._destroyed or self._emu_scan_pending:
            return
        self._emu_scan_pending = True
        scan_emulators_in_background(self._on_scan_result)

    def _on_scan_result(self, procs):
        if self._destroyed:
            self._emu_scan_pending = False
            return
        # 调度到主线程赋值，避免后台线程写共享变量
        try:
            self.root.after(0, lambda p=procs: self._on_scan_result_ui(p))
        except RuntimeError:
            # 主循环已退出（应用正在关闭）：放弃结果并复位标志
            self._emu_scan_pending = False

    def _on_scan_result_ui(self, procs):
        """在主线程接收扫描结果"""
        try:
            self._emu_procs_cache = procs
        except Exception as _e:
            pass
        finally:
            self._emu_scan_pending = False

    # ---------- 关机由任务触发，无需独立方法 ----------

    # ---------- 配置持久化 ----------

    def _save_tasks_config(self):
        # 加载保护：初始化完成前不保存，防止覆盖已有配置
        if not getattr(self, '_config_loaded', False):
            return
        with self._config_save_lock:
            self._save_tasks_config_inner()

    def _save_tasks_config_inner(self):
        try:
            config = load_tool_config()
            shutdown_data = []
            for t in self.shutdown_tasks:
                try:
                    try:
                        hour = int(float(t["vars"]["h_spin"].get()))
                        minute = int(float(t["vars"]["m_spin"].get()))
                        cd = int(float(t["vars"]["cd_spin"].get()))
                    except Exception:
                        hour = t.get("hour", 0)
                        minute = t.get("minute", 0)
                        cd = t.get("cd_min", 30)
                    shutdown_data.append({
                        "mode": t["mode"],
                        "hour": hour,
                        "minute": minute,
                        "countdown_min": cd,
                        "enabled": t["en_var"].get(),
                    })
                except Exception as e:
                    _log_error(f"_save_tasks_config 关闭任务异常: task_id={t.get('id')} {type(e).__name__}: {e}")
            launch_data = []
            for t in self.launch_tasks:
                try:
                    try:
                        hour = int(float(t["vars"]["h_spin"].get()))
                        minute = int(float(t["vars"]["m_spin"].get()))
                        cd = int(float(t["vars"]["cd_spin"].get()))
                    except Exception:
                        hour = t.get("hour", 8)
                        minute = t.get("minute", 0)
                        cd = t.get("cd_min", 30)
                    launch_data.append({
                        "mode": t["mode"],
                        "hour": hour,
                        "minute": minute,
                        "countdown_min": cd,
                        "enabled": t["en_var"].get(),
                        "instances": list(t.get("instances", [])),
                    })
                except Exception as e:
                    _log_error(f"_save_tasks_config 启动任务异常: task_id={t.get('id')} {type(e).__name__}: {e}")
            # 始终写入任务数据
            config["shutdown_tasks"] = shutdown_data
            config["launch_tasks"] = launch_data
            config["auto_launch"] = self.auto_launch_var.get()
            config["auto_launch_instances"] = list(self._auto_launch_instances)
            config["shutdown_always"] = self.shutdown_var.get()
            config["restart_always"] = self.restart_var.get()
            # 启动校验/看护设置（读镜像值，工作线程调用也安全）
            verify = getattr(self, "_verify_cache", None)
            if verify:
                config["launch_verify_enabled"] = bool(verify.get("enabled", True))
                config["launch_verify_timeout"] = int(verify.get("timeout", 300))
                config["launch_verify_retries"] = int(verify.get("retries", 2))
                config["mumu_watchdog"] = bool(verify.get("watchdog", True))
            _log_info(f"_save_tasks_config: 关闭={len(shutdown_data)}个 启动={len(launch_data)}个")

            # 保护：保存时确保 paths 不被擦除（按钮路径用 self._ld_paths，定时器读 config）
            if self._ld_paths:
                config.setdefault("paths", {})
                config["paths"].update(self._ld_paths)
            if self._mumu_path:
                config["mumu_manager_path"] = self._mumu_path
            save_tool_config(config)
        except Exception as e:
            _log_error(f"_save_tasks_config_inner 整体异常: {type(e).__name__}: {e}")

    def _load_tasks_config(self):
        config = load_tool_config()
        # 注意：这里不能设 _config_loaded = True，否则加载过程中的
        # _save_tasks_config 会用空数据覆盖配置文件
        shutdown_data = config.get("shutdown_tasks", None)
        if shutdown_data is not None:
            for td in shutdown_data:
                self._add_task("shutdown", td)
        launch_data = config.get("launch_tasks", None)
        if launch_data is not None:
            for td in launch_data:
                self._add_launch_task(td)
        self.auto_launch_var.set(config.get("auto_launch", False))
        self.shutdown_var.set(config.get("shutdown_always", True))
        self.restart_var.set(config.get("restart_always", False))
        # 启动校验/看护设置（UI 已在 _build_ui_v2 建好，这里直接回填）
        try:
            if hasattr(self, "_verify_cache"):
                self._verify_cache["enabled"] = bool(config.get("launch_verify_enabled", True))
                try:
                    self._verify_cache["timeout"] = max(60, min(900, int(config.get("launch_verify_timeout", 300))))
                except (ValueError, TypeError):
                    pass
                try:
                    self._verify_cache["retries"] = max(0, min(5, int(config.get("launch_verify_retries", 2))))
                except (ValueError, TypeError):
                    pass
                self._verify_cache["watchdog"] = bool(config.get("mumu_watchdog", True))
                # 回填 UI 控件（trace 回调会再次触发保存，有 _config_loaded 保护，无碍）
                self.launch_verify_var.set(self._verify_cache["enabled"])
                self.verify_timeout_var.set(str(self._verify_cache["timeout"]))
                self.verify_retries_var.set(str(self._verify_cache["retries"]))
                self.mumu_watchdog_var.set(self._verify_cache["watchdog"])
        except Exception as e:
            _log_error(f"回填启动校验设置失败: {e}")
        for t in self.shutdown_tasks:
            if t["enabled"] and t["mode"] == "fixed":
                self._inline_start(t)
        for t in self.launch_tasks:
            if t["enabled"] and t["mode"] == "fixed" and t.get("instances"):
                self._inline_start_launch(t)

    def _toast(self, title, message, duration=3000):
        """右下角自动消失的通知（不阻塞操作）。

        只维护一个通知窗口：复用同一个 Toplevel 并重置计时。
        旧实现每次新建一个置顶无边框窗口，批量操作时几个通知会同时叠在
        屏幕右下角把画面盖住，而且无边框窗口不进任务栏、没有标题栏，
        想关都关不掉，只能干等它自己消失。
        """
        # 工作线程调用时必须回到主线程再建窗口，否则非主线程操作 Tk 会死锁
        if threading.current_thread() is not threading.main_thread():
            try:
                self.root.after(0, lambda: self._toast(title, message, duration))
            except Exception as _e:
                _log_error("_toast 回到主线程失败", _e)
            return
        try:
            win = getattr(self, '_toast_win', None)
            if win is None or not win.winfo_exists():
                win = tk.Toplevel(self.root)
                win.overrideredirect(True)
                win.attributes("-topmost", True)
                win.configure(bg=BORDER)
                body = tk.Frame(win, bg=TOAST_BG)
                body.pack(fill="both", expand=True, padx=1, pady=1)
                title_lbl = tk.Label(body, font=("Microsoft YaHei", 10, "bold"),
                                     bg=TOAST_TITLE_BG, fg=TOAST_FG, padx=12, pady=5,
                                     anchor="w")
                title_lbl.pack(fill="x")
                msg_lbl = tk.Label(body, font=("Microsoft YaHei", 9),
                                   bg=TOAST_BG, fg=TOAST_SUB_FG, padx=12, pady=9,
                                   anchor="w", justify="left")
                msg_lbl.pack(fill="x")
                # 点一下就能收起来，不必等它自己消失
                for wgt in (win, body, title_lbl, msg_lbl):
                    wgt.bind("<Button-1>", lambda e: self._hide_toast())
                self._toast_win = win
                self._toast_title = title_lbl
                self._toast_msg = msg_lbl
            self._toast_title.configure(text=title)
            self._toast_msg.configure(text=message)

            # 定位到右下角
            win.update_idletasks()
            sw = win.winfo_screenwidth()
            sh = win.winfo_screenheight()
            ww = win.winfo_reqwidth()
            wh = win.winfo_reqheight()
            win.geometry(f"+{sw-ww-20}+{sh-wh-60}")
            win.deiconify()
            win.lift()

            # 计时器排在与取消同一个控件（root）上，避免跨控件 after_cancel
            if getattr(self, '_toast_timer', None):
                try:
                    self.root.after_cancel(self._toast_timer)
                except Exception:
                    pass
            self._toast_timer = self.root.after(max(500, int(duration)), self._hide_toast)
        except Exception as _e:
            _log_error("[TOAST]", _e)  # toast 失败不影响主流程

    def _hide_toast(self):
        """收起通知窗口（保留实例，下次直接复用）"""
        self._toast_timer = None
        win = getattr(self, '_toast_win', None)
        if win is not None:
            try:
                win.withdraw()
            except Exception:
                pass

    def _init_instance_manager(self):
        """初始化实例管理器：加载保存路径，缺失时自动搜索"""
        self._load_auto_launch_instances()
        saved = load_tool_config()
        ld_paths = saved.get("paths", {})
        mumu_path = saved.get("mumu_manager_path", "")

        # 配置迁移：旧版 dnconsole 路径不存在时自动找 ldconsole
        if ld_paths.get("ld_path"):
            old_console = ld_paths.get("dnconsole", "")
            if old_console and not os.path.isfile(old_console):
                new_console = _find_ldconsole(ld_paths["ld_path"])
                if new_console:
                    ld_paths["dnconsole"] = new_console
                    saved["paths"] = ld_paths
                    save_tool_config(saved)

        # 检查保存的路径是否有效
        has_ld = ld_paths.get("ld_path") and bool(_find_ldconsole(ld_paths["ld_path"]))
        has_mumu = mumu_path and os.path.isfile(mumu_path)

        if has_ld:
            self._ld_paths = ld_paths
            self.ld_path_var.set(ld_paths["ld_path"])
            self.ld_path_entry.config(fg=TEXT)
        if has_mumu:
            self._mumu_path = mumu_path
            self.mumu_path_var.set(mumu_path)
            self.mumu_path_entry.config(fg=TEXT)

        # 路径完整则延迟扫描（窗口先显示，实例列表后加载，秒开不卡主线程）
        if has_ld and has_mumu:
            self.root.after(50, self._scan_and_display_instances)
        else:
            def _work():
                try:
                    # 统一调用 auto_detect_paths()（进程→注册表→快捷方式→磁盘遍历）
                    from ld_instance_manager import auto_detect_paths
                    detected = auto_detect_paths()
                    # 必须回到主线程写 Tk 控件和变量，工作线程直接操作会死锁
                    self.root.after(0, lambda d=detected: self._apply_detected_paths(d))
                except Exception as _e:
                    _log_error("自动探测模拟器路径失败", _e)
                self.root.after(0, self._save_all_paths)
                self.root.after(0, self._scan_and_display_instances)
            threading.Thread(target=_work, daemon=True).start()

    def _save_all_paths(self):
        """保存 LDPlayer 和 MuMu 路径到内存（不写入配置文件，跨电脑可用）"""
        # 路径仅在内存中，不写入 config JSON
        _log_info(f"路径已保存到内存: LDPlayer路径={bool(self._ld_paths)}, MuMu路径={bool(self._mumu_path)}")

    def _on_launch_interval_changed(self, *_args):
        """Spinbox 变化时刷新镜像值（主线程回调）"""
        try:
            self._launch_interval_cache = max(0, int(self.launch_interval_var.get()))
        except (ValueError, TypeError):
            pass

    def _read_launch_interval(self, default=5):
        """读取启动间隔秒数。工作线程也能安全调用（读的是镜像值而非 Tk 变量）"""
        value = getattr(self, '_launch_interval_cache', default)
        if not isinstance(value, int) or value < 0:
            return default
        return value

    def _on_verify_setting_changed(self, *_args):
        """启动校验/看护设置变化：刷新镜像值并持久化（_save_tasks_config 自带加载保护）"""
        cache = getattr(self, "_verify_cache", None)
        if cache is None:
            return
        try:
            cache["timeout"] = max(60, min(900, int(float(self.verify_timeout_var.get()))))
        except (ValueError, TypeError):
            pass
        try:
            cache["retries"] = max(0, min(5, int(float(self.verify_retries_var.get()))))
        except (ValueError, TypeError):
            pass
        try:
            cache["enabled"] = bool(self.launch_verify_var.get())
            cache["watchdog"] = bool(self.mumu_watchdog_var.get())
        except Exception:
            pass
        self._save_tasks_config()

    def _read_launch_verify(self):
        """读取启动校验设置。工作线程也能安全调用（读的是镜像 dict 而非 Tk 变量）"""
        return dict(getattr(self, "_verify_cache",
                            {"enabled": True, "timeout": 300, "retries": 2, "watchdog": True}))

    def _validate_ld_path(self, raw_path):
        """验证并保存 LDPlayer 路径"""
        path = raw_path.strip().strip('"').strip("'")
        _log_info(f"[DEBUG] _validate_ld_path 收到: [{raw_path}] => [{path}]")
        if not path:
            _log_info("[DEBUG] 路径为空")
            return False
        if not os.path.isdir(path):
            _log_error(f"[DEBUG] 目录不存在: {path}")
            return False
        console = _find_ldconsole(path)
        _log_info(f"[DEBUG] _find_ldconsole 返回: {console}")
        if not console:
            _log_info("[DEBUG] 没找到命令行工具")
            return False
        paths = {
            "ld_path": path,
            "dnconsole": console,
            "multiplayer_path": None,
            "dnmultiplayerex": None,
            "vms_config_dir": None,
        }
        vms = os.path.join(path, "vms", "config")
        if os.path.isdir(vms):
            paths["vms_config_dir"] = vms
            _log_info(f"[DEBUG] vms_config_dir = {vms}")
        else:
            _log_error(f"[DEBUG] vms/config 目录不存在: {vms}")
        mp = os.path.join(os.path.dirname(path), "ldmutiplayer")
        if os.path.isdir(mp):
            paths["multiplayer_path"] = mp
            paths["dnmultiplayerex"] = os.path.join(mp, "dnmultiplayerex.exe")
            # 只有 LDPlayer 目录下没有 vms/config 才用多开器的
            if not paths.get("vms_config_dir"):
                vms2 = os.path.join(mp, "vms", "config")
                if os.path.isdir(vms2):
                    paths["vms_config_dir"] = vms2
        self._ld_paths = paths
        self.ld_path_var.set(path)
        self.ld_path_entry.config(fg=TEXT)
        self._save_all_paths()
        _log_info("[DEBUG] 路径保存成功，准备刷新实例")
        try:
            self._scan_and_display_instances()
            _log_info("[DEBUG] 刷新实例完成")
        except Exception as e:
            _log_error(f"[DEBUG] 刷新实例异常: {e}")
        return True

    def _validate_mumu_path(self, raw_path):
        """验证并保存 MuMuManager.exe 路径"""
        path = raw_path.strip().strip('"').strip("'").strip()
        _log_error(f"[MUMU] 收到路径: [{raw_path}] => [{path}]")
        if not path:
            _log_error("[MUMU] 路径为空")
            return False
        # 目录和 exe 都接受：用户通常只有安装目录，exe 的位置/名字随版本会变
        from ld_instance_manager import resolve_mumu_manager
        resolved = resolve_mumu_manager(path)
        _log_error(f"[MUMU] 解析结果: {resolved}")
        if not resolved:
            _log_error("[MUMU] 验证失败: 该路径下找不到 MuMuManager.exe")
            return False
        path = resolved
        self._mumu_path = path
        self.mumu_path_var.set(path)
        self.mumu_path_entry.config(fg=TEXT)
        self._save_all_paths()
        _log_error("[MUMU] 保存成功，准备刷新实例")
        try:
            self._scan_and_display_instances()
            _log_error("[MUMU] 刷新完成")
        except Exception as e:
            _log_error(f"[MUMU] 刷新异常: {e}")
        return True

    def _on_ld_path_enter(self):
        """LDPlayer 路径输入框回车/失焦处理"""
        raw = self.ld_path_var.get()
        ok = self._validate_ld_path(raw)
        if ok:
            self.ld_path_entry.config(fg=TEXT)
        else:
            if self._ld_paths.get("ld_path"):
                self.ld_path_var.set(self._ld_paths["ld_path"])
            else:
                self.ld_path_var.set("")
                self.ld_path_entry.config(fg=TEXT_LIGHT)
            _log_error(f"LD路径验证失败: [{raw}]")

    def _on_mumu_path_enter(self):
        """MuMu 路径输入框回车/失焦处理"""
        raw = self.mumu_path_var.get()
        ok = self._validate_mumu_path(raw)
        if ok:
            self.mumu_path_entry.config(fg=TEXT)
        else:
            if self._mumu_path:
                self.mumu_path_var.set(self._mumu_path)
            else:
                self.mumu_path_var.set("")
                self.mumu_path_entry.config(fg=TEXT_LIGHT)
            _log_error(f"MuMu路径验证失败: [{raw}]")

    def _manual_select_ld_path(self):
        """手动选择 LDPlayer 安装目录"""
        path = filedialog.askdirectory(title="选择 LDPlayer 安装目录")
        if not path:
            return
        console = _find_ldconsole(path)
        if not console:
            messagebox.showerror("错误", "所选目录中未找到 ldconsole.exe 或 dnconsole.exe\n请选择 LDPlayer 安装目录（如 D:\\E\\LDPlayer9）")
            return
        paths = {
            "ld_path": path,
            "dnconsole": console,
            "multiplayer_path": None,
            "dnmultiplayerex": None,
            "vms_config_dir": None,
        }
        vms_cfg = os.path.join(path, "vms", "config")
        if os.path.isdir(vms_cfg):
            paths["vms_config_dir"] = vms_cfg
        else:
            # 也可能是多开器模式
            mp = os.path.join(os.path.dirname(path), "ldmutiplayer")
            if os.path.isdir(mp):
                paths["multiplayer_path"] = mp
                paths["dnmultiplayerex"] = os.path.join(mp, "dnmultiplayerex.exe")
                vms_cfg2 = os.path.join(mp, "vms", "config")
                if os.path.isdir(vms_cfg2):
                    paths["vms_config_dir"] = vms_cfg2
        self._ld_paths = paths
        self.ld_path_var.set(path)
        self.ld_path_entry.config(fg=TEXT)
        self._save_all_paths()
        self._scan_and_display_instances()

    def _manual_select_mumu_path(self):
        """手动选择 MuMu 安装目录

        让用户钻进 nx_main 去挑 MuMuManager.exe 是不合理的：那个 exe 的
        位置和名字会随版本变，而安装目录才是稳定的。所以选文件夹，
        再由 resolve_mumu_manager 自己定位 exe。
        """
        path = filedialog.askdirectory(
            title="选择 MuMu 模拟器安装目录（例如 …\\MuMu Player 12）")
        if not path:
            return
        from ld_instance_manager import resolve_mumu_manager
        exe = resolve_mumu_manager(path)
        if not exe:
            messagebox.showerror(
                "错误",
                "在所选目录下没找到 MuMuManager.exe。\n\n"
                "请选择 MuMu 的安装目录（里面应该有 nx_main 子目录），\n"
                f"当前选择：{path}")
            return
        self._set_mumu_path(exe)
        self._save_all_paths()
        self._scan_and_display_instances()

    def _get_mumu_vms_dir(self):
        """从 _mumu_path 计算 MuMu vms 目录（找不到时按版本无关的候选列表再找一次）"""
        if not self._mumu_path:
            return None
        mgr_dir = os.path.dirname(self._mumu_path)
        install_dir = os.path.dirname(mgr_dir)
        vms = os.path.join(install_dir, "vms")
        if os.path.isdir(vms):
            return vms
        # 实例可能放在别处（例如「文档」下的 MuMu 目录）
        from ld_instance_manager import find_mumu_vms_dirs
        dirs = find_mumu_vms_dirs(self._mumu_path, install_dir)
        return dirs[0] if dirs else None

    def _set_mumu_path(self, path):
        """主线程更新 MuMu 路径（变量 + 输入框 + 内存缓存）"""
        if not path:
            return
        self._mumu_path = path
        if hasattr(self, 'mumu_path_var'):
            self.mumu_path_var.set(path)
        if hasattr(self, 'mumu_path_entry'):
            self.mumu_path_entry.config(fg=TEXT)

    def _refresh_instances(self):
        """刷新实例列表：重新扫描实例 + 尝试补全缺失路径"""
        self._scan_and_display_instances()
        # MuMu 路径未设置时再查一次快捷方式。find_emulator_from_shortcuts 会调
        # PowerShell（超时 15 秒），必须放后台线程，否则点一下卡 15 秒。
        if self._mumu_path and os.path.isfile(self._mumu_path):
            return
        if getattr(self, '_shortcut_search_running', False):
            return
        self._shortcut_search_running = True

        def _search():
            try:
                sc = find_emulator_from_shortcuts()
                found = sc.get("mumu_manager") if sc else None
                if found and os.path.isfile(found):
                    def _apply(p=found):
                        self._set_mumu_path(p)
                        self._save_all_paths()
                        self._scan_and_display_instances()
                    self.root.after(0, _apply)
            except Exception as _e:
                _log_error("通过快捷方式查找 MuMu 失败", _e)
            finally:
                self._shortcut_search_running = False

        threading.Thread(target=_search, daemon=True).start()

    def _schedule_rescan(self, delay_ms=500):
        """延迟重建实例列表。

        旧实现每次都是裸 after(500, ...)，连续点几个按钮就会排队多次
        「整表销毁 + 重建」，界面明显发顿。这里先取消上一次尚未触发的请求。
        """
        if self._destroyed:
            return
        pending = getattr(self, '_rescan_timer_id', None)
        if pending:
            try:
                self.root.after_cancel(pending)
            except Exception:
                pass
        try:
            self._rescan_timer_id = self.root.after(delay_ms, self._rescan_now)
        except Exception:
            self._rescan_timer_id = None

    def _rescan_now(self):
        self._rescan_timer_id = None
        self._scan_and_display_instances()

    def _scan_and_display_instances(self):
        """扫描并同时显示 LDPlayer + MuMu 实例（扫描在后台线程，UI 重建在主线程）"""
        # 防重入：如果正在扫描中，跳过本次调用
        if getattr(self, '_scanning_instances', False):
            return
        self._scanning_instances = True
        # ---- 路径缺失 → 异步检测（不阻塞主线程）----
        vms_cfg = self._ld_paths.get("vms_config_dir")
        if (not vms_cfg or not self._mumu_path) and not getattr(self, '_path_search_running', False):
            self._path_search_running = True
            def _search():
                try:
                    from ld_instance_manager import auto_detect_paths
                    detected = auto_detect_paths()
                    self.root.after(0, lambda: self._apply_detected_paths(detected))
                finally:
                    self._path_search_running = False
            threading.Thread(target=_search, daemon=True).start()

        # P0 修复: scan_instances/check_running_instances/scan_mumu_instances
        # 内部调用 dnconsole / MuMuManager 子进程，同步执行会冻结 UI 1-3 秒，
        # 移入后台线程执行，完成后回主线程重建列表
        _ld_paths_snap = dict(self._ld_paths) if self._ld_paths else {}
        _mumu_path_snap = self._mumu_path
        root_after = self.root.after

        def _work():
            ld_instances, mumu_instances = [], []
            try:
                vms = _ld_paths_snap.get("vms_config_dir")
                if vms:
                    ld_instances = scan_instances(vms)
                    check_running_instances(ld_instances, _ld_paths_snap.get("dnconsole"))
                if _mumu_path_snap and os.path.isfile(_mumu_path_snap):
                    mumu_instances = scan_mumu_instances(_mumu_path_snap)
            except Exception as _e:
                _log_error(f"实例扫描异常: {_e}")
                ld_instances, mumu_instances = [], []
            try:
                root_after(0, lambda: self._display_instances(ld_instances, mumu_instances))
            except RuntimeError:
                self._scanning_instances = False

        threading.Thread(target=_work, daemon=True).start()

    def _display_instances(self, ld_instances, mumu_instances):
        """在主线程用扫描结果重建实例列表 UI"""
        try:
            self._instances = ld_instances
            self._mumu_instances = mumu_instances

            # 内容没变就不重建：每 30 秒一次的扫描不该让整个列表闪一下
            signature = (
                tuple((i.get('name'), bool(i.get('running')),
                       get_instance_summary(i.get('settings', {})).get('name', ''))
                      for i in ld_instances),
                tuple((i.get('index'), i.get('name'), bool(i.get('running')))
                      for i in mumu_instances),
            )
            if signature == self._inst_signature and self.inst_rows_frame.winfo_children():
                return
            self._inst_signature = signature

            # ---- 无闪烁重建：隐藏→重建→显示 ----
            self.inst_rows_frame.pack_forget()
            for w in self.inst_rows_frame.winfo_children():
                w.destroy()

            self._inst_vars = []
            has_any = bool(ld_instances or mumu_instances)

            def _vendor_header(text, color, buttons):
                """厂商分组头：浅灰条 + 名称 + 该组的批量操作"""
                hdr = tk.Frame(self.inst_rows_frame, bg=CARD_SUBTLE)
                hdr.pack(fill="x", pady=(0, 1))
                tk.Label(hdr, text=text, font=self.f_small, bg=CARD_SUBTLE,
                         fg=color, padx=10, pady=5).pack(side="left")
                for label, cmd, vari in buttons:
                    RoundedButton(hdr, text=label, command=cmd, bg=SLATE,
                                  variant=vari, font=self.f_small, padx=8, pady=1
                                  ).pack(side="right", padx=(4, 6), pady=3)

            def _status_cell(parent, running):
                """状态列：小圆点 + 文字，比整块彩色标签清爽"""
                cell = tk.Frame(parent, bg=CARD, width=80, height=22)
                cell.pack(side="left")
                cell.pack_propagate(False)
                dot = tk.Frame(cell, bg=GREEN if running else TEXT_LIGHT,
                               width=7, height=7)
                dot.pack(side="left", padx=(2, 6))
                dot.pack_propagate(False)
                tk.Label(cell, text="运行中" if running else "已停止",
                         font=self.f_small, bg=CARD,
                         fg=GREEN if running else TEXT_LIGHT,
                         anchor="w").pack(side="left")

            def _row(parent, display_name, info_text, running, on_launch, on_stop, inst):
                row = tk.Frame(parent, bg=CARD)
                row.pack(fill="x")
                var = tk.BooleanVar(value=inst['name'] in self._auto_launch_instances)
                tk.Checkbutton(row, variable=var, bg=CARD, activebackground=CARD,
                               selectcolor=CARD, width=3,
                               command=self._save_auto_launch_instances
                               ).pack(side="left", padx=(8, 0), pady=4)
                self._inst_vars.append((var, inst))

                tk.Label(row, text=display_name, font=self.f_small, bg=CARD,
                         fg=TEXT, width=18, anchor="w").pack(side="left")
                tk.Label(row, text=info_text, font=("Consolas", 9), bg=CARD,
                         fg=TEXT_SUB, width=18, anchor="w").pack(side="left")
                _status_cell(row, running)

                RoundedButton(row, text="停止", command=on_stop, bg=RED,
                              variant="outline-danger", font=self.f_small,
                              padx=8, pady=1
                              ).pack(side="right", padx=(4, 10))
                RoundedButton(row, text="启动", command=on_launch, bg=GREEN,
                              variant="outline-success", font=self.f_small,
                              padx=8, pady=1
                              ).pack(side="right")
                # 行分隔线
                tk.Frame(parent, bg=BORDER, height=1).pack(fill="x")

            if not has_any:
                tk.Label(self.inst_rows_frame, text="未检测到实例，点击「扫描」重试",
                         font=self.f_small, bg=CARD, fg=TEXT_SUB,
                         pady=16).pack(fill="x")
            else:
                # >>> LDPlayer 实例 <<<
                if ld_instances:
                    _vendor_header("雷电模拟器", PRIMARY, [
                        ("关闭全部", self._on_ld_shutdown_all, "outline-danger"),
                        ("启动全部", self._on_ld_launch_all, "outline-success"),
                    ])
                    for inst in ld_instances:
                        summary = get_instance_summary(inst['settings'])
                        root_mark = "Y" if summary['root'] else "N"
                        display_name = inst['name']
                        if summary['name']:
                            display_name = f"{inst['name']} ({summary['name']})"
                        inst_name = inst['name']
                        _row(
                            self.inst_rows_frame, display_name,
                            f"{summary['cpu']}核 {summary['memory']}M Root:{root_mark}",
                            inst['running'],
                            lambda n=inst_name: self._on_ld_launch_one(n),
                            lambda n=inst_name: self._on_ld_stop_one(n),
                            inst,
                        )

                # >>> MuMu 实例 <<<
                if mumu_instances:
                    _vendor_header("MuMu 模拟器", ACCENT, [
                        ("关闭全部", self._on_mumu_shutdown_all, "outline-danger"),
                        ("启动全部", self._on_mumu_launch_all, "outline-success"),
                        ("修复管理器", self._mumu_fix_manager_ui, "outline"),
                        ("诊断", self._mumu_diagnose, "outline"),
                    ])
                    for inst in mumu_instances:
                        idx = inst['index']
                        _row(
                            self.inst_rows_frame, f"MuMu-{idx} {inst['name']}",
                            f"{inst.get('cpu', '?')}核 "
                            f"{_format_mumu_memory(inst.get('memory', '?'))} "
                            f"Root:{'Y' if inst.get('root') else 'N'}",
                            inst['running'],
                            lambda i=idx: self._on_mumu_launch_one(i),
                            lambda i=idx: self._on_mumu_shutdown_one(i),
                            inst,
                        )

            self.inst_rows_frame.pack(fill="x")



            if not self._startup_launch_done:
                self.root.after(500, self._auto_launch_on_startup)
        finally:
            self._scanning_instances = False

    def _get_selected_instances(self):
        """获取勾选的实例名列表"""
        if not hasattr(self, '_inst_vars') or not self._inst_vars:
            return []
        return [inst['name'] for var, inst in self._inst_vars if var.get()]

    def _save_auto_launch_instances(self):
        """保存自启动实例列表"""
        self._auto_launch_instances = set(self._get_selected_instances())
        config = load_tool_config()
        config["auto_launch_instances"] = list(self._auto_launch_instances)
        save_tool_config(config)

    def _load_auto_launch_instances(self):
        """加载自启动实例列表"""
        config = load_tool_config()
        self._auto_launch_instances = set(config.get("auto_launch_instances", []))
        return self._auto_launch_instances

    def _auto_launch_on_startup(self):
        """软件启动时自动启动勾选的实例
        策略：仅当实例配置文件丢失或损坏时从快照恢复，配置正常则直接启动
        关闭前自动保存"最后状态"快照，确保有关机恢复点
        """
        if self._startup_launch_done:
            return
        self._startup_launch_done = True
        if not self.auto_launch_var.get():
            return
        if not self._auto_launch_instances:
            return

        # 分离 LDPlayer 和 MuMu 实例
        selected_ld = [name for name in self._auto_launch_instances
                       if any(inst['name'] == name for inst in self._instances)]
        selected_mumu = [name for name in self._auto_launch_instances
                         if any(inst['name'] == name for inst in self._mumu_instances)]

        if not selected_ld and not selected_mumu:
            return

        try:
            interval = self._read_launch_interval()
        except ValueError:
            interval = 5

        def _work():
            # ---- LDPlayer 自启动 ----
            if selected_ld:
                dnconsole = self._ld_paths.get("dnconsole")
                if dnconsole and os.path.isfile(dnconsole):
                    vms_cfg = self._ld_paths.get("vms_config_dir")
                    if vms_cfg and os.path.isdir(vms_cfg):
                        # 检查所有勾选实例的配置文件是否完好
                        config_ok = True
                        for name in selected_ld:
                            cfg_path = os.path.join(vms_cfg, f"{name}.config")
                            if not os.path.isfile(cfg_path):
                                config_ok = False
                                break
                            try:
                                with open(cfg_path, 'r', encoding='utf-8') as f:
                                    cfg = json.load(f)
                                if not cfg or not isinstance(cfg, dict):
                                    config_ok = False
                                    break
                            except Exception:
                                config_ok = False
                                break

                        if not config_ok:
                            self.root.after(0, lambda: self.launch_status_var.set("配置异常，正在从快照恢复..."))
                            mp_cfg = None
                            mp = self._ld_paths.get("multiplayer_path")
                            if mp:
                                mp_cfg = os.path.join(mp, "vms", "config")
                            snapshots = list_snapshots(SNAPSHOT_DIR)
                            if snapshots:
                                latest = snapshots[0]
                                count, msg = restore_snapshot(latest['path'], vms_cfg, mp_cfg, mumu_vms_dir=self._get_mumu_vms_dir())
                                self.root.after(0, lambda s=msg: self.launch_status_var.set(f"已恢复: {s}"))
                                time.sleep(1)
                        else:
                            self.root.after(0, lambda: self.launch_status_var.set("配置正常，跳过恢复"))

                    self.root.after(0, lambda: self.launch_status_var.set(f"正在启动 {len(selected_ld)} 个实例..."))
                    results = staggered_launch(
                        dnconsole, selected_ld, interval,
                        on_status=lambda t: self.root.after(0, lambda: self.launch_status_var.set(t)),
                    )
                    ok = sum(1 for _, s, _ in results if s)
                    self.root.after(0, lambda: self.launch_status_var.set(f"自启动完成 {ok}/{len(results)}"))

            # ---- MuMu 自启动（错峰启动 + 就绪校验 + 失败自动重启）----
            if selected_mumu:
                self.root.after(0, lambda: self.launch_status_var.set(f"正在启动 {len(selected_mumu)} 个 MuMu 实例..."))
                _mumu_idx = [inst['index'] for name in selected_mumu
                             for inst in self._mumu_instances if inst.get('name') == name]
                ok = 0
                if _mumu_idx:
                    with self._mumu_watch_lock:
                        self._mumu_watch_verify.update(_mumu_idx)
                    _verify = self._read_launch_verify()
                    if _verify.get("enabled", True):
                        from ld_instance_manager import launch_mumu_instances_verified
                        _res = launch_mumu_instances_verified(
                            self._mumu_path, _mumu_idx, stagger=interval,
                            timeout=_verify.get("timeout", 300),
                            max_retries=_verify.get("retries", 2))
                    else:
                        from ld_instance_manager import launch_mumu_instance
                        _res = {}
                        for _mi, _i in enumerate(_mumu_idx):
                            if _mi:
                                time.sleep(interval)
                            try:
                                _ok, _msg = launch_mumu_instance(self._mumu_path, _i)
                                _res[_i] = {"ok": bool(_ok), "msg": _msg, "stage": "no_verify"}
                            except Exception as _e_mu:
                                _res[_i] = {"ok": False, "msg": str(_e_mu), "stage": "exception"}
                    ok = sum(1 for _r in _res.values() if _r.get("ok"))
                    with self._mumu_watch_lock:
                        for _i in _mumu_idx:
                            self._mumu_watch_verify.discard(_i)
                            self._mumu_watch[_i] = True
                    for _i, _r in _res.items():
                        if not _r.get("ok"):
                            _log_error(f"MuMu 自启动校验失败: idx={_i} {_r.get('msg')}")
                self.root.after(0, lambda: self.launch_status_var.set(f"MuMu 自启动完成 {ok}/{len(selected_mumu)}"))

            self.root.after(0, self._scan_and_display_instances)

        threading.Thread(target=_work, daemon=True).start()

    def _edit_instance_settings(self):
        """编辑选中实例的设置"""
        selected = self._get_selected_instances()
        if not selected:
            messagebox.showinfo("提示", "请先勾选要编辑的实例")
            return
        if len(selected) > 1:
            messagebox.showinfo("提示", "请只勾选一个实例进行编辑")
            return

        inst_name = selected[0]
        inst = None
        # 先查 LDPlayer 实例
        for i in self._instances:
            if i['name'] == inst_name:
                inst = i
                break
        # 没找到则查 MuMu 实例（按 index 匹配）
        if not inst:
            for i in self._mumu_instances:
                if str(i.get('index', '')) == inst_name or i.get('name') == inst_name:
                    inst = i
                    break
        if not inst:
            return

        self._open_settings_editor(inst)

    def _open_settings_editor(self, inst):
        """打开设置编辑窗口"""
        # MuMu 实例：从 vm_config.json 读取/写入
        is_mumu = ('settings' not in inst or not inst.get('settings')
                   or 'config_path' not in inst or not inst.get('config_path'))
        if is_mumu:
            # 定位实例的 configs 目录（实例目录名带引擎版本，按实例号查，不拼死名字）
            cfg_dir = None
            if self._mumu_path:
                from ld_instance_manager import find_mumu_instance_dir
                inst_dir = find_mumu_instance_dir(inst['index'], self._mumu_path)
                if inst_dir:
                    candidate = os.path.join(inst_dir, "configs")
                    if os.path.isdir(candidate):
                        cfg_dir = candidate
            if not cfg_dir:
                messagebox.showinfo("提示", "找不到 MuMu 实例配置目录")
                return

            # 读取各配置文件
            vm_path = os.path.join(cfg_dir, "vm_config.json")
            shell_path = os.path.join(cfg_dir, "shell_config.json")
            extra_path = os.path.join(cfg_dir, "extra_config.json")

            vm = {}
            shell = {}
            extra = {}
            try:
                with open(vm_path, 'r', encoding='utf-8') as f:
                    vm = json.load(f).get("vm", {})
            except Exception:
                pass
            try:
                with open(shell_path, 'r', encoding='utf-8') as f:
                    shell = json.load(f)
            except Exception:
                pass
            try:
                with open(extra_path, 'r', encoding='utf-8') as f:
                    extra = json.load(f)
            except Exception:
                pass

            # 从 shell_config 读取分辨率/帧率/DPI
            renderer = shell.get("renderer", {})
            shell_res = renderer.get("resolution", {})
            res_w = str(int(float(shell_res.get("width", 1920))))
            res_h = str(int(float(shell_res.get("height", 1080))))
            res_dpi = str(int(float(shell_res.get("dpi", 280))))
            fps_val = str(int(float(renderer.get("fps_limit", renderer.get("fps_limit_real", 60)))))

            # 从 extra_config 读取设备名
            dev_name = extra.get("playerName", inst.get('name', ''))

            # 从 vm_config 读取 CPU/内存/Root
            cpu_val = str(vm.get("cpu", inst.get('cpu', "4")))
            mem_gb = vm.get("memory", inst.get('memory', "4"))
            try:
                mem_mb = int(float(str(mem_gb)) * 1024)
            except (ValueError, TypeError):
                mem_mb = 4096
            root_val = str(vm.get("root", "false")).lower() == "true"

            win = tk.Toplevel(self.root)
            win.title(f"MuMu-{inst['index']} {inst['name']}")
            win.geometry("440x500")
            win.configure(bg=BG)
            win.transient(self.root)
            win.grab_set()

            tk.Label(win, text=f"MuMu-{inst['index']} {inst['name']}", font=self.f_sec,
                     bg=BG, fg=TEXT).pack(pady=(12, 8))

            form = tk.Frame(win, bg=BG, padx=20)
            form.pack(fill="x")

            fields = {}

            # 分辨率
            tk.Label(form, text="分辨率:", font=("Microsoft YaHei", 10),
                     bg=BG, fg=TEXT, width=10, anchor="w").grid(row=0, column=0, pady=4, sticky="w")
            res_frame = tk.Frame(form, bg=BG)
            res_frame.grid(row=0, column=1, pady=4, sticky="w")
            w_var = tk.StringVar(value=res_w)
            h_var = tk.StringVar(value=res_h)
            tk.Entry(res_frame, textvariable=w_var, width=6, font=("Consolas", 10),
                     bg=INPUT_BG, fg=TEXT, relief="solid", bd=1).pack(side="left")
            tk.Label(res_frame, text="x", bg=BG, fg=TEXT).pack(side="left", padx=2)
            tk.Entry(res_frame, textvariable=h_var, width=6, font=("Consolas", 10),
                     bg=INPUT_BG, fg=TEXT, relief="solid", bd=1).pack(side="left")
            fields['resolution'] = (w_var, h_var)

            # DPI
            tk.Label(form, text="DPI:", font=("Microsoft YaHei", 10),
                     bg=BG, fg=TEXT, width=10, anchor="w").grid(row=1, column=0, pady=4, sticky="w")
            dpi_var = tk.StringVar(value=res_dpi)
            tk.Entry(form, textvariable=dpi_var, width=10, font=("Consolas", 10),
                     bg=INPUT_BG, fg=TEXT, relief="solid", bd=1).grid(
                row=1, column=1, pady=4, sticky="w")
            fields['dpi'] = dpi_var

            # CPU
            row = 2
            tk.Label(form, text="CPU核心:", font=("Microsoft YaHei", 10),
                     bg=BG, fg=TEXT, width=10, anchor="w").grid(row=row, column=0, pady=4, sticky="w")
            cpu_var = tk.StringVar(value=cpu_val)
            tk.Spinbox(form, from_=1, to=16, textvariable=cpu_var, width=8,
                       font=("Consolas", 10), bg=INPUT_BG, fg=TEXT).grid(row=row, column=1, pady=4, sticky="w")
            fields['cpu'] = cpu_var

            # 内存：vm_config.json 存的是 GB（如 "6.000000"），显示为 MB
            row = 3
            tk.Label(form, text="内存(MB):", font=("Microsoft YaHei", 10),
                     bg=BG, fg=TEXT, width=10, anchor="w").grid(row=row, column=0, pady=4, sticky="w")
            mem_var = tk.StringVar(value=str(mem_mb))
            tk.Spinbox(form, from_=256, to=16384, increment=256, textvariable=mem_var, width=8,
                       font=("Consolas", 10), bg=INPUT_BG, fg=TEXT).grid(row=row, column=1, pady=4, sticky="w")
            fields['memory'] = mem_var

            # Root
            row = 4
            root_var = tk.BooleanVar(value=root_val)
            tk.Checkbutton(form, text="Root 权限", variable=root_var,
                           font=("Microsoft YaHei", 10), bg=BG, fg=TEXT,
                           selectcolor=CARD, activebackground=BG
                           ).grid(row=row, column=0, columnspan=2, pady=4, sticky="w")
            fields['root'] = root_var

            # 帧率
            row = 6
            tk.Label(form, text="帧率:", font=("Microsoft YaHei", 10),
                     bg=BG, fg=TEXT, width=10, anchor="w").grid(row=row, column=0, pady=4, sticky="w")
            fps_var = tk.StringVar(value=fps_val)
            ttk.Combobox(form, textvariable=fps_var, values=["20","30","60","72","120","144","240"],
                         width=8, font=("Consolas", 10), state="readonly").grid(
                row=row, column=1, pady=4, sticky="w")
            fields['fps'] = fps_var

            # 设备名
            row = 7
            tk.Label(form, text="设备名:", font=("Microsoft YaHei", 10),
                     bg=BG, fg=TEXT, width=10, anchor="w").grid(row=row, column=0, pady=4, sticky="w")
            name_var = tk.StringVar(value=dev_name)
            tk.Entry(form, textvariable=name_var, width=20, font=("Consolas", 10),
                     bg=INPUT_BG, fg=TEXT, relief="solid", bd=1).grid(
                row=row, column=1, pady=4, sticky="w")
            fields['dev_name'] = name_var

            # ADB 端口（只读）
            row = 8
            tk.Label(form, text="ADB端口:", font=("Microsoft YaHei", 10),
                     bg=BG, fg=TEXT, width=10, anchor="w").grid(row=row, column=0, pady=4, sticky="w")
            from ld_instance_manager import get_mumu_adb_port
            adb_port = get_mumu_adb_port(inst['index'])
            tk.Label(form, text=str(adb_port), font=("Consolas", 10),
                     bg=BG_LIGHT, fg=TEXT_SUB, anchor="w", padx=4).grid(
                row=row, column=1, pady=4, sticky="w")

            def _save_mumu():
                if inst['running']:
                    messagebox.showwarning("警告", "实例正在运行，请先关闭再修改")
                    return
                try:
                    # 保存 vm_config.json（CPU/内存/Root）
                    with open(vm_path, 'r', encoding='utf-8') as f:
                        cfg = json.load(f)
                    vm_new = cfg.get("vm", {})
                    vm_new["cpu"] = int(fields['cpu'].get())
                    vm_new["memory"] = f"{float(fields['memory'].get()) / 1024:.6f}"
                    vm_new["root"] = "true" if fields['root'].get() else "false"
                    cfg["vm"] = vm_new
                    with open(vm_path, 'w', encoding='utf-8') as f:
                        json.dump(cfg, f, ensure_ascii=False, indent=2)
                    # 保存 shell_config.json（分辨率/DPI/帧率）
                    with open(shell_path, 'r', encoding='utf-8') as f:
                        shell_cfg = json.load(f)
                    renderer = shell_cfg.get("renderer", {})
                    res = renderer.get("resolution", {})
                    res["width"] = f"{float(fields['resolution'][0].get()):.6f}"
                    res["height"] = f"{float(fields['resolution'][1].get()):.6f}"
                    res["dpi"] = f"{float(fields['dpi'].get()):.6f}"
                    renderer["resolution"] = res
                    renderer["fps_limit"] = fields['fps'].get()
                    renderer["fps_limit_real"] = fields['fps'].get()
                    shell_cfg["renderer"] = renderer
                    with open(shell_path, 'w', encoding='utf-8') as f:
                        json.dump(shell_cfg, f, ensure_ascii=False, indent=2)
                    # 保存 extra_config.json（设备名）
                    with open(extra_path, 'r', encoding='utf-8') as f:
                        extra_cfg = json.load(f)
                    extra_cfg["playerName"] = fields['dev_name'].get()
                    with open(extra_path, 'w', encoding='utf-8') as f:
                        json.dump(extra_cfg, f, ensure_ascii=False, indent=2)
                    messagebox.showinfo("成功", f"MuMu-{inst['index']} 设置已保存")
                    win.destroy()
                    self._scan_and_display_instances()
                except Exception as e:
                    messagebox.showerror("错误", f"保存失败: {e}")

            btn_frame = tk.Frame(win, bg=BG)
            btn_frame.pack(fill="x", padx=20, pady=12)
            RoundedButton(btn_frame, text="保存", command=_save_mumu,
                          bg=GREEN, fg="white", font=("Microsoft YaHei", 10, "bold"),
                          padx=16).pack(side="left", padx=(0, 8))
            RoundedButton(btn_frame, text="取消", command=win.destroy,
                          bg=TEXT_LIGHT, fg="white", font=("Microsoft YaHei", 10),
                          padx=16).pack(side="left")
            return

        # LDPlayer 实例编辑（原有逻辑）
        win = tk.Toplevel(self.root)
        win.title(f"编辑 - {inst['name']}")
        win.geometry("440x500")
        win.configure(bg=BG)
        win.transient(self.root)
        win.grab_set()

        settings = inst['settings']
        summary = get_instance_summary(settings)

        tk.Label(win, text=f"实例: {inst['name']}", font=self.f_sec,
                 bg=BG, fg=TEXT).pack(pady=(12, 8))

        form = tk.Frame(win, bg=BG, padx=20)
        form.pack(fill="x")

        fields = {}

        # 分辨率
        tk.Label(form, text="分辨率:", font=("Microsoft YaHei", 10),
                 bg=BG, fg=TEXT, width=10, anchor="w").grid(row=0, column=0, pady=4, sticky="w")
        res_frame = tk.Frame(form, bg=BG)
        res_frame.grid(row=0, column=1, pady=4, sticky="w")
        res_str = summary.get('resolution', '') or ''
        if 'x' in res_str and res_str not in ('?x?', 'x', ''):
            res_parts = res_str.split('x')
            w_val, h_val = res_parts[0], res_parts[1]
        else:
            w_val, h_val = '720', '1280'
        w_var = tk.StringVar(value=str(w_val))
        h_var = tk.StringVar(value=str(h_val))
        tk.Entry(res_frame, textvariable=w_var, width=6, font=("Consolas", 10),
                 bg=INPUT_BG, fg=TEXT, relief="solid", bd=1).pack(side="left")
        tk.Label(res_frame, text="x", bg=BG, fg=TEXT).pack(side="left", padx=2)
        tk.Entry(res_frame, textvariable=h_var, width=6, font=("Consolas", 10),
                 bg=INPUT_BG, fg=TEXT, relief="solid", bd=1).pack(side="left")
        fields['resolution'] = (w_var, h_var)

        # DPI
        tk.Label(form, text="DPI:", font=("Microsoft YaHei", 10),
                 bg=BG, fg=TEXT, width=10, anchor="w").grid(row=1, column=0, pady=4, sticky="w")
        dpi_var = tk.StringVar(value=str(settings.get('advancedSettings.resolutionDpi', 240)))
        tk.Entry(form, textvariable=dpi_var, width=10, font=("Consolas", 10),
                 bg=INPUT_BG, fg=TEXT, relief="solid", bd=1).grid(
            row=1, column=1, pady=4, sticky="w")
        fields['dpi'] = dpi_var

        # CPU
        tk.Label(form, text="CPU核心:", font=("Microsoft YaHei", 10),
                 bg=BG, fg=TEXT, width=10, anchor="w").grid(row=2, column=0, pady=4, sticky="w")
        cpu_var = tk.StringVar(value=str(summary['cpu']))
        tk.Spinbox(form, from_=1, to=8, textvariable=cpu_var, width=8,
                   font=("Consolas", 10), bg=INPUT_BG, fg=TEXT).grid(row=2, column=1, pady=4, sticky="w")
        fields['cpu'] = cpu_var

        # 内存
        tk.Label(form, text="内存(MB):", font=("Microsoft YaHei", 10),
                 bg=BG, fg=TEXT, width=10, anchor="w").grid(row=3, column=0, pady=4, sticky="w")
        mem_var = tk.StringVar(value=str(summary['memory']))
        tk.Spinbox(form, from_=256, to=8192, increment=256, textvariable=mem_var, width=8,
                   font=("Consolas", 10), bg=INPUT_BG, fg=TEXT).grid(row=3, column=1, pady=4, sticky="w")
        fields['memory'] = mem_var

        # Root
        root_var = tk.BooleanVar(value=summary['root'])
        tk.Checkbutton(form, text="Root 权限", variable=root_var,
                       font=("Microsoft YaHei", 10), bg=BG, fg=TEXT,
                       selectcolor=CARD, activebackground=BG
                       ).grid(row=4, column=0, columnspan=2, pady=4, sticky="w")
        fields['root'] = root_var

        # 自动启动
        autorun_var = tk.BooleanVar(value=summary['auto_run'])
        tk.Checkbutton(form, text="开机自动启动", variable=autorun_var,
                       font=("Microsoft YaHei", 10), bg=BG, fg=TEXT,
                       selectcolor=CARD, activebackground=BG
                       ).grid(row=5, column=0, columnspan=2, pady=4, sticky="w")
        fields['auto_run'] = autorun_var

        # 帧率
        tk.Label(form, text="帧率:", font=("Microsoft YaHei", 10),
                 bg=BG, fg=TEXT, width=10, anchor="w").grid(row=6, column=0, pady=4, sticky="w")
        fps_var = tk.StringVar(value=str(summary['fps']))
        ttk.Combobox(form, textvariable=fps_var, values=["20", "30", "60", "120"],
                     width=8, font=("Consolas", 10), state="readonly").grid(
            row=6, column=1, pady=4, sticky="w")
        fields['fps'] = fps_var

        # 设备名
        tk.Label(form, text="设备名:", font=("Microsoft YaHei", 10),
                 bg=BG, fg=TEXT, width=10, anchor="w").grid(row=7, column=0, pady=4, sticky="w")
        name_var = tk.StringVar(value=summary['name'])
        tk.Entry(form, textvariable=name_var, width=20, font=("Consolas", 10),
                 bg=INPUT_BG, fg=TEXT, relief="solid", bd=1).grid(
            row=7, column=1, pady=4, sticky="w")
        fields['dev_name'] = name_var

        def _save():
            if inst['running']:
                messagebox.showwarning("警告", "实例正在运行中，请先关闭再修改设置")
                return
            try:
                new_settings = dict(settings)
                new_settings['advancedSettings.resolution'] = {
                    "width": int(fields['resolution'][0].get()),
                    "height": int(fields['resolution'][1].get()),
                }
                new_settings['basicSettings.width'] = int(fields['resolution'][0].get())
                new_settings['basicSettings.height'] = int(fields['resolution'][1].get())
                new_settings['advancedSettings.resolutionDpi'] = int(fields['dpi'].get())
                new_settings['advancedSettings.cpuCount'] = int(fields['cpu'].get())
                new_settings['advancedSettings.memorySize'] = int(fields['memory'].get())
                new_settings['basicSettings.rootMode'] = fields['root'].get()
                new_settings['basicSettings.autoRun'] = fields['auto_run'].get()
                new_settings['basicSettings.fps'] = int(fields['fps'].get())
                new_settings['statusSettings.playerName'] = fields['dev_name'].get()

                ok, msg = write_instance_config(inst['config_path'], new_settings)
                if ok:
                    messagebox.showinfo("成功", f"{inst['name']} 设置已保存")
                    win.destroy()
                    self._scan_and_display_instances()
                else:
                    messagebox.showerror("失败", msg)
            except Exception as e:
                messagebox.showerror("错误", f"保存失败: {str(e)}")

        btn_frame = tk.Frame(win, bg=BG)
        btn_frame.pack(fill="x", padx=20, pady=12)
        RoundedButton(btn_frame, text="保存", command=_save,
                      bg=GREEN, fg="white", font=("Microsoft YaHei", 10, "bold"),
                      padx=16).pack(side="left", padx=(0, 8))
        RoundedButton(btn_frame, text="取消", command=win.destroy,
                      bg=TEXT_LIGHT, fg="white", font=("Microsoft YaHei", 10),
                      padx=16).pack(side="left")

    def _save_snapshot(self):
        """保存配置快照。

        路径探测（可能全盘遍历 + PowerShell）和文件拷贝都很慢，
        旧实现整段跑在主线程，点击后界面直接僵死，现全部移入后台线程。
        """
        if getattr(self, '_snapshot_busy', False):
            return
        self._snapshot_busy = True
        self._toast("保存快照", "正在保存，请稍候…", 2000)

        ld_paths_snap = dict(self._ld_paths) if self._ld_paths else {}
        mumu_path_snap = self._mumu_path
        mumu_vms_snap = self._get_mumu_vms_dir()

        def _work():
            try:
                vms_cfg = ld_paths_snap.get("vms_config_dir")
                mp = ld_paths_snap.get("multiplayer_path")
                mumu_path = mumu_path_snap
                # 路径不全时自动探测（不依赖配置文件，跨电脑可用）
                if not vms_cfg or not mp or not mumu_path:
                    from ld_instance_manager import auto_detect_paths
                    detected = auto_detect_paths()
                    if not vms_cfg and detected.get("vms_config_dir"):
                        vms_cfg = detected["vms_config_dir"]
                    if not mp and detected.get("multiplayer_path"):
                        mp = detected["multiplayer_path"]
                    if not mumu_path and detected.get("mumu_manager_path"):
                        mumu_path = detected["mumu_manager_path"]
                        self.root.after(0, lambda p=mumu_path: self._set_mumu_path(p))
                mp_cfg = str(_Path(mp) / "vms" / "config") if mp else None

                snap_dir, msg = save_snapshot(vms_cfg, mp_cfg, SNAPSHOT_DIR,
                                              mumu_vms_dir=mumu_vms_snap)
                if snap_dir:
                    _log_info(f"保存快照成功: {msg}")
                    self.root.after(0, lambda m=msg: self._toast("保存成功", m))
                else:
                    _log_error(f"保存快照失败: vms_cfg={vms_cfg} mp_cfg={mp_cfg} msg={msg}")
                    self.root.after(0, lambda m=msg: self._toast("保存失败", m, 4000))
            except Exception as e:
                _log_error(f"保存快照异常: {e}")
                self.root.after(0, lambda m=str(e): messagebox.showerror(
                    "保存失败", f"保存快照时发生异常:\n{m}"))
            finally:
                self._snapshot_busy = False

        threading.Thread(target=_work, daemon=True).start()

    def _restore_snapshot(self):
        """恢复配置快照"""
        snapshots = list_snapshots(SNAPSHOT_DIR)
        if not snapshots:
            messagebox.showinfo("提示", "没有可用的快照")
            return

        # 选择快照
        win = tk.Toplevel(self.root)
        win.title("选择快照")
        win.geometry("360x300")
        win.configure(bg=BG)
        win.transient(self.root)
        win.grab_set()

        tk.Label(win, text="选择要恢复的快照:", font=self.f_sec,
                 bg=BG, fg=TEXT).pack(pady=(12, 8))

        listbox = tk.Listbox(win, font=("Consolas", 10), bg=CARD, fg=TEXT,
                             selectbackground=ACCENT, selectforeground="white",
                             relief="flat", bd=0, highlightthickness=0)
        listbox.pack(fill="both", expand=True, padx=20, pady=(0, 8))

        for snap in snapshots:
            listbox.insert(tk.END, f"  {snap['name']}  ({snap['instance_count']}个实例)")

        def _do_restore():
            sel = listbox.curselection()
            if not sel:
                messagebox.showinfo("提示", "请选一个快照")
                return
            snap = snapshots[sel[0]]
            if getattr(self, '_snapshot_busy', False):
                return
            self._snapshot_busy = True

            ld_paths_snap = dict(self._ld_paths) if self._ld_paths else {}
            mumu_vms_snap = self._get_mumu_vms_dir()

            def _work():
                # 路径探测与文件拷贝都在后台，避免点一下就卡住界面
                try:
                    vms_cfg = ld_paths_snap.get("vms_config_dir")
                    mp = ld_paths_snap.get("multiplayer_path")
                    # 配置里存的路径可能已失效（换机/卸载/移动），按缺失处理重新探测
                    if vms_cfg and not os.path.isdir(vms_cfg):
                        vms_cfg = None
                    if mp and not os.path.isdir(mp):
                        mp = None
                    if not vms_cfg or not mp:
                        from ld_instance_manager import auto_detect_paths
                        detected = auto_detect_paths()
                        if not vms_cfg and detected.get("vms_config_dir"):
                            vms_cfg = detected["vms_config_dir"]
                        if not mp and detected.get("multiplayer_path"):
                            mp = detected["multiplayer_path"]
                    mp_cfg = str(_Path(mp) / "vms" / "config") if mp else None

                    count, msg = restore_snapshot(snap['path'], vms_cfg, mp_cfg,
                                                  mumu_vms_dir=mumu_vms_snap)

                    if count > 0:
                        _log_info(f"恢复快照成功: {msg}（快照={snap['name']}）")

                        def _ui():
                            messagebox.showinfo("恢复完成", msg)
                            win.destroy()
                            self._scan_and_display_instances()
                    else:
                        # 失败时保留选择窗口，用户可以直接换一个快照再试
                        _log_info(f"恢复快照失败: {msg}（快照={snap['name']}）")

                        def _ui():
                            messagebox.showwarning(
                                "恢复失败",
                                f"{msg}\n\n快照文件未受影响，可另选快照重试。")
                    self.root.after(0, _ui)
                except Exception as e:
                    _log_error(f"恢复快照异常: {e}")
                    self.root.after(0, lambda m=str(e): messagebox.showerror(
                        "恢复失败", f"恢复快照时发生异常:\n{m}"))
                finally:
                    self._snapshot_busy = False

            threading.Thread(target=_work, daemon=True).start()

        RoundedButton(win, text="恢复", command=_do_restore,
                      bg=GREEN, fg="white", font=("Microsoft YaHei", 10, "bold"),
                      padx=16).pack(pady=(0, 12))

    def _show_backup_list(self, restore_geometry=None):
        """显示自动备份列表（扫描多个可能的位置）"""
        # ==== 恢复上次窗口位置 ====
        if restore_geometry is None:
            try:
                cfg = load_tool_config()
                restore_geometry = cfg.get('dialog_geometry', {}).get('backup_list')
            except Exception as _e:
                pass

        # 扫描多个可能的备份位置
        possible_dirs = []
        script_dir = os.path.dirname(os.path.abspath(__file__)) if not getattr(sys, 'frozen', False) else None
        if script_dir:
            possible_dirs.append(os.path.join(script_dir, '备份'))
        if getattr(sys, 'frozen', False):
            exe_dir = os.path.dirname(os.path.abspath(sys.executable))
            possible_dirs.append(os.path.join(exe_dir, '备份'))
            parent = os.path.dirname(exe_dir)
            if parent != exe_dir:
                possible_dirs.append(os.path.join(parent, '备份'))

        unique_dirs = []
        for d in possible_dirs:
            n = os.path.normpath(d)
            if n not in unique_dirs:
                unique_dirs.append(n)

        all_entries = []
        seen_names = set()
        for backup_root in unique_dirs:
            if not os.path.isdir(backup_root):
                continue
            for name in os.listdir(backup_root):
                d = os.path.join(backup_root, name)
                if os.path.isdir(d) and name.startswith("雷电配置备份_") and name not in seen_names:
                    seen_names.add(name)
                    fcount = 0
                    for _, _, files in os.walk(d):
                        fcount += len(files)
                    all_entries.append((d, name, fcount, backup_root))

        if not all_entries:
            messagebox.showinfo("备份列表", "暂无备份记录")
            return

        all_entries.sort(key=lambda x: x[1], reverse=True)

        try:
            win = tk.Toplevel(self.root)
            win.title("自动备份列表")
            win.geometry(restore_geometry or "560x400")
            win.configure(bg=BG)
            win.transient(self.root)
            win.grab_set()

            tk.Label(win, text="自动备份（每次关闭时生成）", font=self.f_sec,
                     bg=BG, fg=PRIMARY).pack(pady=(10, 4))
            tk.Label(win, text=f"共 {len(all_entries)} 份，自动保留最新 20 份，支持多选（Ctrl/Shift+点击）",
                     font=self.f_small, bg=BG, fg=TEXT_SUB).pack(pady=(0, 6))

            lb_frame = tk.Frame(win, bg=BG)
            lb_frame.pack(fill="both", expand=True, padx=12, pady=(0, 4))
            listbox = tk.Listbox(lb_frame, font=("Consolas", 10), bg=CARD, fg=TEXT,
                                 selectbackground=ACCENT, selectforeground="white",
                                 selectmode=tk.EXTENDED,
                                 relief="flat", bd=0, highlightthickness=0)
            scrollbar = ttk.Scrollbar(lb_frame, orient="vertical", command=listbox.yview)
            listbox.configure(yscrollcommand=scrollbar.set)
            listbox.pack(side="left", fill="both", expand=True)
            scrollbar.pack(side="right", fill="y")

            for _, name, fcount, _ in all_entries:
                ts = name.replace("雷电配置备份_", "")
                listbox.insert(tk.END, f"  {ts}  |  {fcount} 个文件")

            btn_row = tk.Frame(win, bg=BG)
            btn_row.pack(fill="x", padx=12, pady=(0, 10))

            # 关闭时保存位置
            def _on_close():
                _save_geometry(win.geometry())
                win.destroy()

            def _save_geometry(geo):
                try:
                    cfg = load_tool_config()
                    if 'dialog_geometry' not in cfg:
                        cfg['dialog_geometry'] = {}
                    cfg['dialog_geometry']['backup_list'] = geo
                    save_tool_config(cfg)
                except Exception as _e:
                    pass

            def on_delete():
                sel = listbox.curselection()
                if not sel:
                    messagebox.showinfo("提示", "请先选中要删除的备份")
                    return
                geo = win.geometry()
                names = [all_entries[i][1] for i in sel]
                if messagebox.askyesno("确认删除", f"删除选中的 {len(sel)} 个备份？\n\n" + "\n".join(f"  {n}" for n in names)):
                    for i in reversed(sel):
                        shutil.rmtree(all_entries[i][0], ignore_errors=True)
                    win.destroy()
                    self._show_backup_list(geo)

            win.protocol("WM_DELETE_WINDOW", _on_close)
            RoundedButton(btn_row, text="删除选中", command=on_delete,
                          bg=RED, fg="white", font=("Microsoft YaHei", 9),
                          padx=10).pack(side="left", padx=(0, 6))
            RoundedButton(btn_row, text="关闭", command=_on_close,
                          bg=TEXT_LIGHT, fg="white", font=("Microsoft YaHei", 9),
                          padx=10).pack(side="right")
        except Exception as e:
            err_msg = f"弹窗异常: {e}\n\n{_traceback.format_exc()}"
            exe_dir = os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__))
            try:
                with open(os.path.join(exe_dir, "_backup_error.log"), 'w', encoding='utf-8') as f:
                    f.write(err_msg)
            except Exception as _e:
                pass
            messagebox.showerror("备份列表异常",
                f"发生了未预期的错误，已记录到日志。\n\n{err_msg}")

    def _show_snapshot_list(self, restore_geometry=None):
        """显示手动快照列表"""
        # ==== 恢复上次窗口位置 ====
        if restore_geometry is None:
            try:
                cfg = load_tool_config()
                restore_geometry = cfg.get('dialog_geometry', {}).get('snapshot_list')
            except Exception as _e:
                pass

        # ==== 扫描 ====
        all_snapshots = list_snapshots(SNAPSHOT_DIR)

        if not all_snapshots:
            messagebox.showinfo("快照列表", "暂无手动快照\n请在调整好实例后点击「保存快照」创建")
            return

        # ==== 弹窗 ====
        try:
            win = tk.Toplevel(self.root)
            win.title("手动快照列表")
            win.geometry(restore_geometry or "560x400")
            win.configure(bg=BG)
            win.transient(self.root)
            win.grab_set()

            # 关闭时保存位置
            def _on_close():
                _save_geometry(win.geometry())
                win.destroy()

            tk.Label(win, text="手动快照（保存的配置快照）", font=self.f_sec,
                     bg=BG, fg=PRIMARY).pack(pady=(10, 4))
            tk.Label(win, text=f"共 {len(all_snapshots)} 份，支持多选（Ctrl/Shift+点击）",
                     font=self.f_small, bg=BG, fg=TEXT_SUB).pack(pady=(0, 6))

            lb_frame = tk.Frame(win, bg=BG)
            lb_frame.pack(fill="both", expand=True, padx=12, pady=(0, 4))
            listbox = tk.Listbox(lb_frame, font=("Consolas", 10), bg=CARD, fg=TEXT,
                                 selectbackground=ACCENT, selectforeground="white",
                                 selectmode=tk.EXTENDED,
                                 relief="flat", bd=0, highlightthickness=0)
            scrollbar = ttk.Scrollbar(lb_frame, orient="vertical", command=listbox.yview)
            listbox.configure(yscrollcommand=scrollbar.set)
            listbox.pack(side="left", fill="both", expand=True)
            scrollbar.pack(side="right", fill="y")

            for snap in all_snapshots:
                ld = snap.get('ldplayer_count', 0)
                mm = snap.get('mumu_count', 0)
                listbox.insert(tk.END, f"  {snap['timestamp']}  |  {snap['instance_count']} 个实例 (LD:{ld} MuMu:{mm})")

            btn_row = tk.Frame(win, bg=BG)
            btn_row.pack(fill="x", padx=12, pady=(0, 10))

            def _save_geometry(geo):
                try:
                    cfg = load_tool_config()
                    if 'dialog_geometry' not in cfg:
                        cfg['dialog_geometry'] = {}
                    cfg['dialog_geometry']['snapshot_list'] = geo
                    save_tool_config(cfg)
                except Exception as _e:
                    pass

            def on_select():
                sel = listbox.curselection()
                if not sel:
                    return
                _save_geometry(win.geometry())
                snap = all_snapshots[sel[0]]
                win.destroy()
                self._do_restore_snapshot(snap)

            def on_delete():
                sel = listbox.curselection()
                if not sel:
                    messagebox.showinfo("提示", "请先选中要删除的快照")
                    return
                geo = win.geometry()
                names = [all_snapshots[i]['name'] for i in sel]
                if messagebox.askyesno("确认删除", f"删除选中的 {len(sel)} 个快照？\n\n" + "\n".join(f"  {n}" for n in names)):
                    for i in reversed(sel):
                        shutil.rmtree(all_snapshots[i]['path'], ignore_errors=True)
                    win.destroy()
                    self._show_snapshot_list(geo)

            win.protocol("WM_DELETE_WINDOW", _on_close)
            RoundedButton(btn_row, text="恢复选中（首个）", command=on_select,
                          bg=GREEN, fg="white", font=("Microsoft YaHei", 9),
                          padx=10).pack(side="left", padx=(0, 6))
            RoundedButton(btn_row, text="删除选中", command=on_delete,
                          bg=RED, fg="white", font=("Microsoft YaHei", 9),
                          padx=10).pack(side="left")
            RoundedButton(btn_row, text="关闭", command=_on_close,
                          bg=TEXT_LIGHT, fg="white", font=("Microsoft YaHei", 9),
                          padx=10).pack(side="right")
        except Exception as e:
            err_msg = f"弹窗异常: {e}\n\n{_traceback.format_exc()}"
            try:
                log_dir = os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, 'frozen', False) else os.path.dirname(os.path.abspath(__file__))
                with open(os.path.join(log_dir, "_snapshot_error.log"), 'w', encoding='utf-8') as f:
                    f.write(err_msg)
            except Exception as _e:
                pass
            messagebox.showerror("快照列表异常",
                f"发生了未预期的错误，已记录到日志。\n\n{err_msg}")

    def _do_restore_snapshot(self, snap):
        """从快照恢复配置（文件拷贝在后台线程执行）"""
        if getattr(self, '_snapshot_busy', False):
            return
        self._snapshot_busy = True

        ld_paths_snap = dict(self._ld_paths) if self._ld_paths else {}
        mumu_vms_snap = self._get_mumu_vms_dir()

        def _work():
            try:
                vms_cfg = ld_paths_snap.get("vms_config_dir")
                mp = ld_paths_snap.get("multiplayer_path")
                mp_cfg = str(_Path(mp) / "vms" / "config") if mp else None
                count, msg = restore_snapshot(snap['path'], vms_cfg, mp_cfg,
                                              mumu_vms_dir=mumu_vms_snap)

                def _ui():
                    messagebox.showinfo("恢复完成", msg)
                    self._scan_and_display_instances()
                self.root.after(0, _ui)
            except Exception as e:
                _log_error(f"恢复快照异常: {e}")
                self.root.after(0, lambda m=str(e): messagebox.showerror(
                    "恢复失败", f"恢复快照时发生异常:\n{m}"))
            finally:
                self._snapshot_busy = False

        threading.Thread(target=_work, daemon=True).start()

    def _on_staggered_launch(self):
        """间隔启动选中的实例"""
        selected = self._get_selected_instances()
        if not selected:
            messagebox.showinfo("提示", "请先勾选要启动的实例")
            return

        dnconsole = self._ld_paths.get("dnconsole")
        if not dnconsole or not os.path.isfile(dnconsole):
            messagebox.showerror("错误", "未找到 LDPlayer 命令行工具")
            return

        try:
            interval = self._read_launch_interval()
        except ValueError:
            interval = 5

        self.launch_btn.set_text("启动中...")
        self.launch_btn.config_bg(TEXT_LIGHT)

        def _work():
            results = staggered_launch(
                dnconsole, selected, interval,
                on_status=lambda t: self.root.after(0, lambda: self.launch_status_var.set(t)),
            )
            self.root.after(0, lambda: self._on_launch_done(results))

        threading.Thread(target=_work, daemon=True).start()

    def _on_launch_done(self, results):
        self.launch_btn.set_text("启动选中")
        self.launch_btn.config_bg(GREEN)
        success = sum(1 for _, ok, _ in results if ok)
        total = len(results)
        details = "\n".join(f"  {name}: {'成功' if ok else msg}" for name, ok, msg in results)
        messagebox.showinfo("启动完成", f"成功 {success}/{total}\n{details}")
        self.launch_status_var.set(f"完成 {success}/{total}")
        self._scan_and_display_instances()



    def _mumu_diagnose(self):
        """MuMu 诊断：扫描弹窗 + ADB 状态，输出到日志和 toast"""
        def _work():
            lines = ["===== MuMu 诊断 ====="]
            # 1. 扫描 Windows 窗口
            from ld_instance_manager import _find_mumu_error_dialog
            dialogs = _find_mumu_error_dialog()
            if dialogs:
                lines.append(f"发现 {len(dialogs)} 个相关弹窗:")
                for hwnd, title in dialogs:
                    lines.append(f"  HWND={hwnd} 标题={title}")
            else:
                lines.append("未发现 MuMu 错误弹窗")

            # 2. ADB 状态
            if self._mumu_instances:
                from ld_instance_manager import (
                    check_mumu_adb_connection,
                    check_mumu_boot_completed,
                    get_mumu_adb_port,
                )
                for inst in self._mumu_instances:
                    idx = inst['index']
                    port = get_mumu_adb_port(idx)
                    adb = check_mumu_adb_connection(idx, timeout=3)
                    boot = "?"
                    if adb:
                        boot = check_mumu_boot_completed(idx, timeout=3)
                    boot_txt = "完" if boot is True else ("等" if boot == "?" else "?")
                    lines.append(f"  实例{idx}({inst['name']}) ADB端口={port} ADB={'连' if adb else '断'} Boot={boot_txt}")

            # 3. 输出
            msg = "\n".join(lines)
            _log_info(msg)
            self.root.after(0, lambda: self._toast("MuMu 诊断", "完成，详情见日志", 4000))
        threading.Thread(target=_work, daemon=True).start()

    # ---------- 日志面板 ----------

    def _apply_detected_paths(self, detected):
        """应用自动搜索到的模拟器路径到实例变量"""
        if self._destroyed:
            return
        if detected.get("ld_path"):
            self._ld_paths = detected
            self.ld_path_var.set(detected["ld_path"])
            self.ld_path_entry.config(fg=TEXT)
            _log_info(f"[PATH] 自动搜索到 LDPlayer: {detected['ld_path']}")
        if not self._mumu_path and detected.get("mumu_manager_path"):
            self._mumu_path = detected["mumu_manager_path"]
            self.mumu_path_var.set(detected["mumu_manager_path"])
            self.mumu_path_entry.config(fg=TEXT)
            _log_info(f"[PATH] 自动搜索到 MuMu: {detected['mumu_manager_path']}")
        # 触发一次实例扫描
        self.root.after(100, self._scan_and_display_instances)

    def _clear_log_display(self):
        """清空日志面板"""
        if hasattr(self, '_log_text'):
            self._log_text.configure(state="normal")
            self._log_text.delete("1.0", "end")
            self._log_text.configure(state="disabled")

    def _copy_log(self):
        """复制日志内容到剪贴板"""
        if not hasattr(self, '_log_text'):
            return
        try:
            content = self._log_text.get("1.0", "end-1c")
            self.root.clipboard_clear()
            self.root.clipboard_append(content)
            self._toast("已复制", "日志内容已复制到剪贴板")
        except Exception as _e:
            pass

    def _refresh_log_display(self):
        """刷新日志面板：只追加新行，且不打断用户正在查看的位置"""
        if not hasattr(self, '_log_text') or not self._log_text.winfo_exists():
            self._log_refresh_id = None
            return
        snapshot = ""
        new_count = 0
        total = getattr(self, '_log_displayed_count', 0)
        redraw = False
        try:
            with _LOG_BUFFER_LOCK:
                total = _LOG_TOTAL
                new_count = total - getattr(self, '_log_displayed_count', 0)
                if new_count > 0:
                    buf_len = len(_LOG_BUFFER)
                    if new_count >= buf_len:
                        # 首次显示，或缓冲已被裁剪：整块重绘
                        snapshot = "".join(_LOG_BUFFER)
                        redraw = True
                    else:
                        snapshot = "".join(list(_LOG_BUFFER)[buf_len - new_count:])
            if new_count > 0:
                # 仅当视图本来就在底部时才跟随，否则会把正在翻看的用户拽回末尾
                at_bottom = self._log_text.yview()[1] >= 0.999
                self._log_text.configure(state="normal")
                if redraw:
                    self._log_text.delete("1.0", "end")
                self._log_text.insert("end", snapshot)
                self._log_text.configure(state="disabled")
                if at_bottom or redraw:
                    self._log_text.see("end")
                self._log_displayed_count = total
        except Exception as _e:
            _log_error("刷新日志面板失败", _e)
        # 每 10 个 tick（约 50 秒）落盘一次，避免崩溃丢日志
        self._log_flush_counter = getattr(self, '_log_flush_counter', 0) + 1
        if self._log_flush_counter >= 10:
            self._log_flush_counter = 0
            _flush_log()
        self._log_refresh_id = self.root.after(5000, self._refresh_log_display)

    # ---------- MuMu 控制 ----------

    WATCHDOG_INTERVAL_SEC = 60     # 巡检周期
    WATCHDOG_DEBOUNCE = 2          # 连续 N 个周期确认掉线才动手，防状态抖动误杀
    WATCHDOG_COOLDOWN_SEC = 600    # 同一实例两次自动拉起的最小间隔，防无限重启循环
    WATCHDOG_STALL_SEC = 600       # 进程在但起不来（卡 booting/adb）持续多久才强停重启
    WATCHDOG_MAX_BACKOFF = 3600    # 连续恢复失败后的最长冷却
    WATCHDOG_SVC_COOLDOWN = 3600   # MuMuNxMain 级整体恢复的最小间隔

    def _start_mumu_watchdog(self):
        """启动 MuMu 掉线看护线程（daemon，随主进程退出）"""
        def _loop():
            while not self._destroyed:
                time.sleep(self.WATCHDOG_INTERVAL_SEC)
                if self._destroyed:
                    break
                try:
                    self._mumu_watchdog_once()
                except Exception as _e:
                    _log_error(f"MuMu 看护异常: {_e}")
        threading.Thread(target=_loop, daemon=True, name="mumu-watchdog").start()

    def _mumu_sync_watch_from_running(self):
        """把当前已在运行的 MuMu 实例纳入看护（工具重启后不丢看护）"""
        # MuMu 路径可能由后台探测延迟就绪，最多等 2 分钟
        for _ in range(12):
            if self._destroyed:
                return
            if self._mumu_path:
                break
            time.sleep(10)
        if not self._mumu_path or self._destroyed:
            return
        try:
            from ld_instance_manager import query_mumu_states
        except Exception as _e:
            _log_error(f"看护初始化失败（导入 query_mumu_states）: {_e}")
            return
        states = query_mumu_states(self._mumu_path)
        with self._mumu_watch_lock:
            for idx, st in states.items():
                if st.get("is_process_started"):
                    self._mumu_watch[idx] = True
        _log_info(f"[WATCHDOG] 看护初始化完成，当前在跑实例: "
                  f"{sorted(i for i, s in states.items() if s.get('is_process_started')) or '无'}")

    def _mumu_watchdog_once(self):
        """看护单次巡检：进程掉线 或 卡在启动阶段 的实例自动恢复 + 错误弹窗自动点重启"""
        if not self._read_launch_verify().get("watchdog", True):
            return
        if not self._mumu_path or self._destroyed:
            return
        with self._mumu_watch_lock:
            expected = [i for i, v in self._mumu_watch.items()
                        if v and i not in self._mumu_watch_verify]
        if not expected:
            return
        from ld_instance_manager import query_mumu_states, auto_restart_mumu_on_error
        states = query_mumu_states(self._mumu_path)
        now = time.time()

        # 逐实例归类：ready / dead（进程没了）/ stuck（进程在但起不来）。
        # 只盯进程消失会漏掉"卡 booting/卡 adb"的假活实例——2026-10-02 凌晨
        # 三实例全部卡启动、看护整轮沉默正是这一盲区。
        # 就绪判据 = is_android_started（MuMu 权威信号，与 adb 端口无关；
        # adb 端口按公式推算可能跟实例实际端口不符，不能当门槛）
        dead, stuck = [], []
        for idx in expected:
            st = states.get(idx) or {}
            if not st.get("is_process_started", False):
                self._mumu_watch_stall.pop(idx, None)
                dead.append(idx)
                continue
            self._mumu_watch_miss[idx] = 0
            if st.get("is_android_started", False):
                ready = True
            else:
                ready = False
            if ready:
                self._mumu_watch_stall.pop(idx, None)
                self._mumu_fail_streak.pop(idx, None)
                self._mumu_watch_backoff.pop(idx, None)
            else:
                stuck.append(idx)

        # 最后手段：全部期望实例都卡在启动、且各自至少强停重启过一次仍失败，
        # 重启 MuMuNxMain（mainnx 的宿主进程，"-503 mainnx connect failed"即它失联）
        if (stuck and len(stuck) == len(expected)
                and all(self._mumu_fail_streak.get(i, 0) >= 1 for i in stuck)
                and now - self._mumu_svc_last_restart >= self.WATCHDOG_SVC_COOLDOWN):
            self._mumu_svc_last_restart = now
            targets = list(stuck)
            _log_info(f"[WATCHDOG] 实例 {targets} 全部卡在启动且单实例恢复无效，"
                      f"重启 MuMuNxMain 后统一拉起")
            for i in targets:
                with self._mumu_watch_lock:
                    self._mumu_watch_verify.add(i)      # 服务恢复期间看护让路
                    self._mumu_watch_cooldown[i] = now

            def _svc_fix(ts=list(targets)):
                from ld_instance_manager import (restart_mumu_manager_ui,
                                                 force_stop_mumu_instance,
                                                 launch_mumu_instance, wait_mumu_ready)
                try:
                    _sok, _smsg = restart_mumu_manager_ui(self._mumu_path)
                    _log_info(f"[WATCHDOG] MuMuNxMain 重启: {_smsg}")
                except Exception as _e:
                    _log_error(f"[WATCHDOG] MuMuNxMain 重启异常: {_e}")
                time.sleep(5)
                for i in ts:
                    if self._destroyed:
                        return
                    force_stop_mumu_instance(self._mumu_path, i, wait_death=20)
                    launch_mumu_instance(self._mumu_path, i)
                    res = wait_mumu_ready(self._mumu_path, i, timeout=300,
                                          check_interval=5, stall_timeout=180)
                    _ok = bool(res.get("success"))
                    with self._mumu_watch_lock:
                        self._mumu_watch_verify.discard(i)
                        if _ok:
                            self._mumu_fail_streak.pop(i, None)
                            self._mumu_watch_backoff.pop(i, None)
                            self._mumu_watch_stall.pop(i, None)
                        else:
                            self._mumu_fail_streak[i] = self._mumu_fail_streak.get(i, 0) + 1
                    _log_info(f"[WATCHDOG] 服务级恢复 MuMu {i}: "
                              f"{'成功' if _ok else res.get('message', '未知结果')}")
                    if not self._destroyed:
                        self.root.after(0, lambda s=_ok, m=res.get('message', ''), ii=i:
                                        self._toast("MuMu 看护" if s else "MuMu 看护失败",
                                                    f"实例 {ii}: {m}", 6000))
            threading.Thread(target=_svc_fix, daemon=True).start()
            return

        for idx in dead:
            miss = self._mumu_watch_miss.get(idx, 0) + 1
            self._mumu_watch_miss[idx] = miss
            if miss < self.WATCHDOG_DEBOUNCE:
                continue
            if now - self._mumu_watch_cooldown.get(idx, 0) < self._mumu_watch_backoff.get(idx, self.WATCHDOG_COOLDOWN_SEC):
                continue
            self._trigger_mumu_recovery(idx, now, stuck_boot=False)
        for idx in stuck:
            first = self._mumu_watch_stall.setdefault(idx, now)
            stuck_for = now - first
            if stuck_for < self.WATCHDOG_STALL_SEC:
                continue
            if now - self._mumu_watch_cooldown.get(idx, 0) < self._mumu_watch_backoff.get(idx, self.WATCHDOG_COOLDOWN_SEC):
                continue
            self._trigger_mumu_recovery(idx, now, stuck_boot=True, stuck_for=stuck_for)
        # 错误弹窗（运行终止/启动失败等）自动点「重启」按钮（有会话级点击上限防循环）
        try:
            clicked = auto_restart_mumu_on_error()
            if clicked:
                _log_info(f"[WATCHDOG] 自动点击 MuMu 错误弹窗重启按钮 x{clicked}")
        except Exception as _e:
            _log_error(f"[WATCHDOG] 弹窗扫描异常: {_e}")

    def _trigger_mumu_recovery(self, idx, now, stuck_boot, stuck_for=0):
        """拉起单个实例的恢复线程：登记防抖/冷却后，后台强停+校验启动"""
        if stuck_boot:
            _log_info(f"[WATCHDOG] MuMu {idx} 卡在启动状态 {int(stuck_for)}s，强停重启")
            tip = "卡在启动，强停重启"
        else:
            _log_info(f"[WATCHDOG] MuMu {idx} 掉线（期望运行中），自动重启")
            tip = "掉线，正在自动重启"
        self._mumu_watch_cooldown[idx] = now
        if not self._destroyed:
            self.root.after(0, lambda i=idx, t=tip: self._toast("MuMu 看护", f"实例 {i} {t}…", 5000))
        with self._mumu_watch_lock:
            self._mumu_watch_verify.add(idx)

        def _fix(i=idx, was_stuck=stuck_boot):
            ok, msg = False, ""
            try:
                from ld_instance_manager import launch_mumu_verified
                _verify = self._read_launch_verify()
                if was_stuck:
                    from ld_instance_manager import force_stop_mumu_instance
                    _sok, _smsg = force_stop_mumu_instance(self._mumu_path, i)
                    _log_info(f"[WATCHDOG] MuMu {i} 强停: {_smsg}")
                ok, msg, _stage = launch_mumu_verified(
                    self._mumu_path, i,
                    timeout=_verify.get("timeout", 300), max_retries=1)
            except Exception as _e:
                msg = str(_e)
                _log_error(f"[WATCHDOG] MuMu {i} 自动重启异常: {_e}")
            with self._mumu_watch_lock:
                self._mumu_watch_verify.discard(i)
                if ok:
                    self._mumu_fail_streak.pop(i, None)
                    self._mumu_watch_backoff.pop(i, None)
                    self._mumu_watch_stall.pop(i, None)
                else:
                    streak = self._mumu_fail_streak.get(i, 0) + 1
                    self._mumu_fail_streak[i] = streak
                    # 连续失败翻倍拉长冷却，避免整夜无限重启循环
                    self._mumu_watch_backoff[i] = min(
                        self.WATCHDOG_COOLDOWN_SEC * (2 ** max(streak - 1, 0)),
                        self.WATCHDOG_MAX_BACKOFF)
            _log_info(f"[WATCHDOG] MuMu {i} 自动重启{'成功' if ok else '失败'}: {msg}")
            if not self._destroyed:
                self.root.after(0, lambda s=ok, m=msg, ii=i: self._toast(
                    "MuMu 看护" if s else "MuMu 看护失败", f"实例 {ii}: {m}", 6000))
                if ok:
                    self._schedule_rescan(500)
        threading.Thread(target=_fix, daemon=True).start()

    def _mumu_fix_manager_ui(self):
        """一键修复 MuMu 管理器「识别不到实例」：只重启管理器 UI，不动实例"""
        if not self._mumu_path:
            messagebox.showinfo("提示", "尚未检测到 MuMu 路径，请先扫描实例")
            return
        if not messagebox.askyesno(
                "修复管理器显示",
                "将重启 MuMu 管理器窗口（MuMuNxMain）以恢复实例识别。\n"
                "正在运行的模拟器实例不会受影响。继续？"):
            return
        def _work():
            from ld_instance_manager import restart_mumu_manager_ui
            ok, msg = restart_mumu_manager_ui(self._mumu_path)
            if not self._destroyed:
                self.root.after(0, lambda s=ok, m=msg: self._toast(
                    "修复管理器" if s else "修复失败", m, 5000))
        threading.Thread(target=_work, daemon=True).start()

    def _on_mumu_launch_one(self, index):
        """启动单个 MuMu 实例（带就绪校验，失败自动重启）"""
        with self._mumu_watch_lock:
            if index in self._mumu_watch_verify:
                return  # 已有校验在跑，避免重复拉起
            self._mumu_watch_verify.add(index)
        def _work():
            try:
                from ld_instance_manager import launch_mumu_verified
                _verify = self._read_launch_verify()
                if _verify.get("enabled", True):
                    ok, msg, _stage = launch_mumu_verified(
                        self._mumu_path, index,
                        timeout=_verify.get("timeout", 300),
                        max_retries=_verify.get("retries", 2))
                else:
                    from ld_instance_manager import launch_mumu_instance
                    ok, msg = launch_mumu_instance(self._mumu_path, index)
                with self._mumu_watch_lock:
                    self._mumu_watch_verify.discard(index)
                    self._mumu_watch[index] = True
                if not self._destroyed:
                    self.root.after(0, lambda s=ok, m=msg: self._toast(
                        "启动结果" if s else "启动失败", m))
                    self._schedule_rescan(500)
            except Exception as _e:
                with self._mumu_watch_lock:
                    self._mumu_watch_verify.discard(index)
                _log_error(f"MuMu 启动单个实例异常: idx={index} {_e}")
                try:
                    self.root.after(0, lambda e=_e: self._toast("启动失败", str(e), 4000))
                except RuntimeError:
                    pass
        threading.Thread(target=_work, daemon=True).start()

    def _on_mumu_shutdown_one(self, index):
        """关闭单个 MuMu 实例"""
        def _work():
            try:
                ok, msg = shutdown_mumu_instance(self._mumu_path, index)
                # 主动关闭：解除看护，避免看护线程把它重新拉起
                with self._mumu_watch_lock:
                    self._mumu_watch[index] = False
                    self._mumu_watch_miss.pop(index, None)
                self.root.after(0, lambda succ=ok, m=msg: self._toast(
                    "关闭结果" if succ else "关闭失败", m, 4000))
                self._schedule_rescan(500)
            except Exception as _e:
                _log_error(f"MuMu 关闭单个实例异常: idx={index} {_e}")
                try:
                    self.root.after(0, lambda e=_e: self._toast("关闭失败", str(e), 4000))
                except RuntimeError:
                    pass
        threading.Thread(target=_work, daemon=True).start()

    def _on_mumu_launch_all(self):
        """启动所有 MuMu 实例（错峰启动 + 就绪校验 + 失败自动重启，不阻塞 UI）"""
        if not self._mumu_instances:
            return
        total = len(self._mumu_instances)

        def _work():
            try:
                _indices = [inst['index'] for inst in self._mumu_instances]
                with self._mumu_watch_lock:
                    self._mumu_watch_verify.update(_indices)
                _verify = self._read_launch_verify()
                try:
                    delay = self._read_launch_interval()
                except (ValueError, TypeError):
                    delay = 5
                if _verify.get("enabled", True):
                    from ld_instance_manager import launch_mumu_instances_verified
                    _res = launch_mumu_instances_verified(
                        self._mumu_path, _indices, stagger=delay,
                        timeout=_verify.get("timeout", 300),
                        max_retries=_verify.get("retries", 2))
                else:
                    from ld_instance_manager import launch_mumu_instance
                    _res = {}
                    for _mi, _i in enumerate(_indices):
                        if _mi:
                            time.sleep(delay)
                        try:
                            _ok, _msg = launch_mumu_instance(self._mumu_path, _i)
                            _res[_i] = {"ok": bool(_ok), "msg": _msg, "stage": "no_verify"}
                        except Exception as _e_mu:
                            _res[_i] = {"ok": False, "msg": str(_e_mu), "stage": "exception"}
                success[0] = sum(1 for _r in _res.values() if _r.get("ok"))
                with self._mumu_watch_lock:
                    for _i in _indices:
                        self._mumu_watch_verify.discard(_i)
                        self._mumu_watch[_i] = True
                for _i, _r in _res.items():
                    if not _r.get("ok"):
                        _log_error(f"MuMu 批量启动校验失败: idx={_i} {_r.get('msg')}")
                self.root.after(0, lambda: self._toast("启动完成", f"成功 {success[0]}/{total}"))
                self._schedule_rescan(500)
            except Exception as _e:
                _log_error(f"MuMu 批量启动 worker 异常: {_e}")
                try:
                    self.root.after(0, lambda e=_e: self._toast("启动异常", str(e), 4000))
                except RuntimeError:
                    pass

        threading.Thread(target=_work, daemon=True).start()

    def _on_mumu_shutdown_all(self):
        """关闭所有 MuMu 实例"""
        if not self._mumu_instances:
            return
        def _work():
            try:
                total = len(self._mumu_instances)
                success = 0
                for inst in self._mumu_instances:
                    try:
                        ok, msg = shutdown_mumu_instance(self._mumu_path, inst['index'])
                        if ok:
                            success += 1
                    except Exception as _e_one:
                        _log_error(f"MuMu 批量关闭单实例异常: idx={inst.get('index')} {_e_one}")
                # 主动关闭：整体解除看护
                with self._mumu_watch_lock:
                    for _i in list(self._mumu_watch):
                        self._mumu_watch[_i] = False
                    self._mumu_watch_miss.clear()
                self.root.after(0, lambda: self._toast(
                    "关闭完成", f"成功 {success}/{total}", 4000))
                self._schedule_rescan(500)
            except Exception as _e:
                _log_error(f"MuMu 批量关闭 worker 异常: {_e}")
                try:
                    self.root.after(0, lambda e=_e: self._toast("关闭异常", str(e), 4000))
                except RuntimeError:
                    pass
        threading.Thread(target=_work, daemon=True).start()

    # ---------- LDPlayer 全部启动/关闭 ----------

    def _on_ld_launch_all(self):
        """启动所有 LDPlayer 实例"""
        if not self._instances:
            return
        dnconsole = self._ld_paths.get("dnconsole")
        if not dnconsole or not os.path.isfile(dnconsole):
            messagebox.showerror("错误", "未找到 LDPlayer 命令行工具")
            return
        def _work():
            try:
                total = len(self._instances)
                success = [0]
                success_lock = threading.Lock()
                threads = []
                for inst in self._instances:
                    t = threading.Thread(target=lambda n=inst['name']: _launch_one(n, dnconsole, success, success_lock), daemon=True)
                    t.start()
                    threads.append(t)
                    try:
                        delay = self._read_launch_interval()
                    except (ValueError, TypeError):
                        delay = 5
                    time.sleep(delay)  # 在后台线程 sleep，不阻塞 UI
                for t in threads:
                    t.join(timeout=600)
                self.root.after(0, lambda: self._toast(
                    "启动完成", f"成功 {success[0]}/{total}", 4000))
                self._schedule_rescan(500)
            except Exception as _e:
                _log_error(f"LD 批量启动 worker 异常: {_e}")
                try:
                    self.root.after(0, lambda e=_e: self._toast("启动异常", str(e), 4000))
                except RuntimeError:
                    pass

        def _launch_one(name, dnconsole, success, lock):
            try:
                ok, msg = launch_instance(dnconsole, name)
                if ok:
                    with lock:
                        success[0] += 1
            except Exception as _e:
                _log_error(f"LD 批量启动单实例异常: {name} {_e}")

        threading.Thread(target=_work, daemon=True).start()

    def _on_ld_shutdown_all(self):
        """关闭所有 LDPlayer 实例"""
        if not self._instances:
            return
        dnconsole = self._ld_paths.get("dnconsole")
        if not dnconsole or not os.path.isfile(dnconsole):
            messagebox.showerror("错误", "未找到 LDPlayer 命令行工具")
            return
        def _work():
            # 优先使用 quitall
            try:
                subprocess.run([dnconsole, 'quitall'], capture_output=True, timeout=30,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            except Exception as _e:
                pass
            time.sleep(5)
            self.root.after(0, lambda: self._toast("关闭完成", "已发送关闭指令", 4000))
            self._schedule_rescan(500)
        threading.Thread(target=_work, daemon=True).start()

    # ---------- LDPlayer 单实例控制 ----------

    def _on_ld_launch_one(self, inst_name):
        """启动单个 LDPlayer 实例"""
        dnconsole = self._ld_paths.get("dnconsole")
        if not dnconsole or not os.path.isfile(dnconsole):
            messagebox.showerror("错误", "未找到 LDPlayer 命令行工具")
            return
        def _work():
            ok, msg = launch_instance(dnconsole, inst_name)
            self.root.after(0, lambda succ=ok, m=msg: self._toast(
                "启动结果" if succ else "启动失败", m, 4000))
            self._schedule_rescan(500)
        threading.Thread(target=_work, daemon=True).start()

    def _on_ld_stop_one(self, inst_name):
        """关闭单个 LDPlayer 实例"""
        dnconsole = self._ld_paths.get("dnconsole")
        if not dnconsole or not os.path.isfile(dnconsole):
            messagebox.showerror("错误", "未找到 LDPlayer 命令行工具")
            return
        # 从实例名提取索引 (leidian0 → 0)
        match = re.search(r'(\d+)$', inst_name)
        if not match:
            messagebox.showerror("错误", f"无法解析实例索引: {inst_name}")
            return
        idx = match.group(1)
        def _work():
            try:
                r = subprocess.run(
                    [dnconsole, 'quit', '--index', idx],
                    capture_output=True, text=True, timeout=15,
                    creationflags=subprocess.CREATE_NO_WINDOW
                )
                ok = r.returncode == 0
                msg = f"{inst_name} 已关闭" if ok else f"关闭失败: {r.stderr or r.stdout or ''}"
            except Exception as e:
                ok = False
                msg = f"关闭异常: {e}"
            self.root.after(0, lambda succ=ok, m=msg: self._toast(
                "关闭结果" if succ else "关闭失败", m, 4000))
            self._schedule_rescan(500)
        threading.Thread(target=_work, daemon=True).start()

    # ---------- 窗口关闭 ----------

    def _on_close(self):
        if self._destroyed:
            return
        running = sum(1 for t in self.shutdown_tasks if t["running"])
        launch_running = sum(1 for t in self.launch_tasks if t["running"])
        _log_info(f"程序关闭（定时关闭运行中: {running}，定时启动运行中: {launch_running}）")
        if running > 0 or launch_running > 0:
            total = running + launch_running
            if not messagebox.askyesno("确认退出",
                                       f"有 {total} 个定时任务正在运行，确认退出？"):
                return
        # 保存当前配置和所有勾选状态
        self._save_tasks_config()

        self._destroyed = True
        for t in self.shutdown_tasks:
            t["running"] = False
        for t in self.launch_tasks:
            t["running"] = False
        if self.scan_timer_id:
            try: self.root.after_cancel(self.scan_timer_id)
            except Exception as _e:
                pass
            self.scan_timer_id = None
        if self._log_refresh_id:
            try: self.root.after_cancel(self._log_refresh_id)
            except Exception as _e:
                pass
            self._log_refresh_id = None
        if self._rescan_timer_id:
            try: self.root.after_cancel(self._rescan_timer_id)
            except Exception as _e:
                pass
            self._rescan_timer_id = None
        if self._toast_timer:
            try: self.root.after_cancel(self._toast_timer)
            except Exception as _e:
                pass
            self._toast_timer = None
        _flush_log()
        self.root.destroy()

    def _minimize_to_tray(self):
        self.root.iconify()

    # ---------- 环境检测 ----------

    def _rebuild_env_ui(self, features):
        """重建环境状态行"""
        for w in self.env_frame.winfo_children():
            w.destroy()

        if not features:
            no_data = tk.Label(self.env_frame, text="点击「一键检测」开始检查",
                                font=("Microsoft YaHei", 9),
                                bg=CARD, fg=TEXT_LIGHT, anchor="w")
            no_data.pack(fill="x", pady=4)
            return

        # 表头
        hdr = tk.Frame(self.env_frame, bg=CARD)
        hdr.pack(fill="x")
        for txt, w in [("状态", 5), ("检测项", 24), ("当前状态", 20)]:
            tk.Label(hdr, text=txt, font=("Microsoft YaHei", 8, "bold"),
                     bg=CARD, fg=TEXT_SUB, width=w, anchor="w").pack(side="left")
        tk.Frame(self.env_frame, bg=BORDER, height=1).pack(fill="x")

        for ft in features:
            row = tk.Frame(self.env_frame, bg=CARD)
            row.pack(fill="x", pady=1)

            enabled = ft.get("enabled")
            name = ft.get("name", "")
            label = ft.get("label", name)
            raw = ft.get("raw", "")

            if enabled is True:
                dot_color = RED
                status_txt = "已启用"
            elif enabled is False:
                dot_color = GREEN
                status_txt = "已关闭"
            else:
                dot_color = TEXT_LIGHT
                status_txt = "未知"

            # 状态圆点
            dot = tk.Frame(row, bg=dot_color, width=8, height=8,
                           highlightthickness=0, bd=0)
            dot.pack(side="left", padx=(4, 6))
            dot.pack_propagate(False)

            # 检测项名称
            tk.Label(row, text=label, font=("Microsoft YaHei", 9),
                     bg=CARD, fg=TEXT, width=24, anchor="w").pack(side="left")

            # 状态值
            tk.Label(row, text=raw or status_txt, font=("Consolas", 9),
                     bg=CARD, fg=dot_color, width=20, anchor="w").pack(side="left")

    def _on_env_scan(self):
        """一键检测 — 在后台线程执行"""
        self.env_scan_btn.set_text("检测中…")
        self.env_scan_btn.config_bg(TEXT_LIGHT)
        self.env_status_var.set("正在检测系统环境...")
        self.env_fix_btn.pack_forget()

        def _work():
            try:
                report = get_emulator_environment_report()
                self.root.after(0, lambda r=report: self._update_env_display(r))
            except Exception as e:
                err_msg = f"检测失败: {str(e)}"
                self.root.after(0, lambda m=err_msg: self.env_status_var.set(m))
                self.root.after(0, lambda: self.env_scan_btn.set_text("开始检测"))
                self.root.after(0, lambda: self.env_scan_btn.config_bg(PRIMARY))

        threading.Thread(target=_work, daemon=True).start()

    def _update_env_display(self, report):
        """更新环境检测 UI"""
        self.env_scan_btn.set_text("开始检测")
        self.env_scan_btn.config_bg(PRIMARY)

        features = report.get("features", [])
        issues = report.get("issues", [])
        score = report.get("overall_score", 100)
        ld_info = report.get("ldplayer", {})
        vt_info = report.get("cpu_vt", {})

        # 更新状态行
        self._rebuild_env_ui(features)

        # 额外添加上LDPlayer版本和CPU虚拟化
        extra_frame = tk.Frame(self.env_frame, bg=CARD)
        extra_frame.pack(fill="x", pady=(2, 0))
        # LDPlayer 信息
        ld_label = ld_info.get("detail", "未检测到")
        tk.Label(extra_frame, text=ld_label, font=("Microsoft YaHei", 9),
                 bg=CARD, fg=TEXT_SUB, anchor="w").pack(side="left", padx=(20, 0))
        # VT-x 信息
        vt_enabled = vt_info.get("enabled")
        if vt_enabled is True:
            vt_txt = "VT-x/AMD-V 已开启"
            vt_color = GREEN
        elif vt_enabled is False:
            vt_txt = "VT-x/AMD-V 未开启! 请进BIOS开启"
            vt_color = RED
        else:
            vt_txt = "VT-x/AMD-V 状态未知"
            vt_color = TEXT_LIGHT
        tk.Label(extra_frame, text=vt_txt, font=("Microsoft YaHei", 9),
                 bg=CARD, fg=vt_color, anchor="w").pack(side="left", padx=(20, 0))

        # 评分
        if score >= 80:
            score_color = GREEN
            score_text = f"环境评分: {score}/100 OK"
        elif score >= 50:
            score_color = YELLOW
            score_text = f"环境评分: {score}/100 WARNING"
        else:
            score_color = RED
            score_text = f"环境评分: {score}/100 FAIL"
        self.env_score_var.set(score_text)
        self.env_score_lbl.config(fg=score_color)

        # 详情文本
        detail_lines = []
        if issues:
            for _, issue in enumerate(issues, 1):
                icon = {"critical": "[!]", "warning": "[~]", "info": "[i]"}.get(issue["severity"], "-")
                detail_lines.append(f"{icon} [{issue['severity'].upper()}] {issue['message']}")
        else:
            detail_lines.append("环境正常，无冲突问题")

        self.env_detail_text.config(state="normal")
        self.env_detail_text.delete("1.0", tk.END)
        self.env_detail_text.insert("1.0", "\n".join(detail_lines))
        self.env_detail_text.config(state="disabled")

        # 显示/隐藏修复按钮
        can_fix = report.get("can_auto_fix", False)
        if can_fix:
            self.env_fix_btn.pack(side="left", padx=(0, 6))
            self.env_status_var.set(f"发现 {len(issues)} 个问题，点击「一键修复」")
        else:
            self.env_fix_btn.pack_forget()
            if not issues:
                self.env_status_var.set("环境正常 ✓")
            else:
                self.env_status_var.set(f"{len(issues)} 个问题，需手动处理")

    def _on_env_fix(self):
        """一键修复 — 关闭所有冲突功能"""
        if not messagebox.askyesno("一键修复",
                                    "将自动关闭以下功能（需要管理员权限）：\n"
                                    "  • Hyper-V\n"
                                    "  • Windows Hypervisor Platform\n"
                                    "  • Virtual Machine Platform\n"
                                    "  • VBS（基于虚拟化的安全）— 通过 bcdedit 禁用\n\n"
                                    "⚠ 部分功能关闭后需要「完全关机」（不是重启）才能生效。\n"
                                    "继续吗？"):
            return

        self.env_fix_btn.set_text("修复中...")
        self.env_fix_btn.config_bg(TEXT_LIGHT)
        self.env_status_var.set("正在关闭冲突功能...")

        def _work():
            try:
                results = apply_all_fixes()
                success_count = sum(1 for _, ok, _ in results if ok)
                total = len(results)

                lines = [f"修复完成：成功 {success_count}/{total}"]
                for fn, ok, msg in results:
                    lines.append(f"  {'✓' if ok else '✗'} {fn}: {msg}")

                status_msg = f"修复完成 ({success_count}/{total})，请手动重启电脑"
                detail_text = "\n".join(lines)
                self.root.after(0, lambda m=status_msg: self.env_status_var.set(m))
                self.root.after(0, lambda: self.env_fix_btn.set_text("一键修复"))
                self.root.after(0, lambda: self.env_fix_btn.config_bg(RED))
                self.root.after(0, lambda: self.env_detail_text.config(state="normal"))
                self.root.after(0, lambda: self.env_detail_text.delete("1.0", tk.END))
                self.root.after(0, lambda t=detail_text: self.env_detail_text.insert("1.0", t))
                self.root.after(0, lambda: self.env_detail_text.config(state="disabled"))
                # 重新检测
                self.root.after(1000, self._on_env_scan)
            except Exception as e:
                err_msg = f"修复失败: {str(e)}"
                self.root.after(0, lambda m=err_msg: self.env_status_var.set(m))
                self.root.after(0, lambda: self.env_fix_btn.set_text("一键修复"))
                self.root.after(0, lambda: self.env_fix_btn.config_bg(RED))

        threading.Thread(target=_work, daemon=True).start()


# ============================================================
# 入口（保留原样）
# ============================================================

SINGLE_INSTANCE_MUTEX_NAME = "Local\\EmulatorShutdownTool_v3"
_single_instance_mutex = None


def ensure_single_instance():
    """P0-1 修复: 单实例检测原来用 ctypes.get_last_error()，
    但 kernel32 是普通 windll（未开 use_last_error），拿到的永远是脏值，
    ERROR_ALREADY_EXISTS(183) 永远检测不到 → 多进程同时启动，
    造成配置加载 4 次 / 定时任务 4 路并发 / 快照恢复互相争抢文件（Permission denied）。
    现改用 WinDLL(use_last_error=True) + 句柄签名绑定，检测才真正生效。"""
    global _single_instance_mutex
    try:
        _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
        _k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        _k32.CreateMutexW.restype = ctypes.c_void_p  # 句柄可能是 64 位，防截断
        _single_instance_mutex = _k32.CreateMutexW(
            None, False, SINGLE_INSTANCE_MUTEX_NAME
        )
        if not _single_instance_mutex:
            return True
        err = ctypes.get_last_error()
        # 183 = ERROR_ALREADY_EXISTS：已有同名单实例互斥体（另一个进程在运行）
        # 5   = ERROR_ACCESS_DENIED：互斥体存在但属其他会话（同样视为已在运行）
        if err in (183, 5):
            return False
        return True
    except Exception:
        return True


def main():
    try:
        # P1 修复: 高 DPI 屏幕模糊 — 声明系统级 DPI 感知
        try:
            _shcore = ctypes.WinDLL('shcore', use_last_error=False)
            _shcore.SetProcessDpiAwareness(1)  # Win 8.1+ / Win11
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()  # Win 7 兜底
            except Exception:
                pass

        if not ensure_single_instance():
            # P0-1 附带修复: 开机自启（--nowindow）触发的重复实例静默退出，
            # 手动重复打开才提示，避免每次开机弹 N 个警告框
            if '--nowindow' in sys.argv:
                sys.exit(0)
            messagebox.showwarning("警告", "程序已经在运行中！\n请勿重复打开。")
            sys.exit(0)

        # P0-1: 清理历史重复自启项，避免开机拉起多个进程
        cleanup_duplicate_autostart()

        no_window = '--nowindow' in sys.argv

        if psutil is None and not getattr(sys, 'frozen', False):
            def _install_psutil():
                try:
                    subprocess.run(
                        [sys.executable, "-m", "pip", "install", "psutil", "-q"],
                        timeout=30, creationflags=subprocess.CREATE_NO_WINDOW
                    )
                    import psutil as psutil_module
                    globals()['psutil'] = psutil_module
                except Exception as _e:
                    pass
            threading.Thread(target=_install_psutil, daemon=True).start()

        root = tk.Tk()
        # 先设背景色再隐藏，避免白屏闪烁
        root.configure(bg=BG)
        root.withdraw()
        # 确保窗口已完全初始化
        root.update_idletasks()
        _app = EmulatorShutdownApp(root)
        # 确保所有 UI 渲染完成后再显示
        root.update_idletasks()
        if no_window:
            root.iconify()
        else:
            root.deiconify()
        root.mainloop()
    except Exception:
        try:
            tb = _traceback.format_exc()
            _log_append(f"\n[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}][{_HOST_TAG}] [主循环异常]\n{tb}\n")
            _flush_log()
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
