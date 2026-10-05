"""验证关机逻辑的控制流 —— 绝不可能真的关机。

做法：
  * 把 _force_shutdown_windows / _do_scan / subprocess.run / find_ldplayer_install_path
    全部换成记录器，任何真实系统调用都不会发生
  * 再把 _do_shutdown_countdown 换成只记一笔的桩，这样连倒计时的 5 秒都不用等
    （倒计时本身由 _do_shutdown_countdown 的调用次数证明，不需要真的跑）
  * 额外单独验证 _force_shutdown_windows 的返回值判定，同样用桩替换 subprocess/user32

所以本脚本既不关机也不重启，甚至不会去碰 power API。
"""
import importlib.machinery
import importlib.util
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
FAILS = []


def check(name, cond, detail=""):
    line = ("  OK   " if cond else "  FAIL ") + name
    if detail and not cond:
        line += f"   {detail}"
    print(line)
    if not cond:
        FAILS.append(name)


TARGET = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "模拟器管理工具.pyw"
loader = importlib.machinery.SourceFileLoader("emutool", str(TARGET))
spec = importlib.util.spec_from_loader("emutool", loader)
mod = importlib.util.module_from_spec(spec)
sys.modules["emutool"] = mod
loader.exec_module(mod)
print("模块载入完成（以下全部使用桩，不会调用任何关机接口）\n")

# ---------------------------------------------------------------
# 1. _force_shutdown_windows 的返回值判定
# ---------------------------------------------------------------
print("[1] _force_shutdown_windows 返回值（桩掉 subprocess / user32 / advapi32）")


class FakeCompleted:
    def __init__(self, rc):
        self.returncode = rc
        self.stdout = b""
        self.stderr = b""


def install_power_stubs(rc_all=0, api_ok=True):
    calls = []

    class FakeSubprocess:
        CREATE_NO_WINDOW = 0

        @staticmethod
        def run(cmd, **kw):
            calls.append(cmd)
            return FakeCompleted(rc_all)

    class FakeFn:
        def __init__(self, name, ret):
            self._name = name
            self._ret = ret

        def __call__(self, *a, **kw):
            calls.append(self._name)
            return self._ret

    class FakeUser32:
        ExitWindowsEx = staticmethod(FakeFn("ExitWindowsEx", 1 if api_ok else 0))

    class FakeAdvapi:
        InitiateShutdownW = staticmethod(FakeFn("InitiateShutdownW", 1 if api_ok else 0))

    mod.subprocess = FakeSubprocess
    mod.user32 = FakeUser32
    mod.advapi32 = FakeAdvapi
    mod._enable_shutdown_privilege = lambda: calls.append("enable_priv")
    mod.time = type("T", (), {"sleep": staticmethod(lambda s: None),
                              "time": staticmethod(time.time)})
    return calls


calls = install_power_stubs(rc_all=0, api_ok=True)
ok = mod._force_shutdown_windows(False)
check("全部成功时返回 True", ok is True, ok)
check("关机时用的是 /s", ['shutdown', '/s', '/t', '0', '/f'] in calls, calls[:3])
check("四种方法都会尝试（保留冗余）",
      sum(1 for c in calls if c == "ExitWindowsEx") == 1
      and sum(1 for c in calls if c == "InitiateShutdownW") == 1
      and any(isinstance(c, list) and c[0] == "wmic" for c in calls), calls)

calls = install_power_stubs(rc_all=0, api_ok=True)
mod._force_shutdown_windows(True)
check("重启时用的是 /r", ['shutdown', '/r', '/t', '0', '/f'] in calls)

calls = install_power_stubs(rc_all=1, api_ok=False)
ok = mod._force_shutdown_windows(False)
check("四种方法全失败时返回 False（原来无条件 True）", ok is False, ok)

# ---------------------------------------------------------------
# 2. 关闭阶段抛异常时，是否仍然执行关机
# ---------------------------------------------------------------
print("\n[2] 关闭阶段异常时是否仍走关机路径")

SHUTDOWN_CALLS = []
REAL_HTTP = None


def install_flow_stubs(scan_raises=False):
    """只保留控制流：所有外部动作都变成记录器"""
    SHUTDOWN_CALLS.clear()

    def fake_scan():
        if scan_raises:
            raise RuntimeError("模拟扫描失败")
        return []

    # 让"有关闭阶段"的路径走到抛异常：用有进程 + 抛异常的扫描
    mod._do_scan = lambda: ([{"pid": 1, "name": "dnplayer.exe"}] if scan_raises
                            else [])
    mod._do_shutdown_countdown = lambda sr, st, pg, T, ts: SHUTDOWN_CALLS.append(
        "restart" if sr else "shutdown")
    mod._status_sink = []


def run_flow(do_shutdown, should_restart=False, scan_raises=False):
    install_flow_stubs(scan_raises=scan_raises)
    done = {}
    ev = None
    if scan_raises:
        # 让关闭阶段真的抛：扫描返回进程后，紧接着的 find_ldplayer_install_path 抛异常
        def boom(procs):
            raise RuntimeError("模拟关闭阶段异常")
        mod.find_ldplayer_install_path = boom
    ev = __import__("threading").Event()
    mod.graceful_kill_async(
        on_done=lambda *a: (done.setdefault("args", a), ev.set()),
        do_backup=False, do_shutdown=do_shutdown, should_restart=should_restart,
    )
    ev.wait(10)
    return done.get("args"), list(SHUTDOWN_CALLS)


args, sd = run_flow(do_shutdown=False)
check("do_shutdown=False 时不关机", sd == [], sd)
check("do_shutdown=False 时 on_done 报告未关机", args and args[5] is False, args)

args, sd = run_flow(do_shutdown=True)
check("无进程 + do_shutdown=True 时走关机", sd == ["shutdown"], sd)
check("无进程时 on_done 报告已关机", args and args[5] is True, args)

args, sd = run_flow(do_shutdown=True, should_restart=True)
check("无进程 + 重启 时走重启", sd == ["restart"], sd)

# 关键回归：关闭阶段抛异常
args, sd = run_flow(do_shutdown=True, scan_raises=True)
check("★ 关闭阶段抛异常时仍然执行关机（本次修复点）", sd == ["shutdown"], sd)
check("★ 该情况下 on_done 报告已关机", args and args[5] is True, args)

args, sd = run_flow(do_shutdown=False, scan_raises=True)
check("关闭阶段抛异常 + 未要求关机 → 不关机", sd == [], sd)
check("该情况下 on_done 报告未关机", args and args[5] is False, args)

print("\n" + "=" * 54)
if FAILS:
    print(f"失败 {len(FAILS)} 项:")
    for f in FAILS:
        print("  - " + f)
    sys.exit(1)
print("全部通过")
print("\n注：本脚本未调用 shutdown.exe / ExitWindowsEx / InitiateShutdown / wmic——"
      "\n    它们全部被替换成了记录器，_do_shutdown_countdown 也被桩替换，"
      "\n    所以不存在误关机的可能。")
