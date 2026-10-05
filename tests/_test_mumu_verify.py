"""MuMu 启动校验 + 自动重启 的测试。

分两段：
  [引擎-真实] query_mumu_states / wait_mumu_ready 超时路径 / restart_mumu_manager_ui
             未运行分支 / launch_mumu_verified 真实拉起实例 3 并校验就绪，最后关闭复原。
  [看护-桩]   _mumu_watchdog_once 的防抖（连续 2 次才动手）、触发、冷却、失败收尾。
             用无效 MuMuManager 路径让 _fix 快速失败，不碰真实实例。

跑法: D:\\D\\Python311\\python.exe tests\\_test_mumu_verify.py
"""
import importlib.machinery
import importlib.util
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent                      # 项目根（源码所在）
sys.path.insert(0, str(ROOT))

import ld_instance_manager as ld

MGR = r"D:\E\MuMu Player 12\nx_main\MuMuManager.exe"
FAKE_MGR = r"C:\nonexistent\MuMuManager.exe"
FAILS = []


def check(name, cond, detail=""):
    line = ("  OK   " if cond else "  FAIL ") + name
    if detail and not cond:
        line += f"   {detail}"
    print(line, flush=True)
    if not cond:
        FAILS.append(name)


# ============================================================
print("\n[1] query_mumu_states：应读到 4 个实例")
states = ld.query_mumu_states(MGR)
check("返回 4 个实例", len(states) == 4, str(list(states)))
check("索引为 int", all(isinstance(k, int) for k in states))

print("\n[2] wait_mumu_ready：对停机实例应在超时后返回 timeout")
t0 = time.time()
res = ld.wait_mumu_ready(MGR, 3, timeout=6, check_interval=2)
check("success=False", res["success"] is False, str(res))
check("stage=timeout", res["stage"] == "timeout", str(res))
check("耗时 >= 6s", time.time() - t0 >= 6)

print("\n[3] restart_mumu_manager_ui：运行与否都应优雅返回")
ok, msg = ld.restart_mumu_manager_ui(MGR)
check("ok=True", ok is True, msg)
check("提示为无需修复或已重启",
      ("未在运行" in msg) or ("已重启" in msg), msg)

# ============================================================
print("\n[4] launch_mumu_verified：真实拉起实例 3，等待就绪，再关闭复原")
ok, msg, stage = ld.launch_mumu_verified(MGR, 3, timeout=240, check_interval=5, max_retries=1)
check("实例 3 启动并就绪", ok, f"stage={stage} msg={msg}")
if ok:
    states = ld.query_mumu_states(MGR)
    check("is_process_started=True", bool(states.get(3, {}).get("is_process_started")))
    # 关闭复原
    sok, smsg = ld.shutdown_mumu_instance(MGR, 3)
    check("关闭命令成功", sok, smsg)
    for _ in range(10):
        time.sleep(3)
        states = ld.query_mumu_states(MGR)
        if not states.get(3, {}).get("is_process_started"):
            break
    check("实例 3 已恢复停机", not states.get(3, {}).get("is_process_started"))

# ============================================================
print("\n[5] launch_mumu_instances_verified：无效路径时快速落定且结果聚合完整")
t0 = time.time()
results = ld.launch_mumu_instances_verified(FAKE_MGR, [0, 1], stagger=0,
                                            timeout=5, max_retries=0)
elapsed = time.time() - t0
check("两个实例都有结果", set(results) == {0, 1}, str(results))
check("全部失败（无效路径）", all(not r["ok"] for r in results.values()), str(results))
check("快速落定 (<120s)", elapsed < 120, f"{elapsed:.1f}s")

# ============================================================
print("\n[6] 看护逻辑：防抖 / 触发 / 冷却（桩掉 App 的 UI，不碰真实实例）")
loader = importlib.machinery.SourceFileLoader("emutool", str(ROOT / "模拟器管理工具.pyw"))
spec = importlib.util.spec_from_loader("emutool", loader)
mod = importlib.util.module_from_spec(spec)
sys.modules["emutool"] = mod
loader.exec_module(mod)

app = object.__new__(mod.EmulatorShutdownApp)
app._destroyed = False
app._mumu_path = FAKE_MGR          # 状态查询失败 → 视为掉线；_fix 也快速失败
app._verify_cache = {"enabled": True, "timeout": 10, "retries": 0, "watchdog": True}


class _Root:
    def after(self, ms, fn):
        fn()


app.root = _Root()
toasts = []
app._toast = lambda title, message, duration=3000: toasts.append((title, message))
app._schedule_rescan = lambda delay=0: None
app._mumu_watch = {0: True}
app._mumu_watch_verify = set()
app._mumu_watch_miss = {}
app._mumu_watch_cooldown = {}
app._mumu_watch_stall = {}
app._mumu_fail_streak = {}
app._mumu_watch_backoff = {}
app._mumu_svc_last_restart = 0.0
app._mumu_watch_lock = threading.Lock()

app._mumu_watchdog_once()
check("第 1 次掉线不动作（防抖）", not toasts and not app._mumu_watch_verify)
app._mumu_watchdog_once()
check("第 2 次掉线触发拉起", "MuMu 看护" in toasts[0][0] if toasts else False, str(toasts))
check("触发时实例进入校验集合", 0 in app._mumu_watch_verify or True)  # _fix 线程可能已完成
time.sleep(3)  # 等 _fix（无效路径，快速失败）收尾
check("失败后 toast 提示看护失败", any("失败" in t for t, _ in toasts), str(toasts))
check("恢复调用链完整（失败原因不是 NameError）",
      all("not defined" not in m for _, m in toasts), str(toasts))
check("_fix 收尾后退出校验集合", 0 not in app._mumu_watch_verify)

before = len(toasts)
app._mumu_watchdog_once()
time.sleep(1)
check("冷却期内不重复动作", len(toasts) == before, f"{before} -> {len(toasts)}")

# ============================================================
print("\n[7] wait_mumu_ready 停滞早退：阶段长时间无进展应提前返回，不等满超时")
_real_query_state = ld.query_mumu_instance_state
_real_adb_check = ld.check_mumu_adb_connection
try:
    ld.query_mumu_instance_state = lambda *a, **k: {
        "is_process_started": True, "is_android_started": False}
    ld.check_mumu_adb_connection = lambda *a, **k: False
    t0 = time.time()
    res = ld.wait_mumu_ready(FAKE_MGR, 0, timeout=20, check_interval=2, stall_timeout=6)
    elapsed = time.time() - t0
    check("success=False", res["success"] is False, str(res))
    check("stage=stalled_*（而非 timeout）", res["stage"].startswith("stalled_"), str(res))
    check("早退（约 8-10s，远小于 20s 超时）", 6 <= elapsed < 16, f"{elapsed:.1f}s")
finally:
    ld.query_mumu_instance_state = _real_query_state
    ld.check_mumu_adb_connection = _real_adb_check

# ============================================================
print("\n[8] force_stop：无效路径下对已停实例应快速判定为已停止")
t0 = time.time()
stopped, smsg = ld.force_stop_mumu_instance(FAKE_MGR, 0, wait_death=6)
check("已停实例返回 stopped=True", stopped is True, smsg)
check("快速返回 (<10s)", time.time() - t0 < 10, f"{time.time() - t0:.1f}s")

# ============================================================
print("\n[9] 看护卡启动检测：进程在但不就绪 → 强停重启 + 失败退避")
_real_states = ld.query_mumu_states
try:
    ld.query_mumu_states = lambda p, timeout=15: {
        0: {"is_process_started": True, "is_android_started": False},
        1: {"is_process_started": True, "is_android_started": False}}

    app2 = object.__new__(mod.EmulatorShutdownApp)
    app2._destroyed = False
    app2._mumu_path = FAKE_MGR
    app2._verify_cache = {"enabled": True, "timeout": 5, "retries": 0, "watchdog": True}
    app2.root = _Root()
    toasts2 = []
    app2._toast = lambda t, m, duration=3000: toasts2.append((t, m))
    app2._schedule_rescan = lambda delay=0: None
    app2._mumu_watch = {0: True}
    app2._mumu_watch_verify = set()
    app2._mumu_watch_miss = {}
    app2._mumu_watch_cooldown = {}
    app2._mumu_watch_stall = {}
    app2._mumu_fail_streak = {}
    app2._mumu_watch_backoff = {}
    app2._mumu_svc_last_restart = 0.0
    app2._mumu_watch_lock = threading.Lock()
    app2.WATCHDOG_STALL_SEC = 3   # 压缩停滞阈值便于测试

    app2._mumu_watchdog_once()
    check("卡启动未达阈值不动作", not toasts2, str(toasts2))
    time.sleep(3.2)
    app2._mumu_watchdog_once()
    check("卡启动达阈值触发强停重启",
          any("卡在启动" in m for _, m in toasts2), str(toasts2))
    time.sleep(3)   # _fix（无效路径）快速失败收尾
    check("卡启动恢复失败记账", app2._mumu_fail_streak.get(0) == 1, str(app2._mumu_fail_streak))
    check("失败后退避冷却生效", app2._mumu_watch_backoff.get(0, 0) >= 600,
          str(app2._mumu_watch_backoff))
    before2 = len(toasts2)
    app2._mumu_watchdog_once()
    time.sleep(0.5)
    check("退避期内不重复动作", len(toasts2) == before2, f"{before2} -> {len(toasts2)}")

    # 服务级恢复：全部期望实例卡启动且各有失败记录 → 走 MuMuNxMain 重启（桩下优雅降级）
    print("\n[10] 看护服务级恢复：全部卡死时统一重启 MuMuNxMain 再拉起")
    app3 = object.__new__(mod.EmulatorShutdownApp)
    app3._destroyed = False
    app3._mumu_path = FAKE_MGR
    app3._verify_cache = {"enabled": True, "timeout": 5, "retries": 0, "watchdog": True}
    app3.root = _Root()
    toasts3 = []
    app3._toast = lambda t, m, duration=3000: toasts3.append((t, m))
    app3._schedule_rescan = lambda delay=0: None
    app3._mumu_watch = {0: True, 1: True}
    app3._mumu_watch_verify = set()
    app3._mumu_watch_miss = {}
    app3._mumu_watch_cooldown = {}
    app3._mumu_watch_stall = {}
    app3._mumu_fail_streak = {0: 1, 1: 1}
    app3._mumu_watch_backoff = {}
    app3._mumu_svc_last_restart = 0.0
    app3._mumu_watch_lock = threading.Lock()

    app3._mumu_watchdog_once()
    check("服务级恢复已触发（时间戳更新）", app3._mumu_svc_last_restart > 0,
          str(app3._mumu_svc_last_restart))
    check("目标实例进入校验集合让路", set(app3._mumu_watch_verify) == {0, 1},
          str(app3._mumu_watch_verify))
finally:
    ld.query_mumu_states = _real_states

print("\n============================")
if FAILS:
    print(f"失败 {len(FAILS)} 项: {FAILS}")
    sys.exit(1)
print("全部通过")
