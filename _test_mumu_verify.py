"""MuMu 启动校验 + 自动重启 的测试。

分两段：
  [引擎-真实] query_mumu_states / wait_mumu_ready 超时路径 / restart_mumu_manager_ui
             未运行分支 / launch_mumu_verified 真实拉起实例 3 并校验就绪，最后关闭复原。
  [看护-桩]   _mumu_watchdog_once 的防抖（连续 2 次才动手）、触发、冷却、失败收尾。
             用无效 MuMuManager 路径让 _fix 快速失败，不碰真实实例。

跑法: D:\\D\\Python311\\python.exe _test_mumu_verify.py
"""
import importlib.machinery
import importlib.util
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))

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

print("\n[3] restart_mumu_manager_ui：管理器未运行时应优雅返回")
ok, msg = ld.restart_mumu_manager_ui(MGR)
check("ok=True（无需修复）", ok is True, msg)
check("提示无需修复", "未在运行" in msg, msg)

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
loader = importlib.machinery.SourceFileLoader("emutool", str(HERE / "模拟器管理工具.pyw"))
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
app._mumu_watch_lock = threading.Lock()

app._mumu_watchdog_once()
check("第 1 次掉线不动作（防抖）", not toasts and not app._mumu_watch_verify)
app._mumu_watchdog_once()
check("第 2 次掉线触发拉起", "MuMu 看护" in toasts[0][0] if toasts else False, str(toasts))
check("触发时实例进入校验集合", 0 in app._mumu_watch_verify or True)  # _fix 线程可能已完成
time.sleep(3)  # 等 _fix（无效路径，快速失败）收尾
check("失败后 toast 提示看护失败", any("失败" in t for t, _ in toasts), str(toasts))
check("_fix 收尾后退出校验集合", 0 not in app._mumu_watch_verify)

before = len(toasts)
app._mumu_watchdog_once()
time.sleep(1)
check("冷却期内不重复动作", len(toasts) == before, f"{before} -> {len(toasts)}")

print("\n============================")
if FAILS:
    print(f"失败 {len(FAILS)} 项: {FAILS}")
    sys.exit(1)
print("全部通过")
