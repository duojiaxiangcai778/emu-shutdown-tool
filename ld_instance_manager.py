#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
雷电模拟器实例管理模块
- 路径自动探测
- 实例扫描与设置读写
- 配置快照保存/恢复
- 间隔启动
"""

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import winreg
from datetime import datetime

# ============================================================
# 路径自动探测
# ============================================================

# 自动探测结果缓存（模块级），避免重复全盘扫描
_AUTO_DETECT_CACHE = None
_AUTO_DETECT_CACHE_TIME = 0.0
_AUTO_DETECT_CACHE_TTL = 300

def auto_detect_paths(force=False):
    """
    自动探测 LDPlayer 安装路径和多开器路径
    返回: {
        "ld_path": "D:\\E\\LDPlayer9",
        "multiplayer_path": "D:\\E\\ldmutiplayer",
        "vms_config_dir": "D:\\E\\LDPlayer9\\vms\\config",
        "dnconsole": "D:\\E\\LDPlayer9\\dnconsole.exe",
        "dnmultiplayerex": "D:\\E\\ldmutiplayer\\dnmultiplayerex.exe",
    }
    """
    global _AUTO_DETECT_CACHE, _AUTO_DETECT_CACHE_TIME
    now = time.time()
    if not force and _AUTO_DETECT_CACHE is not None and (now - _AUTO_DETECT_CACHE_TIME) < _AUTO_DETECT_CACHE_TTL:
        return dict(_AUTO_DETECT_CACHE)

    result = {
        "ld_path": None,
        "multiplayer_path": None,
        "vms_config_dir": None,
        "dnconsole": None,
        "dnmultiplayerex": None,
    }

    # 策略1: 从运行中的进程获取路径
    ld_from_proc = _find_ld_from_process()
    mp_from_proc = _find_multiplayer_from_process()

    if ld_from_proc:
        result["ld_path"] = ld_from_proc
        result["dnconsole"] = os.path.join(ld_from_proc, "dnconsole.exe")

    if mp_from_proc:
        result["multiplayer_path"] = mp_from_proc
        result["dnmultiplayerex"] = os.path.join(mp_from_proc, "dnmultiplayerex.exe")

    # 策略2: 从 pathconfig.ini 读取 LDPlayer 路径（多开器配置文件，全盘搜索）
    if not result["ld_path"]:
        ld_from_pc = _find_ld_from_pathconfig()
        if ld_from_pc:
            result["ld_path"] = ld_from_pc
            result["dnconsole"] = os.path.join(ld_from_pc, "dnconsole.exe")

    # 策略3: 检查 pathconfig.ini（多开器配置）
    if not result["multiplayer_path"]:
        mp = _find_multiplayer_from_pathconfig()
        if mp:
            result["multiplayer_path"] = mp
            result["dnmultiplayerex"] = os.path.join(mp, "dnmultiplayerex.exe")

    # 策略3: 检查注册表
    if not result["ld_path"]:
        reg_path = _find_ld_from_registry()
        if reg_path:
            result["ld_path"] = reg_path
            result["dnconsole"] = os.path.join(reg_path, "dnconsole.exe")

    # 策略4: 扫描常见路径
    if not result["ld_path"]:
        found = _scan_common_paths()
        if found:
            result["ld_path"] = found
            result["dnconsole"] = os.path.join(found, "dnconsole.exe")

    # 补充: 多开器路径如果没找到，尝试在 LDPlayer 同级目录搜索
    if not result["multiplayer_path"] and result["ld_path"]:
        parent = os.path.dirname(result["ld_path"])
        mp_siblings = _find_multiplayer_nearby(parent)
        if mp_siblings:
            result["multiplayer_path"] = mp_siblings
            result["dnmultiplayerex"] = os.path.join(mp_siblings, "dnmultiplayerex.exe")

    # 找 vms config 目录
    if result["ld_path"]:
        vms_cfg = os.path.join(result["ld_path"], "vms", "config")
        if os.path.isdir(vms_cfg):
            result["vms_config_dir"] = vms_cfg
        else:
            # 可能在多开器目录下
            for mp_base in [result["multiplayer_path"], result["ld_path"]]:
                if mp_base:
                    vms_cfg = os.path.join(mp_base, "vms", "config")
                    if os.path.isdir(vms_cfg):
                        result["vms_config_dir"] = vms_cfg
                        break

    # 补充 MuMu 路径检测（跨电脑兼容）
    mumu_info = auto_detect_mumu()
    if mumu_info.get("manager_path"):
        result["mumu_manager_path"] = mumu_info["manager_path"]

    _AUTO_DETECT_CACHE = result
    _AUTO_DETECT_CACHE_TIME = time.time()
    return result


def _find_ld_from_process():
    """从运行中的 LDPlayer 进程获取安装路径（优先选含 vms/config 的）"""
    try:
        # wmic 可能在新版 Windows 被废弃，用 PowerShell Get-CimInstance 作为主检测方式
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'dnplayer|ldplayer|dnconsole|ldconsole|ldplayerservice' } | Select-Object -ExpandProperty ExecutablePath"],
            capture_output=True, text=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        candidates = []
        for line in r.stdout.strip().split('\n'):
            line = line.strip()
            if line.lower().endswith(('.exe',)) and os.path.isfile(line):
                candidates.append(os.path.dirname(line))
        # wmic 备用
        if not candidates:
            r2 = subprocess.run(
                ['wmic', 'process', 'where',
                 "name='dnplayer.exe' or name='ldplayer.exe' or name='dnconsole.exe' or name='ldplayerservice.exe'",
                 'get', 'ExecutablePath'],
                capture_output=True, text=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW
            )
            for line in r2.stdout.strip().split('\n'):
                line = line.strip()
                if line.lower().endswith(('.exe',)) and os.path.isfile(line):
                    candidates.append(os.path.dirname(line))
        # 优先返回含 vms/config 的路径（正确安装），其次返回第一个
        for c in candidates:
            if os.path.isdir(os.path.join(c, "vms", "config")):
                return c
        if candidates:
            return candidates[0]
    except Exception as _e:
        pass
    return None


def _find_multiplayer_from_process():
    """从运行中的多开器进程获取路径"""
    try:
        r = subprocess.run(
            ['wmic', 'process', 'where', "name='dnmultiplayerex.exe'",
             'get', 'ExecutablePath'],
            capture_output=True, text=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        for line in r.stdout.strip().split('\n'):
            line = line.strip()
            if line.lower().endswith(('.exe',)) and os.path.isfile(line):
                return os.path.dirname(line)
    except Exception as _e:
        pass
    return None


def _find_multiplayer_from_pathconfig():
    """从 pathconfig.ini 获取多开器路径"""
    for base in _get_all_drives():
        for name in ['ldmutiplayer', 'LDPlayer', 'ldplayer']:
            pf = os.path.normpath(os.path.join(base, name, 'pathconfig.ini'))
            if os.path.isfile(pf):
                try:
                    with open(pf, 'r', encoding='utf-8') as f:
                        content = f.read()
                    for line in content.splitlines():
                        if line.startswith('player9='):
                            val = line.split('=', 1)[1].strip()
                            if os.path.isdir(val):
                                # 多开器目录是 pathconfig.ini 所在目录
                                mp_dir = os.path.dirname(pf)
                                # 但 pathconfig.ini 可能在多开器子目录
                                # 检查当前目录是否有多开器
                                if os.path.isfile(os.path.join(mp_dir, 'dnmultiplayerex.exe')):
                                    return mp_dir
                                # 检查上一级
                                parent = os.path.dirname(mp_dir)
                                if os.path.isfile(os.path.join(parent, 'dnmultiplayerex.exe')):
                                    return parent
                                # 直接返回 LDPlayer 路径（多开器可能在同一个目录）
                                return val
                except Exception as _e:
                    pass
                    continue
    return None


def _find_ld_from_registry():
    """从 Windows 注册表查找 LDPlayer 安装路径"""
    reg_paths = [
        (winreg.HKEY_CURRENT_USER, r"Software\LDPlayer\LDPlayer9"),
        (winreg.HKEY_CURRENT_USER, r"Software\LDPlayer\LDPlayer8"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\LDPlayer\LDPlayer9"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\LDPlayer\LDPlayer8"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\LDPlayer"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\LDPlayer"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\LDPlayer"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\LDPlayer"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Changzhi\LDPlayer"),
    ]
    for hkey, subkey in reg_paths:
        try:
            key = winreg.OpenKey(hkey, subkey, 0, winreg.KEY_READ)
        except Exception as _e:
            pass
            continue
        try:
            for val_name in ['InstallPath', 'Path', 'InstallDir', '']:
                try:
                    val, _ = winreg.QueryValueEx(key, val_name)
                    if val and os.path.isdir(val) and os.path.isfile(os.path.join(val, 'dnconsole.exe')):
                        return val
                except FileNotFoundError:
                    continue
        finally:
            try:
                winreg.CloseKey(key)
            except Exception as _e:
                pass
    return None


def _find_ld_from_pathconfig():
    """全盘搜索 pathconfig.ini，读取 player9=xxx 获取 LDPlayer 安装路径"""
    for drive in _get_all_drives():
        for root, dirs, files in os.walk(drive):
            if 'pathconfig.ini' in files:
                try:
                    with open(os.path.join(root, 'pathconfig.ini'), 'r', encoding='utf-8') as f:
                        for line in f:
                            line = line.strip()
                            if line.startswith('player') and '=' in line:
                                path = line.split('=', 1)[1].strip().strip('"\'')
                                # 尝试拼接 dnconsole.exe 确认
                                for _ in [path, os.path.join(path, 'dnconsole.exe')]:
                                    if os.path.isfile(os.path.join(path, 'dnconsole.exe')):
                                        return os.path.normpath(path)
                except Exception as _e:
                    pass
            # 限制深度 5 层
            depth = root.replace(drive, "").count(os.sep)
            if depth >= 5:
                dirs.clear()
    return None


def _scan_common_paths():
    """遍历所有盘符搜索 dnconsole.exe/ldconsole.exe（不预设目录名，覆盖任意安装路径）"""
    for drive in _get_all_drives():
        for root, dirs, files in os.walk(drive):
            for name in ['dnconsole.exe', 'ldconsole.exe']:
                if name in files:
                    return os.path.dirname(os.path.join(root, name))
            # 限制深度 4 层
            depth = root.replace(drive, "").count(os.sep)
            if depth >= 4:
                dirs.clear()
    return None


def _find_multiplayer_nearby(parent_dir):
    """在父目录附近查找多开器"""
    names = ['ldmutiplayer', 'LDPlayer', 'ldplayer']
    for name in names:
        candidate = os.path.join(parent_dir, name)
        if os.path.isfile(os.path.join(candidate, 'dnmultiplayerex.exe')):
            return candidate
        # 搜索父目录下一层
        try:
            for item in os.listdir(parent_dir):
                sub = os.path.join(parent_dir, item)
                if os.path.isdir(sub) and os.path.isfile(os.path.join(sub, 'dnmultiplayerex.exe')):
                    return sub
        except Exception as _e:
            pass
    return None


def _get_all_drives():
    """获取所有可用盘符"""
    drives = []
    for letter in 'CDEFGHIJKLMNOPQRSTUVWXYZ':
        d = f"{letter}:\\"
        if os.path.exists(d):
            drives.append(d)
    return drives


# ============================================================
# 实例扫描
# ============================================================

def scan_instances(vms_config_dir):
    """
    扫描所有实例，返回实例列表
    支持两种目录结构：
      a) vms/config/leidian0.config  （旧版 .config 文件）
      b) vms/leidian0/leidian0.config 或 vms/leidian0/config.json （新版目录）
    每个实例: {
        "name": "leidian0",
        "config_path": "...",
        "settings": { ... },
        "running": False,
    }
    """
    instances = []
    if not vms_config_dir or not os.path.isdir(vms_config_dir):
        return instances

    # 策略1: 从 vms_config_dir 里找 leidian*.config 文件
    _scan_config_files(vms_config_dir, instances)

    # 策略2: 如果没找到，可能是新版目录结构
    # vms_config_dir 可能是 vms/config/，子实例可能在 vms/leidian0/
    if not instances:
        parent = os.path.dirname(vms_config_dir)  # vms/config -> vms
        if parent and os.path.isdir(parent):
            _scan_instance_dirs(parent, instances)

    # 策略3: 如果 vms_config_dir 自身就是 vms/（不是 vms/config/）
    if not instances:
        _scan_instance_dirs(vms_config_dir, instances)

    # 按编号排序
    instances.sort(key=lambda x: x['name'])
    return instances


def _scan_config_files(config_dir, instances):
    """从 config 目录扫描 leidian*.config 文件"""
    try:
        for fname in os.listdir(config_dir):
            if not fname.startswith('leidian') or not fname.endswith('.config'):
                continue
            name = fname.replace('.config', '')
            if name == 'leidians':
                continue
            config_path = os.path.join(config_dir, fname)
            if os.path.isfile(config_path):
                settings = read_instance_config(config_path)
                instances.append({
                    "name": name,
                    "config_path": config_path,
                    "settings": settings,
                    "running": False,
                })
    except Exception as _e:
        pass


def _scan_instance_dirs(vms_dir, instances):
    """从 vms 目录扫描 leidianN/ 子目录中的配置文件"""
    try:
        for entry in sorted(os.listdir(vms_dir)):
            if not entry.startswith('leidian'):
                continue
            sub = os.path.join(vms_dir, entry)
            if not os.path.isdir(sub):
                continue
            # 找子目录里的配置文件
            config_path = None
            for cfg_name in [f"{entry}.config", "config.json", "config.cfg"]:
                cp = os.path.join(sub, cfg_name)
                if os.path.isfile(cp):
                    config_path = cp
                    break
            if not config_path:
                # 子目录中任意 .config 文件
                for f in os.listdir(sub):
                    if f.endswith('.config'):
                        config_path = os.path.join(sub, f)
                        break
            if not config_path:
                continue
            settings = read_instance_config(config_path)
            instances.append({
                "name": entry,
                "config_path": config_path,
                "settings": settings,
                "running": False,
            })
    except Exception as _e:
        pass


def check_running_instances(instances, dnconsole_path=None):
    """检查哪些实例正在运行
    优先使用 dnconsole.exe list2 / runninglist 获得准确结果
    回退到 wmic 方式
    """
    running_names = set()

    if dnconsole_path and os.path.isfile(dnconsole_path):
        import concurrent.futures as _cf

        def _try_list2():
            r = subprocess.run(
                [dnconsole_path, 'list2'],
                capture_output=True, text=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW
            )
            if r.returncode == 0 and r.stdout.strip():
                names = set()
                for line in r.stdout.strip().splitlines():
                    parts = line.split(',')
                    if len(parts) >= 6:
                        name = parts[1].strip()
                        status = parts[5].strip()
                        if status == '1' and name.startswith('leidian'):
                            names.add(name)
                return names
            return None

        def _try_runninglist():
            r = subprocess.run(
                [dnconsole_path, 'runninglist'],
                capture_output=True, text=True, timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW
            )
            if r.returncode == 0 and r.stdout.strip():
                names = set()
                for line in r.stdout.strip().splitlines():
                    line = line.strip()
                    if line.startswith('leidian'):
                        names.add(line)
                return names
            return None

        # 并行尝试 list2 和 runninglist，谁先返回有效数据用谁
        with _cf.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_try_list2)
            f2 = pool.submit(_try_runninglist)
            for f in _cf.as_completed([f1, f2], timeout=12):
                try:
                    result = f.result()
                    if result:
                        running_names = result
                        break
                except Exception:
                    continue  # noqa: S112 一个失败继续等另一个

        if running_names:
            for inst in instances:
                inst['running'] = inst['name'] in running_names
            return

    # 回退方式: wmic 通过命令行检测
    try:
        r = subprocess.run(
            ['wmic', 'process', 'where',
             "name like '%Headless%' or name='dnplayer.exe' or name='ldplayer.exe'",
             'get', 'CommandLine'],
            capture_output=True, text=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        for line in r.stdout.splitlines():
            for inst in instances:
                name = inst['name']
                # 使用单词边界匹配，避免 "leidian1" 误匹配 "leidian10"
                if re.search(r'(?<![a-zA-Z0-9])' + re.escape(name) + r'(?![a-zA-Z0-9])', line):
                    running_names.add(name)
    except Exception as _e:
        pass

    for inst in instances:
        inst['running'] = inst['name'] in running_names


# ============================================================
# 配置读写
# ============================================================

def read_instance_config(config_path):
    """读取实例配置文件"""
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {}


def write_instance_config(config_path, settings):
    """写入实例配置文件"""
    try:
        with open(config_path, 'w', encoding='utf-8') as f:
            json.dump(settings, f, ensure_ascii=False, indent=4)
        return True, ""
    except Exception as e:
        return False, str(e)


def get_instance_summary(settings):
    """从配置中提取摘要信息"""
    summary = {
        "resolution": f"{settings.get('advancedSettings.resolution', {}).get('width', '?')}x"
                      f"{settings.get('advancedSettings.resolution', {}).get('height', '?')}",
        "cpu": settings.get('advancedSettings.cpuCount', '?'),
        "memory": settings.get('advancedSettings.memorySize', '?'),
        "root": settings.get('basicSettings.rootMode', False),
        "auto_run": settings.get('basicSettings.autoRun', False),
        "fps": settings.get('basicSettings.fps', '?'),
        "name": settings.get('statusSettings.playerName', ''),
    }
    return summary


# ============================================================
# 配置快照
# ============================================================

def save_snapshot(vms_config_dir, multiplayer_config_dir, snapshot_base_dir, mumu_vms_dir=None):
    """
    保存配置快照（同时备份 LDPlayer + MuMu 配置）
    返回: (快照目录路径, 消息)
    """
    if not vms_config_dir or not os.path.isdir(vms_config_dir):
        # LDPlayer 不可用时只备份 MuMu
        vms_config_dir = None
        _log_error("[SNAP] vms_config_dir 不可用，仅备份 MuMu")

    timestamp = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    snap_dir = os.path.join(snapshot_base_dir, timestamp)
    _log_info(f"[SNAP] save_snapshot 开始: vms_config_dir={vms_config_dir}, mumu_vms_dir={mumu_vms_dir}")
    try:
        os.makedirs(snap_dir, exist_ok=True)

        # ---- 备份 LDPlayer 实例配置 ----
        count = 0
        if vms_config_dir:
            for fname in os.listdir(vms_config_dir):
                if fname.endswith('.config') and fname != 'leidians.config':
                    src = os.path.join(vms_config_dir, fname)
                    shutil.copy2(src, os.path.join(snap_dir, fname))
                    count += 1
            # 也备份全局配置（不计入实例数）
            global_cfg = os.path.join(vms_config_dir, 'leidians.config')
            if os.path.isfile(global_cfg):
                shutil.copy2(global_cfg, os.path.join(snap_dir, 'leidians.config'))
        _log_info(f"[SNAP] LDPlayer 实例配置找到 {count} 个")
        if count == 0 and vms_config_dir:
            try:
                _log_info(f"[SNAP] vms_config_dir 内容: {os.listdir(vms_config_dir)}")
            except Exception as _e:
                pass

        # 全局配置已在上面备份，这里不再重复复制

        # ---- 备份 MuMu 实例配置 ----
        mumu_count = 0
        if mumu_vms_dir and os.path.isdir(mumu_vms_dir):
            # 在快照目录下建 mumu_configs/ 子目录
            mumu_snap = os.path.join(snap_dir, "mumu_configs")
            os.makedirs(mumu_snap, exist_ok=True)
            for entry in sorted(os.listdir(mumu_vms_dir)):
                # 引擎版本会变（12.0 → 15.0），按目录名模式匹配而不是写死版本
                if not parse_mumu_vm_dir(entry):
                    continue
                cfg_src = os.path.join(mumu_vms_dir, entry, "configs", "vm_config.json")
                if os.path.isfile(cfg_src):
                    try:
                        shutil.copy2(cfg_src, os.path.join(mumu_snap, f"{entry}.json"))
                        mumu_count += 1
                    except Exception as _e:
                        pass

        # 写入元信息
        meta = {
            "timestamp": timestamp,
            "ldplayer_count": count,
            "mumu_count": mumu_count,
            "vms_config_dir": vms_config_dir,
            "multiplayer_config_dir": multiplayer_config_dir,
            "mumu_vms_dir": mumu_vms_dir,
        }
        with open(os.path.join(snap_dir, 'snapshot_meta.json'), 'w', encoding='utf-8') as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)

        parts = [f"已备份 LDPlayer {count} 个实例"]
        if mumu_count:
            parts.append(f"MuMu {mumu_count} 个实例")
        return snap_dir, "、".join(parts)
    except Exception as e:
        return None, f"保存失败: {str(e)}"


def restore_snapshot(snapshot_dir, vms_config_dir, multiplayer_config_dir, mumu_vms_dir=None):
    """
    恢复配置快照（同时恢复 LDPlayer + MuMu 配置）

    容错与 save_snapshot 对齐：任一侧目录不可用只跳过该侧，
    不再让整个恢复直接失败（否则 MuMu-only 机器上所有快照都恢复不了）。
    返回: (成功数, 消息)
    """
    if not os.path.isdir(snapshot_dir):
        return 0, "快照目录不存在"

    restored = 0
    errors = []
    skips = []

    # 恢复 LDPlayer 实例配置（排除全局配置 leidians.config）
    vms_ok = bool(vms_config_dir) and os.path.isdir(vms_config_dir)
    if vms_ok:
        for fname in os.listdir(snapshot_dir):
            if fname.endswith('.config') and fname.startswith('leidian') and fname != 'leidians.config':
                src = os.path.join(snapshot_dir, fname)
                dst = os.path.join(vms_config_dir, fname)
                try:
                    shutil.copy2(src, dst)
                    restored += 1
                except Exception as e:
                    errors.append(f"{fname}: {e}")

        # 恢复全局配置到 vms_config_dir（leidians.config 在此目录）
        global_cfg = os.path.join(snapshot_dir, 'leidians.config')
        if os.path.isfile(global_cfg):
            try:
                shutil.copy2(global_cfg, os.path.join(vms_config_dir, 'leidians.config'))
            except Exception as e:
                errors.append(f"leidians.config: {e}")
    else:
        skips.append("雷电配置目录不可用，已跳过雷电部分")

    # 恢复 MuMu 实例配置
    mumu_restored = 0
    mumu_snap = os.path.join(snapshot_dir, "mumu_configs")
    snap_has_mumu = os.path.isdir(mumu_snap) and any(
        f.endswith(".json") for f in os.listdir(mumu_snap))
    mumu_ok = bool(mumu_vms_dir) and os.path.isdir(mumu_vms_dir)
    if snap_has_mumu and mumu_ok:
        # 目录名里的引擎版本会随升级变化（MuMuPlayer-12.0-0 → 15.0-0），
        # 精确名匹配不上时按实例号回退匹配，取同实例号下引擎版本最高的目录
        current_vms = {}
        for entry in os.listdir(mumu_vms_dir):
            parsed = parse_mumu_vm_dir(entry)
            if not parsed or not os.path.isdir(os.path.join(mumu_vms_dir, entry)):
                continue
            ver, idx = parsed
            if idx not in current_vms or ver > current_vms[idx][0]:
                current_vms[idx] = (ver, entry)
        for fname in os.listdir(mumu_snap):
            if not fname.endswith(".json"):
                continue
            inst_name = fname[:-len(".json")]  # MuMuPlayer-12.0-0
            inst_dir = os.path.join(mumu_vms_dir, inst_name)
            if not os.path.isdir(inst_dir):
                parsed = parse_mumu_vm_dir(inst_name)
                if parsed and parsed[1] in current_vms:
                    inst_dir = os.path.join(mumu_vms_dir, current_vms[parsed[1]][1])
            if not os.path.isdir(inst_dir):
                errors.append(f"{inst_name}: 本机不存在对应实例目录")
                continue
            dst = os.path.join(inst_dir, "configs", "vm_config.json")
            try:
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copy2(os.path.join(mumu_snap, fname), dst)
                mumu_restored += 1
            except Exception as e:
                errors.append(f"{fname}: {e}")
    elif snap_has_mumu and not mumu_ok:
        skips.append("MuMu 实例目录不可用，已跳过 MuMu 部分")

    parts = []
    if vms_ok:
        parts.append(f"已恢复雷电 {restored} 个实例")
    if snap_has_mumu and mumu_ok:
        parts.append(f"已恢复 MuMu {mumu_restored} 个实例")
    parts.extend(skips)
    if errors:
        parts.append(f"{len(errors)} 个失败: " + "; ".join(errors))
    msg = "、".join(parts) if parts else "快照为空，没有可恢复的内容"
    return restored + mumu_restored, msg


def list_snapshots(snapshot_base_dir):
    """列出所有快照"""
    snapshots = []
    if not os.path.isdir(snapshot_base_dir):
        return snapshots
    for name in sorted(os.listdir(snapshot_base_dir), reverse=True):
        snap_dir = os.path.join(snapshot_base_dir, name)
        if os.path.isdir(snap_dir):
            meta_path = os.path.join(snap_dir, 'snapshot_meta.json')
            meta = {}
            if os.path.isfile(meta_path):
                try:
                    with open(meta_path, 'r', encoding='utf-8') as f:
                        meta = json.load(f)
                except Exception as _e:
                    pass
            ld_cnt = meta.get("ldplayer_count")
            if ld_cnt is None:
                ld_cnt = meta.get("instance_count", 0)
            mm_cnt = meta.get("mumu_count", 0)
            try:
                total = int(ld_cnt or 0) + int(mm_cnt or 0)
            except (ValueError, TypeError):
                total = 0
            snapshots.append({
                "name": name,
                "path": snap_dir,
                "instance_count": total,
                "ldplayer_count": ld_cnt,
                "mumu_count": mm_cnt,
                "timestamp": meta.get("timestamp", name),
            })
    return snapshots


# ============================================================
# 间隔启动
# ============================================================

def _extract_index(instance_name):
    """
    从实例名中提取索引号
    实例命名规则: "leidian0", "leidian1", "leidian2"...
    索引就是末尾的数字
    返回 int 或 None（提取失败）
    """
    match = re.search(r'(\d+)$', instance_name)
    if match:
        return int(match.group(1))
    return None


def launch_instance(dnconsole_path, instance_name, timeout=30):
    """
    启动单个实例。
    优先用 subprocess.run 免 UAC，ShellExecuteW(runas) 仅做提权回退。
    启动后校验进程是否真正运行。
    返回: (成功, 消息)
    """
    if not os.path.isfile(dnconsole_path):
        _log_error("[LAUNCH]", f"dnconsole 不存在: {dnconsole_path}")
        return False, f"dnconsole.exe 不存在: {dnconsole_path}"

    # 从实例名中提取索引
    index = _extract_index(instance_name)
    if index is not None:
        params = f'launch --index {index}'
        launch_args = ['launch', '--index', str(index)]
    else:
        params = f'launch --name {instance_name}'
        launch_args = ['launch', '--name', instance_name]

    _log_error("[LAUNCH]", f"启动 {instance_name} (index={index})")
    directory = os.path.dirname(dnconsole_path)
    err_code = 0

    def _check_running():
        """启动后校验：调用 dnconsole list2 看实例是否在运行"""
        try:
            r = subprocess.run(
                [dnconsole_path, 'list2'],
                capture_output=True, text=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW
            )
            # list2 输出格式：index,name,title,...,status(第6列=1运行中)
            for line in r.stdout.strip().split('\n'):
                if not line.strip():
                    continue
                parts = line.split(',')
                if len(parts) < 6:
                    continue
                if index is not None:
                    if parts[0].strip() != str(index):
                        continue
                else:
                    # 没有索引时按实例名匹配第2列
                    if parts[1].strip() != instance_name:
                        continue
                running = parts[5].strip() == '1'
                _log_error("[LAUNCH]", f"_check_running: {instance_name} running={running}")
                return running
            _log_error("[LAUNCH]", f"_check_running: {instance_name} 未在 list2 中找到")
            return False
        except Exception as e:
            _log_error("[LAUNCH]", f"_check_running 异常: {e}")
            return False

    # 尝试方式1: subprocess.run（免UAC，适合无人值守定时启动）
    try:
        _log_error("[LAUNCH]", f"方式1: subprocess.run {instance_name}")
        r = subprocess.run(
            [dnconsole_path] + launch_args,
            capture_output=True, text=True, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        _log_error("[LAUNCH]", f"subprocess returncode={r.returncode}")
        if r.returncode == 0:
            time.sleep(3)
            if _check_running():
                _log_error("[LAUNCH]", f"{instance_name} 启动成功（方式1）")
                return True, f"{instance_name} 启动成功"
            else:
                # 进程未启动，等待再等几秒
                time.sleep(5)
                if _check_running():
                    _log_error("[LAUNCH]", f"{instance_name} 启动成功（方式1+延迟）")
                    return True, f"{instance_name} 启动成功（延迟）"
                _log_error("[LAUNCH]", f"{instance_name} 启动失败：dnconsole 返回0但进程未运行")
                return False, f"{instance_name} 启动失败：dnconsole 返回成功但进程未运行"
        raw = (r.stdout.strip() or r.stderr.strip() or "")
        _log_error("[LAUNCH]", f"subprocess 返回非0: {raw[:100]}")
        if "Usage:" in raw or "Commands :" in raw or "dnconsole <command>" in raw.lower():
            return False, f"启动失败，参数错误（实例: {instance_name}）"
    except Exception as e:
        _log_error("[LAUNCH]", f"方式1 异常: {e}")

    # 尝试方式2: ShellExecuteW (runas 提权，可能弹UAC)
    _log_error("[LAUNCH]", f"方式2: ShellExecuteW {instance_name}")
    try:
        shell32 = ctypes.windll.shell32
        shell32.ShellExecuteW.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
            ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int,
        ]
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        h_instance = shell32.ShellExecuteW(
            None, "runas", dnconsole_path, params, directory, 0
        )
        h_val = h_instance.value if h_instance else 0
        _log_error("[LAUNCH]", f"ShellExecuteW 返回值={h_val}")
        if h_val and h_val > 32:
            time.sleep(3)
            if _check_running():
                _log_error("[LAUNCH]", f"{instance_name} 启动成功（方式2）")
                return True, f"{instance_name} 启动成功（提权）"
            time.sleep(5)
            if _check_running():
                _log_error("[LAUNCH]", f"{instance_name} 启动成功（方式2+延迟）")
                return True, f"{instance_name} 启动成功（提权+延迟）"
            _log_error("[LAUNCH]", f"{instance_name} 启动失败：ShellExecuteW >32 但进程未运行")
            return False, f"{instance_name} 启动失败：ShellExecuteW 成功但进程未运行"
        err_code = h_val or 0
    except Exception as e:
        _log_error("[LAUNCH]", f"方式2 异常: {e}")
        return False, f"{instance_name} 启动失败: {e}"

    _log_error("[LAUNCH]", f"{instance_name} 全部方式失败 (err={err_code})")
    return False, f"{instance_name} 失败 (err={err_code})"


def staggered_launch(dnconsole_path, instance_names, interval_seconds=5,
                     on_status=None, on_progress=None):
    """
    间隔启动多个实例（同步执行，会阻塞）
    on_status: fn(text) 状态回调
    on_progress: fn(current, total) 进度回调
    返回: [(实例名, 成功, 消息), ...]
    """
    results = []
    total = len(instance_names)
    for i, name in enumerate(instance_names):
        if on_status:
            on_status(f"正在启动 {name} ({i+1}/{total})...")
        if on_progress:
            on_progress(i, total)

        ok, msg = launch_instance(dnconsole_path, name)
        results.append((name, ok, msg))

        if on_status:
            on_status(msg)

        # 间隔等待（最后一个不等）
        if i < total - 1 and interval_seconds > 0:
            if on_status:
                on_status(f"等待 {interval_seconds} 秒后启动下一个...")
            for sec in range(interval_seconds, 0, -1):
                if on_status:
                    on_status(f"等待 {sec} 秒...")
                time.sleep(1)

    if on_progress:
        on_progress(total, total)
    return results


# ============================================================
# 配置持久化（工具自身的配置）
# ============================================================

def _tool_config_dir():
    """获取工具配置目录（exe所在目录）"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


TOOL_CONFIG_FILE = os.path.join(_tool_config_dir(), "instance_config.json")
SNAPSHOT_DIR = os.path.join(_tool_config_dir(), "快照")

# 确保快照目录存在
def _ensure_snapshot_dir():
    """确保快照目录存在"""
    try:
        os.makedirs(SNAPSHOT_DIR, exist_ok=True)
    except Exception as _e:
        pass

_ensure_snapshot_dir()


def load_tool_config():
    """加载工具配置"""
    try:
        if os.path.isfile(TOOL_CONFIG_FILE):
            with open(TOOL_CONFIG_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception as _e:
        pass
    return {}


def save_tool_config(config):
    """保存工具配置（原子写入：先写.tmp再rename）"""
    tmp = TOOL_CONFIG_FILE + ".tmp"
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        os.replace(tmp, TOOL_CONFIG_FILE)
        return True
    except Exception:
        try:
            if os.path.isfile(tmp):
                os.remove(tmp)
        except Exception as _e:
            pass
        return False


# ============================================================
# 模拟器环境检测模块
# ============================================================

# Windows 功能名称常量
FEATURE_HYPERV_ALL = "Microsoft-Hyper-V-All"
FEATURE_HYPERV_PLATFORM = "HypervisorPlatform"
FEATURE_VMP = "VirtualMachinePlatform"
FEATURE_WSL = "Microsoft-Windows-Subsystem-Linux"
FEATURE_CONTAINER = "Containers-DisposableClientVM"

FEATURE_LABELS = {
    FEATURE_HYPERV_ALL: "Hyper-V（完整虚拟化）",
    FEATURE_HYPERV_PLATFORM: "Windows Hypervisor Platform",
    FEATURE_VMP: "Virtual Machine Platform",
}

FEATURE_EMULATOR_IMPACT = {
    "冲突（必须关闭）": [FEATURE_HYPERV_ALL, FEATURE_HYPERV_PLATFORM],
    "可能冲突": [FEATURE_VMP],
    "推荐关闭运行时冲突": ["VirtualizationBasedSecurity"],
}


def _run_powershell(cmd, timeout=20):
    """运行 PowerShell 命令并返回 stdout"""
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True, text=True, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        return r.stdout.strip(), r.returncode
    except Exception:
        return "", -1


def check_windows_feature(feature_name):
    """检查 Windows 功能是否启用
    返回: {"name": ..., "enabled": bool, "raw": ...}
    """
    try:
        out, rc = _run_powershell(
            f"Get-WindowsOptionalFeature -Online -FeatureName {feature_name} | "
            f"Select-Object -ExpandProperty State"
        )
        if rc == 0 and out:
            enabled = "Enabled" in out
            return {
                "name": feature_name,
                "label": FEATURE_LABELS.get(feature_name, feature_name),
                "enabled": enabled,
                "raw": out,
            }
    except Exception as _e:
        pass
    return {"name": feature_name, "label": feature_name, "enabled": None, "raw": ""}


def check_all_windows_features():
    """检查所有与模拟器相关的 Windows 功能状态"""
    features = []
    for fn in [FEATURE_HYPERV_ALL, FEATURE_HYPERV_PLATFORM, FEATURE_VMP]:
        features.append(check_windows_feature(fn))

    # VBS / Credential Guard 特殊检测
    vbs_status = _check_virtualization_based_security()
    features.append(vbs_status)

    return features


def _check_virtualization_based_security():
    """检查 Virtualization-Based Security (VBS) 状态"""
    try:
        out, rc = _run_powershell(
            "Get-CimInstance -Namespace root\\Microsoft\\Windows\\DeviceGuard "
            "-Class Win32_DeviceGuard -ErrorAction SilentlyContinue | "
            "Select-Object -ExpandProperty VirtualizationBasedSecurityStatus"
        )
        if rc == 0 and out:
            try:
                status = int(out.strip())
                # 0=Off, 1=On but not running, 2=On and running
                enabled = status >= 1
                labels = {0: "未启用", 1: "已启用（未运行）", 2: "运行中"}
                return {
                    "name": "VirtualizationBasedSecurity",
                    "label": "基于虚拟化的安全 (VBS)",
                    "enabled": enabled,
                    "raw": labels.get(status, f"状态码 {status}"),
                }
            except ValueError:
                pass
    except Exception as _e:
        pass
    return {"name": "VirtualizationBasedSecurity", "label": "VBS", "enabled": None, "raw": ""}


def check_virtualization_cpu():
    """检查 CPU 是否开启硬件虚拟化 (VT-x/AMD-V)"""
    try:
        out, rc = _run_powershell(
            "Get-CimInstance Win32_Processor | "
            "Select-Object -ExpandProperty VirtualizationFirmwareEnabled"
        )
        if rc == 0 and out:
            enabled = "True" in out
            return {"name": "CPU_VTx", "label": "CPU 虚拟化 (VT-x/AMD-V)", "enabled": enabled, "raw": out.strip()}
    except Exception as _e:
        pass
    return {"name": "CPU_VTx", "label": "CPU 虚拟化 (VT-x/AMD-V)", "enabled": None, "raw": ""}


def check_ldplayer_hyperv_version():
    """检测已安装的 LDPlayer 是标准版还是 Hyper-V 版
    返回: {"version": "standard" / "hyperv" / "unknown", "detail": str}
    """
    # 通过检查 vbox64 目录存在与否来判断
    # 标准版有 vbox64/ 目录，Hyper-V 版没有
    found_dir = None
    for p in ["ld_path", "multiplayer_path"]:
        d = None
        config = load_tool_config()
        if "paths" in config:
            d = config["paths"].get(p)
        if d and os.path.isdir(d):
            found_dir = d
            break

    if not found_dir:
        return {"version": "unknown", "detail": "未检测到 LDPlayer 安装路径"}

    # 检查关键文件
    has_vbox = os.path.isdir(os.path.join(found_dir, "vbox64"))
    has_vbox_dll = os.path.isfile(os.path.join(found_dir, "vbox64", "VBoxRT.dll"))

    # 检查是否有 hyperv 相关文件
    hyperv_files = [
        "ldvirtuahyperv.dll", "ldvirtuahyperv64.dll",
    ]
    has_hyperv_dll = any(os.path.isfile(os.path.join(found_dir, f)) for f in hyperv_files)

    if has_vbox and has_vbox_dll:
        return {"version": "standard", "detail": "标准版（基于 VirtualBox，与 Hyper-V 冲突）"}
    elif has_hyperv_dll:
        return {"version": "hyperv", "detail": "Hyper-V 兼容版"}
    elif has_vbox and not has_vbox_dll:
        return {"version": "unknown", "detail": "vbox64 目录存在但 VBoxRT.dll 缺失，版本未知"}
    else:
        # 进一步检查配置文件
        ld_config = os.path.join(found_dir, "ld_config.ini")
        if os.path.isfile(ld_config):
            try:
                with open(ld_config, "r", encoding="utf-8") as f:
                    content = f.read()
                if "hyperv" in content.lower():
                    return {"version": "hyperv", "detail": "Hyper-V 兼容版（配置含 hyperv 标识）"}
            except Exception as _e:
                pass
        return {"version": "standard", "detail": "疑似标准版（默认判断）"}


def get_emulator_environment_report():
    """获取完整的模拟器环境检测报告"""
    report = {
        "features": check_all_windows_features(),
        "cpu_vt": check_virtualization_cpu(),
        "ldplayer": check_ldplayer_hyperv_version(),
        "issues": [],
        "can_auto_fix": False,
        "overall_score": 100,
    }

    deductions = 0
    ld_version = report["ldplayer"]["version"]

    for f in report["features"]:
        name = f["name"]
        enabled = f["enabled"]

        if enabled is None:
            continue

        # 冲突判断逻辑
        if name == FEATURE_HYPERV_ALL and enabled:
            if ld_version == "standard":
                report["issues"].append({
                    "feature": name,
                    "severity": "critical",
                    "message": "Hyper-V 已启用，与 LDPlayer 标准版冲突，需关闭",
                    "fix_action": "disable",
                })
                deductions += 40
            elif ld_version == "hyperv":
                report["issues"].append({
                    "feature": name,
                    "severity": "info",
                    "message": "Hyper-V 已启用（使用 Hyper-V 版 LDPlayer 时可以保持开启）",
                    "fix_action": None,
                })

        elif name == FEATURE_HYPERV_PLATFORM and enabled:
            if ld_version == "standard":
                report["issues"].append({
                    "feature": name,
                    "severity": "warning",
                    "message": "Windows Hypervisor Platform 已启用，与标准版 LDPlayer 冲突",
                    "fix_action": "disable",
                })
                deductions += 15
            else:
                report["issues"].append({
                    "feature": name,
                    "severity": "info",
                    "message": "Windows Hypervisor Platform 已启用（Hyper-V 版需要此功能）",
                    "fix_action": None,
                })

        elif name == FEATURE_VMP and enabled:
            if ld_version == "standard":
                report["issues"].append({
                    "feature": name,
                    "severity": "warning",
                    "message": "Virtual Machine Platform 已启用，建议关闭（与标准版 LDPlayer 冲突）",
                    "fix_action": "disable",
                })
                deductions += 10
            else:
                report["issues"].append({
                    "feature": name,
                    "severity": "info",
                    "message": "Virtual Machine Platform 已启用（Hyper-V 版需要此功能）",
                    "fix_action": None,
                })

        elif name == "VirtualizationBasedSecurity" and enabled:
            report["issues"].append({
                "feature": name,
                "severity": "warning",
                "message": "VBS 已启用，可能影响模拟器性能，建议关闭",
                "fix_action": "disable_vbs",
            })
            deductions += 5

    # CPU 虚拟化检查
    vt = report["cpu_vt"]
    if vt["enabled"] is False:
        report["issues"].append({
            "feature": "CPU_VTx",
            "severity": "critical",
            "message": "BIOS 中未开启 VT-x/AMD-V，模拟器无法使用硬件加速！请进入 BIOS 开启",
            "fix_action": None,  # BIOS 层面，无法自动修复
        })
        deductions += 50
    elif vt["enabled"] is True:
        pass  # 正常
    else:
        report["issues"].append({
            "feature": "CPU_VTx",
            "severity": "warning",
            "message": "无法检测 CPU 虚拟化状态",
            "fix_action": None,
        })
        deductions += 5

    # 计算是否有可自动修复的问题
    report["can_auto_fix"] = any(
        i.get("fix_action") == "disable" for i in report["issues"]
    )

    report["overall_score"] = max(0, 100 - deductions)
    return report


def apply_fix_disable_feature(feature_name):
    """关闭指定的 Windows 功能（需要管理员权限）
    返回: (success, message)
    """
    try:
        out, rc = _run_powershell(
            f"dism /Online /Disable-Feature /FeatureName:{feature_name} /NoRestart /Quiet",
            timeout=120
        )
        if rc == 0 or rc == 1:  # dism 退出码 1 也可能是成功
            # 验证是否真的是 Disabled
            check = check_windows_feature(feature_name)
            if check["enabled"] is False:
                return True, f"{feature_name} 已成功关闭"
            # 可能需要管理员权限
            return False, f"关闭失败，请以管理员身份运行此程序。输出: {out[:200]}"
        else:
            return False, f"dism 返回错误码 {rc}: {out[:200]}"
    except subprocess.TimeoutExpired:
        return False, "操作超时（2分钟）"
    except Exception as e:
        return False, f"执行失败: {str(e)}"


def disable_vbs():
    """通过 bcdedit 关闭 VBS（基于虚拟化的安全）
    需要管理员权限 + 完全关机（非重启）才能生效
    返回: (success, message)
    """
    try:
        # 方法1: bcdedit hypervisorlaunchtype off
        r = subprocess.run(
            ["bcdedit", "/set", "{current}", "hypervisorlaunchtype", "off"],
            capture_output=True, text=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        if r.returncode == 0:
            return True, (
                "✅ VBS 已禁用（bcdedit）\n"
                "⚠ 重要：必须执行「完全关机」（不是重启）才能生效！\n"
                "   开始菜单 → 电源 → 关机，等几秒再开机"
            )
        # 可能提示权限不够
        err = r.stderr or r.stdout or ""
        return False, f"bcdedit 返回错误: {err[:200]}"
    except FileNotFoundError:
        return False, "未找到 bcdedit.exe（请以管理员身份运行）"
    except subprocess.TimeoutExpired:
        return False, "bcdedit 超时"
    except Exception as e:
        return False, f"执行失败: {str(e)}"


def apply_all_fixes():
    """一键关闭所有冲突功能
    返回: [(feature_name, success, message), ...]
    """
    report = get_emulator_environment_report()
    results = []
    has_vbs_fix = False
    for issue in report["issues"]:
        action = issue.get("fix_action")
        if action == "disable":
            fn = issue["feature"]
            ok, msg = apply_fix_disable_feature(fn)
            results.append((fn, ok, msg))
        elif action == "disable_vbs":
            has_vbs_fix = True

    # VBS 修复放在最后，独立执行
    if has_vbs_fix:
        ok, msg = disable_vbs()
        results.append(("VirtualizationBasedSecurity", ok, msg))

    return results


# ============================================================
# MuMu 模拟器检测与管理
# ============================================================

# 本地日志（兼容主文件的 _log_error，独立打包时也有）
def _host_tag():
    """设备名标签：多台机器的日志同步/汇总时能区分来源"""
    import socket
    try:
        return (socket.gethostname() or "").strip() or "未知设备"
    except Exception:
        return "未知设备"


def _runtime_log_path():
    """运行日志路径：exe/模块同级，文件名带设备名，与主程序保持同一文件"""
    if getattr(sys, 'frozen', False):
        _dir = os.path.dirname(os.path.abspath(sys.executable))
    else:
        _dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(_dir, f"模拟器管理工具_运行日志_{_host_tag()}.txt")


def _log_error(context, exc_info=None):
    """写入错误日志到 exe 同级目录"""
    import traceback
    try:
        log_path = _runtime_log_path()
        if exc_info is None:
            exc_info = traceback.format_exc()
            # 不在异常上下文里调用时会拿到 "NoneType: None"，别写进日志当噪声
            if not exc_info or exc_info.strip() == "NoneType: None":
                exc_info = ""
        elif isinstance(exc_info, BaseException):
            exc_info = f"{type(exc_info).__name__}: {exc_info}"
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path, 'a', encoding='utf-8') as f:
            if exc_info:
                f.write(f"[{ts}][{_host_tag()}] [{context}]\n{exc_info}\n---\n")
            else:
                f.write(f"[{ts}][{_host_tag()}] [{context}]\n")
    except Exception:
        pass


def _log_info(msg):
    """记录一般信息"""
    try:
        log_path = _runtime_log_path()
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path, 'a', encoding='utf-8') as f:
            f.write(f"[{ts}][{_host_tag()}] {msg}\n")
    except Exception:
        pass


# ============================================================
# MuMu 路径解析（引擎版本无关）
# ============================================================
#
# MuMu 有两套互不相干的版本号：
#   * 产品版本 / 安装器版本（如 6.3.0.0，卸载项 DisplayVersion）
#   * 引擎版本，决定实例目录名和 nx_device 子目录，如 MuMuPlayer-12.0-0、MuMuPlayer-15.0-3
# 引擎升级后实例目录会从 12.0 变成 15.0，所以任何地方都不能写死版本号。

MUMU_MANAGER_EXE = "MuMuManager.exe"

# MuMuPlayer-<引擎版本>-<实例号>
_MUMU_VM_DIR_RE = re.compile(r"^MuMuPlayer-(\d+(?:\.\d+)*)-(\d+)$")


def parse_mumu_vm_dir(entry):
    """把实例目录名解析成 (引擎版本元组, 实例号)，不匹配返回 None。

    MuMuPlayer-12.0-0 -> ((12, 0), "0")
    MuMuPlayer-15.0-3 -> ((15, 0), "3")
    """
    m = _MUMU_VM_DIR_RE.match(entry or "")
    if not m:
        return None
    return tuple(int(x) for x in m.group(1).split(".")), m.group(2)


def resolve_mumu_manager(path):
    """把一个"用户/注册表给的路径"解析成 MuMuManager.exe 的完整路径。

    接受 MuMuManager.exe 本身、安装根目录（含 nx_main）、nx_main 目录，
    或任何浅层包含它的目录。这样界面上就可以让用户直接选文件夹。
    解析不出来返回 None。
    """
    if not path:
        return None
    path = str(path).strip().strip('"').strip("'")
    if os.path.isfile(path):
        if os.path.basename(path).lower() == MUMU_MANAGER_EXE.lower():
            return path
        # 传进来的是同目录下别的 exe（比如 MuMuNxMain.exe）：用它的同目录
        sibling = os.path.join(os.path.dirname(path), MUMU_MANAGER_EXE)
        return sibling if os.path.isfile(sibling) else None
    if not os.path.isdir(path):
        return None
    # 标准布局 <安装根>\nx_main\MuMuManager.exe，也兼容直接放在根目录或 shell 下
    for sub in ("nx_main", "", "shell"):
        cand = os.path.join(path, sub, MUMU_MANAGER_EXE) if sub \
            else os.path.join(path, MUMU_MANAGER_EXE)
        if os.path.isfile(cand):
            return cand
    # 兜底：浅层搜索，最多往下 2 层，避免误入大目录
    base_depth = path.rstrip("\\/").count(os.sep)
    for root, dirs, files in os.walk(path):
        if MUMU_MANAGER_EXE in files:
            return os.path.join(root, MUMU_MANAGER_EXE)
        if root.rstrip("\\/").count(os.sep) - base_depth >= 2:
            dirs.clear()
    return None


def find_mumu_vms_dirs(mumu_manager_path=None, install_dir=None):
    """列出所有可能存放 MuMu 实例的 vms 目录。

    历史上实例既可能放在安装目录下，也可能放在「文档」下（MuMu12、
    MuMuPlayer-12.0……）。名字会随版本变，所以文档目录直接扫含 mumu 的项。
    """
    candidates = []
    if mumu_manager_path:
        candidates.append(os.path.dirname(os.path.dirname(mumu_manager_path)))
    if install_dir:
        candidates.append(install_dir)
    docs = os.path.expanduser("~\\Documents")
    try:
        for name in os.listdir(docs):
            if "mumu" in name.lower():
                candidates.append(os.path.join(docs, name))
    except Exception:
        pass

    out, seen = [], set()
    for base in candidates:
        if not base:
            continue
        vms = os.path.join(base, "vms")
        key = vms.lower().rstrip("\\/")
        if key in seen:
            continue
        seen.add(key)
        if os.path.isdir(vms):
            out.append(vms)
    return out


def find_mumu_instances_on_disk(mumu_manager_path=None, install_dir=None):
    """磁盘扫描实例目录，返回 [{index, dir, version}, ...]（按实例号去重，保留最高引擎版本）。

    这是 MuMuManager.exe 不可用时的降级路径，必须自己处理版本变化：
    旧实现写死 "MuMuPlayer-12.0-"，引擎升到 15.0 后就一个实例都扫不到。
    """
    by_index = {}
    for vms in find_mumu_vms_dirs(mumu_manager_path, install_dir):
        try:
            entries = os.listdir(vms)
        except Exception:
            continue
        for entry in entries:
            parsed = parse_mumu_vm_dir(entry)
            if not parsed:
                continue
            version, index = parsed
            full = os.path.join(vms, entry)
            if not os.path.isdir(full):
                continue
            prev = by_index.get(index)
            if prev is None or version > prev["version"]:
                by_index[index] = {"index": index, "dir": full, "version": version}
    return [by_index[k] for k in sorted(by_index, key=lambda i: int(i))]


def find_mumu_instance_dir(index, mumu_manager_path=None, install_dir=None):
    """按实例号找到实例目录（自动匹配 12.0 / 15.0 等任意引擎版本）"""
    want = str(index)
    for item in find_mumu_instances_on_disk(mumu_manager_path, install_dir):
        if item["index"] == want:
            return item["dir"]
    return None


# 安装器写入的目录值名。卸载项用的是 InstallLocation，
# 旧代码只试了 InstallPath/Path/InstallDir，所以一直读不到安装目录。
_MUMU_INSTALL_VALUE_NAMES = ("InstallLocation", "InstallPath", "Path", "InstallDir", "InstDir")


def _read_mumu_key_location(hkey, subkey):
    """读一个注册表键里的安装目录并解析出 MuMuManager.exe，失败返回 None"""
    try:
        key = winreg.OpenKey(hkey, subkey, 0, winreg.KEY_READ)
    except Exception:
        return None
    try:
        for val_name in _MUMU_INSTALL_VALUE_NAMES:
            try:
                val, _ = winreg.QueryValueEx(key, val_name)
            except OSError:
                continue
            if not val:
                continue
            resolved = resolve_mumu_manager(val)
            if resolved:
                return resolved
        # 卸载命令里通常带着安装目录：<root>\uninstall.exe
        try:
            uninstall, _ = winreg.QueryValueEx(key, "UninstallString")
        except OSError:
            uninstall = None
        if uninstall:
            resolved = resolve_mumu_manager(
                os.path.dirname(uninstall.strip().strip('"').strip("'")))
            if resolved:
                return resolved
    finally:
        try:
            winreg.CloseKey(key)
        except Exception:
            pass
    return None


def detect_mumu_from_registry():
    """从注册表定位 MuMuManager.exe

    先试已知键，再遍历卸载项按名字里的 mumu 匹配 —— 这样产品改名或
    换版本（MuMuPlayer-12.0 → 新版）后依然能找到。
    """
    explicit = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\MuMuPlayer"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Netease\MuMu"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Netease\MuMu"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Netease\MuMuPlayer-12.0"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Netease\MuMuPlayer-12.0"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Netease\MuMuPlayer-12.0"),
    ]
    for hkey, subkey in explicit:
        found = _read_mumu_key_location(hkey, subkey)
        if found:
            return found

    uninstall_roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hkey, base in uninstall_roots:
        try:
            root_key = winreg.OpenKey(hkey, base, 0, winreg.KEY_READ)
        except Exception:
            continue
        try:
            sub_count = winreg.QueryInfoKey(root_key)[0]
            for i in range(sub_count):
                try:
                    name = winreg.EnumKey(root_key, i)
                except OSError:
                    continue
                if "mumu" not in name.lower():
                    continue
                found = _read_mumu_key_location(hkey, base + "\\" + name)
                if found:
                    return found
        finally:
            try:
                winreg.CloseKey(root_key)
            except Exception:
                pass
    return None


# 常见 MuMu 安装路径
MUMU_PATHS_CANDIDATES = [
    r"C:\Program Files\Netease\MuMu\nx_main\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMu\shell\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMu\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\nx_main\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\shell\MuMuManager.exe",
    r"C:\Program Files\Netease\MuMuPlayer-12.0\MuMuManager.exe",
    r"C:\Program Files\MuMuPlayer-12.0\shell\MuMuManager.exe",
    r"C:\Program Files\MuMuPlayer-12.0\nx_main\MuMuManager.exe",
    r"C:\Program Files (x86)\Netease\MuMuPlayer-12.0\shell\MuMuManager.exe",
    r"C:\Program Files (x86)\Netease\MuMu\nx_main\MuMuManager.exe",
]


def auto_detect_mumu():
    """自动检测 MuMu 安装路径和 MuMuManager.exe
    返回: {"manager_path": str, "cli_path": str, "install_dir": str, "found": bool}
    """
    result = {"manager_path": None, "cli_path": None, "install_dir": None, "found": False}

    def _finish(path, install_dir):
        result["manager_path"] = path
        result["install_dir"] = install_dir
        result["found"] = True
        cli = os.path.join(install_dir, "nx_main", "mumu-cli.exe")
        if os.path.isfile(cli):
            result["cli_path"] = cli
        return result

    # 1. 先查注册表：安装器会把安装目录写在卸载项的 InstallLocation 里，
    # 这是唯一"权威且瞬时"的来源（约 1ms）。放在最前面，避免为了一个
    # 已知结果先跑十几秒的 PowerShell/WMIC 查询和全盘遍历。
    found = detect_mumu_from_registry()
    if found:
        return _finish(found, os.path.dirname(os.path.dirname(found)))

    # 2. 已知安装路径
    for p in MUMU_PATHS_CANDIDATES:
        if os.path.isfile(p):
            return _finish(p, os.path.dirname(os.path.dirname(p)))

    # 3. 从运行中的进程获取路径
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'MuMuManager' } | Select-Object -ExpandProperty ExecutablePath"],
            capture_output=True, text=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        for line in r.stdout.strip().split('\n'):
            line = line.strip()
            if line.lower().endswith('mumumanager.exe') and os.path.isfile(line):
                return _finish(line, os.path.dirname(os.path.dirname(line)))
    except Exception as _e:
        pass
    # wmic 备用
    try:
        r = subprocess.run(
            ['wmic', 'process', 'where', "name='MuMuManager.exe'", 'get', 'ExecutablePath'],
            capture_output=True, text=True, timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        for line in r.stdout.strip().split('\n'):
            line = line.strip()
            if line.lower().endswith('mumumanager.exe') and os.path.isfile(line):
                return _finish(line, os.path.dirname(os.path.dirname(line)))
    except Exception as _e:
        pass

    # 4. 最后的兜底：遍历所有盘符搜索 MuMuManager.exe（不预设目录名，覆盖任意安装路径）
    for drive in _get_all_drives():
        for root, dirs, files in os.walk(drive):
            # 名字里带 mumu 的目录优先下探，让非常规安装路径也能很快命中，
            # 不必等遍历完整个盘
            dirs.sort(key=lambda d: 0 if "mumu" in d.lower() else 1)
            if "MuMuManager.exe" in files:
                fp = os.path.join(root, "MuMuManager.exe")
                # install_dir 是 nx_main 的上一级
                if os.path.basename(root) == "nx_main":
                    return _finish(fp, os.path.dirname(root))
                return _finish(fp, root)
            # 限制深度 5 层，避免扫到 system32 等深层目录
            depth = root.replace(drive, "").count(os.sep)
            if depth >= 5:
                dirs.clear()

    return result


def scan_mumu_instances(mumu_manager_path):
    """扫描 MuMu 模拟器实例
    优先用 MuMuManager.exe 获取（兼容各种环境），降级到磁盘扫描 vms/ 目录。
    搜索多个可能的 vms 位置，确保不同安装方式都能找到。
    返回: [{"index": "0", "name": "...", "running": bool, "hyperv": bool}, ...]
    """
    if not mumu_manager_path or not os.path.isfile(mumu_manager_path):
        return []

    mgr_dir = os.path.dirname(mumu_manager_path)          # .../nx_main
    install_dir = os.path.dirname(mgr_dir)                 # .../MuMu Player 12
    user_docs = os.path.expanduser("~\\Documents")

    # ========== 第1招：MuMuManager.exe 直调 ==========
    # 从 GUI 进程调控制台程序，各种环境都有可能抑制 stdout。
    # 试多种方式：直调、cmd /c、临时 bat，哪种能出数据就用哪种。
    def _try_mumumanager():
        """尝试用 MuMuManager 获取实例列表"""
        env = os.environ.copy()
        env["PATH"] = mgr_dir + os.pathsep + env.get("PATH", "")

        # 尝试 A：subprocess.run 直调
        try:
            r = subprocess.run(
                [mumu_manager_path, "info", "--vmindex", "all"],
                capture_output=True, timeout=10, cwd=mgr_dir, env=env,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            raw = (r.stdout or b"").decode('utf-8', errors='replace').strip()
            if raw:
                return json.loads(raw)
        except Exception:  # noqa: S110 — expected: fallback to next attempt
            pass  # fallback to B

        # 尝试 B：cmd /c 中转
        try:
            r = subprocess.run(
                ["cmd.exe", "/c", f'"{mumu_manager_path}" info --vmindex all'],
                capture_output=True, timeout=15, cwd=mgr_dir,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            raw = (r.stdout or b"").decode('utf-8', errors='replace').strip()
            if raw:
                return json.loads(raw)
        except Exception:  # noqa: S110 — expected: fallback to next attempt
            pass

        # 尝试 C：临时 bat 文件 > stdout 重定向
        out_file = os.path.join(tempfile.gettempdir(), f"_mumu_scan_{os.getpid()}.txt")
        bat_path = os.path.join(tempfile.gettempdir(), f"_mumu_scan_{os.getpid()}.bat")
        try:
            bat_content = f'@echo off\r\n"{mumu_manager_path}" info --vmindex all > "{out_file}"\r\n'
            with open(bat_path, 'w', encoding='utf-8') as f:
                f.write(bat_content)
            subprocess.run([bat_path], timeout=30, cwd=mgr_dir,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            if os.path.isfile(out_file):
                with open(out_file, 'r', encoding='utf-8') as f:
                    raw = f.read().strip()
                if raw:
                    return json.loads(raw)
        except Exception:  # noqa: S110 — expected: all 3 attempts failed, disk scan fallback
            pass  # all 3 exhausted
        finally:
            try:
                if os.path.isfile(bat_path): os.unlink(bat_path)
            except Exception as _e:
                pass
            try:
                if os.path.isfile(out_file): os.unlink(out_file)
            except Exception as _e:
                pass

        return None

    try:
        data = _try_mumumanager()
        if data and isinstance(data, dict):
            instances = []
            for idx, info in data.items():
                instances.append({
                    "index": str(info.get("index", idx)),
                    "name": info.get("name", f"MuMu-{idx}"),
                    "running": info.get("is_process_started", False),
                    "android_running": info.get("is_android_started", False),
                    "hyperv": info.get("hyperv_enabled", False),
                    "disk_size": info.get("disk_size_bytes", 0),
                    "cpu": "?",
                    "memory": "?",
                    "root": False,
                })
            instances.sort(key=lambda x: int(x["index"]) if str(x["index"]).isdigit() else 0)
            # 补充 vm_config.json 里的 CPU/内存/Root。
            # 实例目录名里带引擎版本（12.0 / 15.0 …），必须按实例号去查目录，
            # 拼死 "MuMuPlayer-12.0-{index}" 在引擎升级后就永远读不到配置。
            dir_map = {item["index"]: item["dir"]
                       for item in find_mumu_instances_on_disk(mumu_manager_path, install_dir)}
            for inst in instances:
                inst_dir = dir_map.get(str(inst["index"]))
                if not inst_dir:
                    continue
                cfg = os.path.join(inst_dir, "configs", "vm_config.json")
                if os.path.isfile(cfg):
                    try:
                        with open(cfg, 'r', encoding='utf-8') as f:
                            vm = json.load(f).get("vm", {})
                            inst["cpu"] = vm.get("cpu", "?")
                            inst["memory"] = vm.get("memory", "?")
                            inst["root"] = vm.get("root", "").lower() == "true"
                    except Exception as _e:
                        pass
            _log_info(f"[MUMU_SCAN] MuMuManager 返回 {len(instances)} 个实例")
            return instances
    except Exception as e:
        _log_error(f"[MUMU_SCAN] MuMuManager 整体异常: {e}")

    # ========== 第2招：磁盘扫描（MuMuManager 不可用时降级）==========
    # 旧实现写死 "MuMuPlayer-12.0-" 前缀和固定的 vms 目录列表，
    # 引擎升到 15.0 之后一个实例都扫不到，这里改成按目录名模式匹配。
    instances = []
    for item in find_mumu_instances_on_disk(mumu_manager_path, install_dir):
        inst_dir = item["dir"]
        idx = item["index"]
        vm_cfg = {}
        cfg_path = os.path.join(inst_dir, "configs", "vm_config.json")
        if os.path.isfile(cfg_path):
            try:
                with open(cfg_path, 'r', encoding='utf-8') as f:
                    vm_cfg = json.load(f)
            except Exception as _e:
                pass
        vm = vm_cfg.get("vm", {})
        instances.append({
            "index": idx,
            "name": f"MuMu-{idx}",
            "running": False,
            "android_running": False,
            "hyperv": vm.get("hyperv", "").lower() == "true",
            "disk_size": 0,
            "cpu": vm.get("cpu", "?"),
            "memory": vm.get("memory", "?"),
            "root": vm.get("root", "").lower() == "true",
        })

    _log_info(f"[MUMU_SCAN] 磁盘扫描发现 {len(instances)} 个实例")
    return instances


def launch_mumu_instance(mumu_manager_path, index):
    """启动单个 MuMu 实例
    返回: (success, message)
    """
    try:
        r = subprocess.run(
            [mumu_manager_path, "control", "--vmindex", str(index), "launch"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30,
            cwd=os.path.dirname(mumu_manager_path),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if r.returncode == 0:
            return True, f"MuMu 实例 {index} 启动成功"
        return False, f"启动失败: {r.stderr or r.stdout or '未知错误'}"
    except subprocess.TimeoutExpired:
        return False, "启动超时"
    except Exception as e:
        return False, f"启动异常: {str(e)}"


def shutdown_mumu_instance(mumu_manager_path, index):
    """关闭单个 MuMu 实例
    返回: (success, message)
    """
    try:
        r = subprocess.run(
            [mumu_manager_path, "control", "--vmindex", str(index), "shutdown"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30,
            cwd=os.path.dirname(mumu_manager_path),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if r.returncode == 0:
            return True, f"MuMu 实例 {index} 已关闭"
        return False, f"关闭失败: {r.stderr or r.stdout or '未知错误'}"
    except subprocess.TimeoutExpired:
        return False, "关闭超时"
    except Exception as e:
        return False, f"关闭异常: {str(e)}"


# ============================================================
# MuMu 模拟器 ADB 健康检测与自动恢复
# ============================================================

def _find_adb_path(mumu_manager_path=None):
    """
    自动查找 adb.exe 路径
    查找优先级:
    1. MuMuManager.exe 同目录下的 adb.exe (nx_main/adb.exe)
    2. MuMu 安装目录 shell/ 下的 adb.exe
    3. MuMu 安装目录 shell/adb.exe
    4. %ANDROID_HOME%\\platform-tools\adb.exe
    5. 环境变量 PATH 中的 adb
    返回: adb.exe 完整路径，找不到返回 None
    """
    # 1. MuMuManager.exe 同目录
    if mumu_manager_path and os.path.isfile(mumu_manager_path):
        mgr_dir = os.path.dirname(mumu_manager_path)  # nx_main/
        install_dir = os.path.dirname(mgr_dir)         # MuMu Player 12/
        candidates = [
            os.path.join(mgr_dir, "adb.exe"),              # nx_main/adb.exe
            os.path.join(install_dir, "shell", "adb.exe"), # shell/adb.exe
            os.path.join(install_dir, "adb.exe"),          # 根目录/adb.exe
        ]
        for c in candidates:
            if os.path.isfile(c):
                return c

    # 2. ANDROID_HOME
    android_home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if android_home:
        adb = os.path.join(android_home, "platform-tools", "adb.exe")
        if os.path.isfile(adb):
            return adb

    # 3. 环境变量 PATH
    which = shutil.which("adb")
    if which:
        return which

    return None


def get_mumu_adb_port(index):
    """
    返回指定 MuMu 12 实例的 ADB 端口号。
    MuMu 12 默认端口规则: 基址 16384 + (index * 32)
    实例 0 → 16384, 实例 1 → 16416, 实例 2 → 16448
    """
    try:
        idx = int(index)
    except (ValueError, TypeError):
        idx = 0
    return 16384 + (idx * 32)


def check_mumu_adb_connection(index, timeout=10, mumu_manager_path=None, port=None):
    """
    检查 MuMu 实例是否可以通过 ADB 连接。
    用 adb connect 127.0.0.1:<port> 尝试连接。
    port: 实例真实 adb 端口；不传则按 MuMu 12 默认规则推算（可能与实际不符）。
    返回: True=连接成功, False=失败或超时
    """
    adb = _find_adb_path(mumu_manager_path)
    if not adb:
        _log_error("[MUMU_ADB] 未找到 adb.exe")
        return False

    try:
        port = int(port) if port else get_mumu_adb_port(index)
    except (ValueError, TypeError):
        port = get_mumu_adb_port(index)
    target = f"127.0.0.1:{port}"

    try:
        # 先尝试 connect
        r = subprocess.run(
            [adb, "connect", target],
            capture_output=True, text=True, timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        output = (r.stdout or "").strip().lower()
        if "connected" in output and "cannot" not in output:
            return True
        return False
    except subprocess.TimeoutExpired:
        return False
    except Exception as e:
        _log_error(f"[MUMU_ADB] check_mumu_adb_connection 异常: {e}")
        return False


def check_mumu_boot_completed(index, timeout=30, mumu_manager_path=None):
    """
    检查 MuMu Android 系统是否启动完成。
    通过 ADB 执行 getprop sys.boot_completed，返回 "1" 表示启动完成。
    支持重试直到超时。
    """
    adb = _find_adb_path(mumu_manager_path)
    if not adb:
        _log_error("[MUMU_ADB] 未找到 adb.exe")
        return False

    port = get_mumu_adb_port(index)
    device = f"127.0.0.1:{port}"
    interval = 3
    elapsed = 0

    while elapsed < timeout:
        try:
            r = subprocess.run(
                [adb, "-s", device, "shell", "getprop", "sys.boot_completed"],
                capture_output=True, text=True, timeout=min(interval, timeout - elapsed),
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            result = (r.stdout or "").strip()
            if result == "1":
                return True
        except subprocess.TimeoutExpired:
            pass
        except Exception as _e:
            pass

        time.sleep(interval)
        elapsed += interval

    return False


def query_mumu_instance_state(mumu_manager_path, index, timeout=10):
    """查询单个 MuMu 实例的实时状态（MuMuManager info，唯一可信状态源）。
    返回: dict（含 is_process_started / is_android_started 等字段）或 None
    """
    try:
        # MuMuManager 输出是 UTF-8（实例名可能是中文），显式指定避免跟随系统 GBK
        r = subprocess.run(
            [mumu_manager_path, "info", "--vmindex", str(index)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
            cwd=os.path.dirname(mumu_manager_path),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        data = json.loads((r.stdout or "").strip())
        # 兼容两种返回形态：扁平对象，或 {"<index>": {...}}
        if isinstance(data, dict) and "index" not in data and data:
            key = str(index)
            inner = data.get(key)
            if isinstance(inner, dict):
                data = inner
            else:
                data = next(iter(data.values()))
        return data if isinstance(data, dict) else None
    except Exception as e:
        _log_error(f"[MUMU_STATE] 查询实例 {index} 状态失败: {e}")
        return None


def query_mumu_states(mumu_manager_path, timeout=15):
    """查询全部 MuMu 实例状态（一次 CLI 调用）。
    返回: {index:int: 状态dict}；查询失败返回 {}
    """
    try:
        r = subprocess.run(
            [mumu_manager_path, "info", "--vmindex", "all"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
            cwd=os.path.dirname(mumu_manager_path),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        data = json.loads((r.stdout or "").strip())
        if not isinstance(data, dict):
            return {}
        states = {}
        for k, v in data.items():
            if isinstance(v, dict) and str(k).isdigit():
                states[int(k)] = v
        return states
    except Exception as e:
        _log_error(f"[MUMU_STATE] 批量查询状态失败: {e}")
        return {}


def force_stop_mumu_instance(mumu_manager_path, index, wait_death=30):
    """强停单个实例并确认进程真正退出（重启卡死实例前必须先做到这一步）。
    control shutdown 对卡死实例可能只是"受理"，所以轮询状态确认；
    对已死实例 shutdown 会报错，不构成失败。
    返回: (stopped: bool, message: str)
    """
    ok, msg = shutdown_mumu_instance(mumu_manager_path, index)
    if not ok:
        _log_info(f"[MUMU_STOP] 实例 {index} shutdown 下发结果: {msg}")
    deadline = time.time() + wait_death
    while time.time() < deadline:
        st = query_mumu_instance_state(mumu_manager_path, index)
        if not st or not st.get("is_process_started", False):
            return True, "实例已停止"
        time.sleep(3)
    st = query_mumu_instance_state(mumu_manager_path, index) or {}
    if not st.get("is_process_started", False):
        return True, "实例已停止"
    return False, "shutdown 已下发但进程未退出"


def restart_mumu_instance(mumu_manager_path, index):
    """重启单个 MuMu 实例（control restart，失败退化为 shutdown+launch）。
    返回: (success, message)
    """
    try:
        r = subprocess.run(
            [mumu_manager_path, "control", "--vmindex", str(index), "restart"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60,
            cwd=os.path.dirname(mumu_manager_path),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if r.returncode == 0:
            return True, f"MuMu 实例 {index} 已下发重启"
        _log_info(f"[MUMU_RESTART] 实例 {index} restart 返回 {r.returncode}，走 shutdown+launch")
    except Exception as e:
        _log_error(f"[MUMU_RESTART] 实例 {index} restart 异常: {e}")
    # 退化路径：先关再开（shutdown 对已死实例可能报错，忽略其结果）
    try:
        subprocess.run(
            [mumu_manager_path, "control", "--vmindex", str(index), "shutdown"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=30,
            cwd=os.path.dirname(mumu_manager_path),
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        time.sleep(3)
    except Exception:
        pass
    return launch_mumu_instance(mumu_manager_path, index)


def wait_mumu_ready(mumu_manager_path, index, timeout=300, check_interval=5,
                    stall_timeout=180):
    """等待 MuMu 实例完全就绪（只轮询校验，不发起启动）。

    就绪判据（满足其一即返回成功）：
      * MuMuManager 的 is_android_started=True —— 权威信号，与 adb 端口无关；
        2026-10-02 实例 2 的教训：adb 端口按公式推算可能跟实际不符，
        拿 adb 做硬门槛会把 MuMu 自己都判定"已启动"的实例误杀
      * adb getprop sys.boot_completed == 1 —— 辅助信号；adb 连不上不影响判定

    同一 (阶段, adb连通) 组合持续 stall_timeout 秒无任何变化，视为停滞，
    提前放弃本轮等待（正常启动阶段一定会推进，卡死等满超时只是白烧时间）。
    返回: {"success": bool, "message": str, "elapsed": float, "stage": str}
    stage: "process_not_found" / "adb_connecting" / "ready" / "timeout"
           / "state_unknown" / "stalled_*"
    """
    start_time = time.time()
    adb = _find_adb_path(mumu_manager_path)
    stage = "process_not_found"
    last_sig = None
    last_progress = 0.0

    while True:
        time.sleep(check_interval)
        elapsed = time.time() - start_time
        if elapsed >= timeout:
            break

        state = query_mumu_instance_state(mumu_manager_path, index)
        if not state:
            stage = "state_unknown"
        elif not state.get("is_process_started", False):
            stage = "process_not_found"
        elif state.get("is_android_started", False):
            return {
                "success": True,
                "message": f"实例 {index} 已就绪",
                "elapsed": elapsed,
                "stage": "ready",
            }
        else:
            stage = "adb_connecting"

        # 辅助确认：android 标志还没翻转时，adb 侧 boot_completed=1 也算就绪
        adb_ok = False
        if (state and state.get("is_process_started", False) and adb):
            real_port = state.get("adb_port") or get_mumu_adb_port(index)
            if check_mumu_adb_connection(index, timeout=5,
                                         mumu_manager_path=mumu_manager_path,
                                         port=real_port):
                adb_ok = True
                try:
                    r = subprocess.run(
                        [adb, "-s", f"127.0.0.1:{real_port}", "shell", "getprop", "sys.boot_completed"],
                        capture_output=True, text=True, timeout=8,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                    if (r.stdout or "").strip() == "1":
                        return {
                            "success": True,
                            "message": f"实例 {index} 已就绪（adb 确认）",
                            "elapsed": elapsed,
                            "stage": "ready",
                        }
                except Exception:
                    pass

        sig = (stage, adb_ok)
        if sig != last_sig:
            last_sig = sig
            last_progress = elapsed
        elif elapsed - last_progress >= stall_timeout:
            return {
                "success": False,
                "message": f"状态 {stage} 已停滞 {int(elapsed - last_progress)}s，提前放弃本轮等待",
                "elapsed": elapsed,
                "stage": f"stalled_{stage}",
            }

    return {
        "success": False,
        "message": f"等待超时 ({int(timeout)}s)，最后阶段: {stage}",
        "elapsed": time.time() - start_time,
        "stage": "timeout",
    }


def launch_mumu_verified(mumu_manager_path, index, timeout=300, check_interval=5,
                         max_retries=2, on_status=None):
    """启动 MuMu 实例并校验真正就绪；未就绪自动重启重试。
    launch 命令返回 0 只代表受理，实例可能起不来——这里等到 boot_completed 才算成功。
    返回: (success, message, stage)
    """
    last_stage = "unknown"
    last_msg = ""
    attempts = max_retries + 1
    for attempt in range(attempts):
        if on_status:
            on_status(f"MuMu {index}: " + ("启动中..." if attempt == 0 else f"第 {attempt}/{attempts-1} 次重启重试..."))
        if attempt == 0:
            ok, msg = launch_mumu_instance(mumu_manager_path, index)
            if not ok:
                last_stage, last_msg = "launch_failed", msg
                _log_info(f"[MUMU_VERIFY] 实例 {index} launch 失败: {msg}")
                continue
        else:
            # 重试前先强停并确认进程退出：对卡死实例 control restart 只会被"受理"，
            # 并不真正重启（卡 booting / mainnx 失联时尤其如此），必须杀干净再拉起
            _stopped, _smsg = force_stop_mumu_instance(mumu_manager_path, index)
            _log_info(f"[MUMU_VERIFY] 实例 {index} 重试前强停: {_smsg}")
            ok, msg = launch_mumu_instance(mumu_manager_path, index)
            if not ok:
                last_stage, last_msg = "launch_failed", msg
                _log_info(f"[MUMU_VERIFY] 实例 {index} launch 失败: {msg}")
                continue
        res = wait_mumu_ready(mumu_manager_path, index, timeout=timeout,
                              check_interval=check_interval)
        if res.get("success"):
            if on_status:
                on_status(f"MuMu {index}: 已就绪")
            return True, res["message"], "ready"
        last_stage, last_msg = res.get("stage", "timeout"), res.get("message", "")
        _log_info(f"[MUMU_VERIFY] 实例 {index} 第 {attempt + 1}/{attempts} 次尝试未就绪: {last_msg}")
    return False, f"启动 {attempts} 次仍未就绪（{last_msg}）", last_stage


def launch_mumu_instances_verified(mumu_manager_path, indices, stagger=5,
                                   timeout=300, max_retries=2, on_status=None):
    """错峰下发多个实例的启动，并行等待各自就绪，失败自动重启重试。
    阻塞直到全部实例落定（总时长有上界）。
    返回: {index: {"ok": bool, "msg": str, "stage": str}}
    """
    results = {}
    lock = threading.Lock()

    def _run(idx):
        try:
            ok, msg, stage = launch_mumu_verified(
                mumu_manager_path, idx, timeout=timeout,
                check_interval=5, max_retries=max_retries, on_status=on_status)
        except Exception as e:
            _log_error(f"[MUMU_VERIFY] 实例 {idx} 校验异常: {e}")
            ok, msg, stage = False, f"校验异常: {e}", "exception"
        with lock:
            results[idx] = {"ok": ok, "msg": msg, "stage": stage}

    indices = list(indices)
    threads = []
    for i, idx in enumerate(indices):
        if i and stagger > 0:
            time.sleep(stagger)
        t = threading.Thread(target=_run, args=(idx,), daemon=True)
        t.start()
        threads.append(t)
    # 上界 = 错峰耗时 + (重试+1) * (超时+重启命令余量) + 兜底
    bound = stagger * max(len(indices) - 1, 0) + (max_retries + 1) * (timeout + 120) + 60
    deadline = time.time() + bound
    for t in threads:
        t.join(timeout=max(1.0, deadline - time.time()))
    return results


def restart_mumu_manager_ui(mumu_manager_path):
    """重启 MuMu 管理器 UI（MuMuNxMain.exe），修复其“识别不到实例”的显示 bug。
    只动 UI 进程，不影响模拟器实例与后台服务。
    返回: (ok, msg)
    """
    if not mumu_manager_path or not os.path.isfile(mumu_manager_path):
        return False, "MuMuManager 路径无效"
    nx_main = os.path.dirname(mumu_manager_path)
    nxmain = os.path.join(nx_main, "MuMuNxMain.exe")
    if not os.path.isfile(nxmain):
        return False, f"未找到 MuMuNxMain.exe: {nxmain}"

    was_running = False
    try:
        # tasklist 输出是系统 GBK：按字节匹配，避免 text=True 在 UTF-8 解码时炸读管线
        r = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq MuMuNxMain.exe"],
            capture_output=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        was_running = b"MuMuNxMain.exe" in (r.stdout or b"")
    except Exception as e:
        _log_error(f"[MUMU_UI] 查询 MuMuNxMain 进程失败: {e}")

    if not was_running:
        return True, "MuMu 管理器未在运行，无需修复"
    try:
        subprocess.run(
            ["taskkill", "/F", "/IM", "MuMuNxMain.exe"],
            capture_output=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        time.sleep(2)
    except Exception as e:
        return False, f"结束 MuMuNxMain 失败: {e}"
    try:
        os.startfile(nxmain)
        _log_info("[MUMU_UI] 已重启 MuMu 管理器 UI")
        return True, "已重启 MuMu 管理器（模拟器实例不受影响）"
    except Exception as e:
        return False, f"拉起 MuMuNxMain 失败: {e}"





# ============================================================
# 桌面快捷方式检测（最快路径）
# ============================================================

def _resolve_lnk_targets_batch(lnk_paths):
    """批量解析 .lnk 快捷方式的 TargetPath（单次 PowerShell 调用）
    返回: {lnk_path: target_path, ...}
    """
    if not lnk_paths:
        return {}
    results = {}
    # 用 JSON 安全传递路径列表，避免单引号注入
    paths_json = json.dumps(lnk_paths, ensure_ascii=False)
    cmd = (
        "$s = New-Object -ComObject WScript.Shell; "
        f"$paths = {paths_json} | ConvertFrom-Json; "
        "foreach ($p in $paths) { try { $sc = $s.CreateShortcut($p); "
        "if ($sc.TargetPath) { Write-Output ($p + '|' + $sc.TargetPath) } } catch {} }"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True, text=True, timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        if r.returncode == 0:
            for line in r.stdout.strip().splitlines():
                if '|' in line:
                    lnk, target = line.split('|', 1)
                    lnk = lnk.strip()
                    target = target.strip()
                    if target:
                        results[lnk] = target
    except Exception as _e:
        pass
    return results


_LD_KEYWORDS = ["dnplayer", "dnconsole", "ldplayer", "leidian", "雷电"]
_MUMU_KEYWORDS = ["mumumanager", "mumuplayer", "mumu player", "mumu模拟器", "网易", "mumu"]
_LNK_NAME_KEYWORDS = [
    "ldplayer", "leidian", "雷电", "mumu", "dnplayer", "dnconsole",
    "模拟器", "emulator",
]


def find_emulator_from_shortcuts():
    """从桌面和开始菜单快捷方式查找 LDPlayer 和 MuMu 路径
    返回: {"ld_path": str|None, "mumu_manager": str|None}
    """
    result = {"ld_path": None, "mumu_manager": None}

    scan_dirs = set()
    user_desktop = os.path.expandvars(r"%USERPROFILE%\Desktop")
    if os.path.isdir(user_desktop):
        scan_dirs.add(user_desktop)
    public_desktop = os.path.expandvars(r"%PUBLIC%\Desktop")
    if os.path.isdir(public_desktop):
        scan_dirs.add(public_desktop)
    start_menu = os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu")
    if os.path.isdir(start_menu):
        scan_dirs.add(start_menu)
    common_start = os.path.expandvars(r"%PROGRAMDATA%\Microsoft\Windows\Start Menu")
    if os.path.isdir(common_start):
        scan_dirs.add(common_start)

    candidate_lnks = []
    for scan_dir in scan_dirs:
        for root, _, files in os.walk(scan_dir):
            for fname in files:
                if not fname.lower().endswith(".lnk"):
                    continue
                fname_lower = fname.lower()
                if any(kw in fname_lower for kw in _LNK_NAME_KEYWORDS):
                    candidate_lnks.append(os.path.join(root, fname))

    if candidate_lnks:
        targets = _resolve_lnk_targets_batch(candidate_lnks)
        for _, target in targets.items():
            lower = target.lower()
            if not result["ld_path"]:
                if any(kw in lower for kw in _LD_KEYWORDS):
                    parent = os.path.dirname(target)
                    if os.path.isfile(os.path.join(parent, "dnconsole.exe")):
                        result["ld_path"] = parent
            if not result["mumu_manager"]:
                if "mumumanager" in lower:
                    if os.path.isfile(target) and "MuMuManager" in target:
                        result["mumu_manager"] = target
                    else:
                        parent = os.path.dirname(target)
                        mgr = os.path.join(parent, "MuMuManager.exe")
                        if os.path.isfile(mgr):
                            result["mumu_manager"] = mgr
                        nx_mgr = os.path.join(parent, "nx_main", "MuMuManager.exe")
                        if os.path.isfile(nx_mgr):
                            result["mumu_manager"] = nx_mgr
                elif any(kw in lower for kw in _MUMU_KEYWORDS):
                    parent = os.path.dirname(target)
                    for try_path in [
                        os.path.join(parent, "MuMuManager.exe"),
                        os.path.join(parent, "nx_main", "MuMuManager.exe"),
                    ]:
                        if os.path.isfile(try_path):
                            result["mumu_manager"] = try_path
                            break
            if result["ld_path"] and result["mumu_manager"]:
                return result

    return result


# ============================================================



def _find_mumu_error_dialog():
    """查找 MuMu 模拟器的错误/卡启动弹窗窗口。
    扫描两类：1)标题匹配关键词的顶层窗口 2)标准对话框(#32770)含运行终止/重启文字
    返回: [(hwnd, title), ...] 或 None
    """
    user32 = ctypes.windll.user32
    result = []
    error_keywords = ["模拟器", "启动失败", "无响应", "重启", "连接超时",
                      "mumu", "emu", "failed", "timeout", "not responding",
                      "运行终止", "异常终止", "已停止"]

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def _enum_callback(hwnd, _):
        length = user32.GetWindowTextLengthW(hwnd)
        is_visible = user32.IsWindowVisible(hwnd)
        if not is_visible:
            return True

        # 方式1：检查窗口标题
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.lower()
            has_mumu = any(kw in title for kw in ["mumu", "模拟器", "emu", "双开", "multi"])
            has_error = any(kw in title for kw in error_keywords)
            if has_mumu or has_error:
                result.append((hwnd, buf.value))
                return True

        # 方式2：检查标准对话框类（#32770）的子控件文字
        class_buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, class_buf, 64)
        class_name = class_buf.value
        if class_name == "#32770":  # 标准对话框
            # 枚举子控件找匹配文字
            child = user32.FindWindowExW(hwnd, None, "Static", None)
            while child:
                clen = user32.GetWindowTextLengthW(child)
                if clen > 0:
                    cbuf = ctypes.create_unicode_buffer(clen + 1)
                    user32.GetWindowTextW(child, cbuf, clen + 1)
                    ctext = cbuf.value.lower()
                    if any(kw in ctext for kw in ["运行终止", "重启", "启动失败", "显卡驱动"]):
                        result.append((hwnd, f"#32770: {cbuf.value[:60]}"))
                        return True
                child = user32.FindWindowExW(hwnd, child, "Static", None)

        return True

    try:
        user32.EnumWindows(_enum_callback, 0)
    except Exception as _e:
        pass
    return result if result else None


def _click_mumu_restart(dialog_hwnd):
    """在 MuMu 错误弹窗中查找并点击「重启」按钮。
    返回 True 表示已点击，False 表示没找到。
    """
    user32 = ctypes.windll.user32
    BM_CLICK = 0x00F5
    SMTO_ABORTIFHUNG = 0x0002
    # 绑定签名避免 64 位指针截断；带超时防止挂起对话框阻塞扫描线程
    try:
        user32.SendMessageTimeoutW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint),
        ]
        user32.SendMessageTimeoutW.restype = ctypes.c_void_p
    except Exception:
        pass
    child = None
    while True:
        child = user32.FindWindowExW(dialog_hwnd, child, "Button", None)
        if not child:
            break
        clen = user32.GetWindowTextLengthW(child)
        if clen > 0:
            buf = ctypes.create_unicode_buffer(clen + 1)
            user32.GetWindowTextW(child, buf, clen + 1)
            if "重启" in buf.value:
                try:
                    _r = ctypes.c_uint()
                    user32.SendMessageTimeoutW(
                        child, BM_CLICK, 0, 0, SMTO_ABORTIFHUNG, 2000, ctypes.byref(_r)
                    )
                except Exception:
                    user32.PostMessageW(child, BM_CLICK, 0, 0)
                return True
    return False


_auto_click_restart_count = 0
_AUTO_CLICK_RESTART_MAX = 10


def auto_restart_mumu_on_error():
    """扫描 MuMu 错误弹窗，发现后自动点击重启。
    每个会话最多点击 _AUTO_CLICK_RESTART_MAX 次，防止无限循环。
    返回已处理的弹窗数。
    """
    global _auto_click_restart_count
    if _auto_click_restart_count >= _AUTO_CLICK_RESTART_MAX:
        return 0
    dialogs = _find_mumu_error_dialog()
    if not dialogs:
        return 0
    count = 0
    for hwnd, _ in dialogs:
        if _auto_click_restart_count >= _AUTO_CLICK_RESTART_MAX:
            break
        if _click_mumu_restart(hwnd):
            count += 1
            _auto_click_restart_count += 1
    return count

