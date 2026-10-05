"""临时结构冒烟测试 — 验证 UI 重建后控件契约与滚轮逻辑，跑完即删。

刻意不启动定时器 / 不做真实探测：
  * _lazy_init 被替换为空操作（它会自动探测模拟器路径、可能自动恢复快照）
  * 不进入 mainloop
Tk 在有 pending after 回调时 destroy() 会挂住，所以退出前统一清理。
"""
import importlib.machinery
import importlib.util
import sys
import tkinter as tk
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


# ---- 载入被测模块（不执行 main） ----
loader = importlib.machinery.SourceFileLoader("emutool", str(ROOT / "模拟器管理工具.pyw"))
spec = importlib.util.spec_from_loader("emutool", loader)
mod = importlib.util.module_from_spec(spec)
sys.modules["emutool"] = mod
loader.exec_module(mod)
print("模块载入完成")

# ============================================================
print("\n[1] 滚轮步进换算")


class Ev:
    def __init__(self, delta):
        self.delta = delta


check("delta=-120 向下滚 60px", mod._wheel_pixels(Ev(-120)) == 60, mod._wheel_pixels(Ev(-120)))
check("delta=+120 向上滚 -60px", mod._wheel_pixels(Ev(120)) == -60, mod._wheel_pixels(Ev(120)))
check("触摸板 -40 向下有响应", mod._wheel_pixels(Ev(-40)) == 20, mod._wheel_pixels(Ev(-40)))
check("触摸板 +40 向上有响应", mod._wheel_pixels(Ev(40)) == -20, mod._wheel_pixels(Ev(40)))
check("极小 delta 也不为 0", mod._wheel_pixels(Ev(1)) != 0)
check("delta=0 不动", mod._wheel_pixels(Ev(0)) == 0)
check("正负号对称（旧实现 // 取整不对称）",
      mod._wheel_pixels(Ev(-40)) == -mod._wheel_pixels(Ev(40)))

# ============================================================
print("\n[2] 日志落盘（旧实现每 50 秒重写整个缓冲）")
# 指向临时文件，绝不碰用户真实的运行日志
import tempfile
log_path = Path(tempfile.gettempdir()) / "emutool_smoke_log.txt"
if log_path.is_file():
    log_path.unlink()
mod._LOG_FILE = log_path
check("日志路径已改到临时目录", mod._get_log_path() == log_path)
mod._log_info("冒烟测试第一行")
mod._flush_log()
size1 = log_path.stat().st_size
mod._flush_log()
size2 = log_path.stat().st_size
check("无新内容时不再写文件", size1 == size2, f"{size1} -> {size2}")
mod._log_info("冒烟测试第二行")
mod._flush_log()
text = log_path.read_text(encoding="utf-8")
check("文件包含第一行", "冒烟测试第一行" in text)
check("文件包含第二行", "冒烟测试第二行" in text)
check("第一行只出现一次", text.count("冒烟测试第一行") == 1,
      f"出现 {text.count('冒烟测试第一行')} 次")
check("缓冲区有界", mod._LOG_BUFFER.maxlen == mod.LOG_BUFFER_MAX)
check("待落盘缓冲写后清空", len(mod._LOG_PENDING) == 0, len(mod._LOG_PENDING))
check("累计计数单调", mod._LOG_TOTAL >= 2, mod._LOG_TOTAL)

# ============================================================
print("\n[3] 界面构建")
mod.EmulatorShutdownApp._lazy_init = lambda self: None
root = tk.Tk()
root.withdraw()
app = mod.EmulatorShutdownApp(root)

# 注意：不能用 root.after_cancel 取消画布自己排的 after_idle ——
# tkinter 的 after_cancel 会用调用者（root）去 deletecommand，
# 命令虽然删掉了，但画布的 _tclCommands 里会留下失效条目，
# 之后画布 destroy 时就会报 "can't delete Tcl command"。
# 让 update() 正常跑一遍这些 idle 回调，它们会自己清理干净。
root.geometry("+4000+4000")
root.deiconify()
root.update()

for attr in ["ld_path_var", "ld_path_entry", "mumu_path_var", "mumu_path_entry",
             "launch_interval_var", "launch_btn", "launch_status_var",
             "shutdown_var", "restart_var", "auto_launch_var", "auto_start_var",
             "inst_rows_frame", "shutdown_tasks_frame", "launch_tasks_frame",
             "env_score_var", "env_score_lbl", "env_frame", "env_scan_btn",
             "env_fix_btn", "env_status_var", "env_detail_text", "_log_text",
             "_workspace", "_kill_status_var"]:
    check(f"控件存在: {attr}", hasattr(app, attr))

check("_launch_interval_cache 已初始化", app._launch_interval_cache == 5)
app.launch_interval_var.set("9")
check("间隔镜像随 Spinbox 更新", app._read_launch_interval() == 9,
      app._read_launch_interval())
app.launch_interval_var.set("abc")
check("非法输入保留上一个合法值", app._read_launch_interval() == 9,
      app._read_launch_interval())
app.launch_interval_var.set("-3")
check("负数被夹到 0", app._read_launch_interval() == 0,
      app._read_launch_interval())
app.launch_interval_var.set("7")

check("窗口标题", "模拟器管理工具" in root.title(), root.title())
check("最小尺寸未缩小", root.minsize()[0] >= 900, root.minsize())

# ============================================================
print("\n[4] 滚轮分发")


def find_scrollable(w, out):
    if getattr(w, "_scroll_canvas", None) is not None:
        out.append(w)
    for c in w.winfo_children():
        find_scrollable(c, out)
    return out


def find_labels(w, texts, out):
    if isinstance(w, tk.Label) and w.cget("text") in texts:
        out.append(w)
    for c in w.winfo_children():
        find_labels(c, texts, out)
    return out


def has_scrollable(w):
    if getattr(w, "_scroll_canvas", None) is not None:
        return True
    return any(has_scrollable(c) for c in w.winfo_children())


scrollers = [c for c in dict.fromkeys(find_scrollable(root, [])) if isinstance(c, tk.Canvas)]
check("存在页面滚动容器（实例/任务/诊断）", len(scrollers) >= 3, f"{len(scrollers)} 个")
# 单层：每个滚动 canvas 的祖先里不应再有滚动 canvas
nested = [c for c in scrollers if mod._find_scroll_canvas(c.master) is not None]
check("滚动容器只有一层，未嵌套", not nested, nested)

content = next((c for c in root.winfo_children() if has_scrollable(c)), None)
check("找到内容区", content is not None)

nav_labels = []
for child in root.winfo_children():
    if child is content:
        continue
    found = find_labels(child, ("实例", "任务", "诊断", "日志"), [])
    if len(found) >= 4:
        nav_labels = found
        break
check("找到 4 个分段标签", len(nav_labels) == 4, f"{len(nav_labels)} 个")

if scrollers:
    check("滚轮：滚动容器自身可解析", mod._find_scroll_canvas(scrollers[0]) is scrollers[0])
    check("滚轮：Text 被识别为原生滚动控件", mod._is_native_scroll_widget(app._log_text))
    check("滚轮：Frame 不是原生滚动控件", not mod._is_native_scroll_widget(scrollers[0]))
    check("滚轮：孤立控件返回 None", mod._find_scroll_canvas(tk.Frame(root)) is None)

# ============================================================
print("\n[5] 分段标签切换与滚轮转发")
PAGE_OF = {"实例": 0, "任务": 1, "诊断": 2, "日志": 3}
page_frames = content.winfo_children() if content else []


def packed_index():
    idx = [i for i, p in enumerate(page_frames) if p.winfo_manager()]
    return idx[0] if len(idx) == 1 else None


check("初始只挂载一页", packed_index() is not None, packed_index())

for lbl in nav_labels:
    name = lbl.cget("text")
    lbl.event_generate("<Button-1>")
    root.update()
    actual = {l.cget("text"): str(l.cget("fg")).lower() for l in nav_labels}  # Tk 会小写化
    check(f"点击「{name}」切到对应页",
          packed_index() == PAGE_OF[name], f"挂载第 {packed_index()} 页")
    check(f"「{name}」高亮为主色",
          actual.get(name) == mod.PRIMARY.lower(), actual)
    check(f"「{name}」其余标签为未选中色",
          all(v != mod.PRIMARY.lower() for k, v in actual.items() if k != name), actual)

# 滚轮事件打到页面深处的子控件上，应当滚动所在页面的 canvas
target_page = page_frames[PAGE_OF["任务"]] if len(page_frames) > 3 else None
if target_page is not None and scrollers:
    deep = target_page
    for _ in range(6):
        kids = deep.winfo_children()
        if not kids:
            break
        deep = kids[0]
    resolved = mod._find_scroll_canvas(deep)
    check("滚轮：页面深处子控件能定位到本页 canvas",
          resolved is not None and resolved in scrollers, resolved)
    if resolved is not None:
        resolved.configure(scrollregion=(0, 0, 100, 5000))
        root.update()
        before = resolved.yview()[0]
        mod._global_mousewheel(type("E", (), {"widget": deep, "delta": -120})())
        root.update()
        check("滚轮：向下滚动生效", resolved.yview()[0] > before,
              f"{before} -> {resolved.yview()[0]}")
        mid = resolved.yview()[0]
        mod._global_mousewheel(type("E", (), {"widget": deep, "delta": 120})())
        root.update()
        check("滚轮：向上滚动生效", resolved.yview()[0] < mid,
              f"{mid} -> {resolved.yview()[0]}")
# 日志页的 Text 不应被页面滚轮抢走
check("滚轮：文本控件不被页面抢走",
      mod._is_native_scroll_widget(app._log_text))

# ============================================================
print("\n[6] 任务行")
app._config_loaded = True
app._save_tasks_config = lambda: None      # 不落盘，避免污染真实配置

before_s = len(app.shutdown_tasks)
app._add_task("shutdown")
check("创建关闭任务", len(app.shutdown_tasks) == before_s + 1, len(app.shutdown_tasks))
if app.shutdown_tasks:
    t = app.shutdown_tasks[-1]
    for key in ("act_btn", "st_lbl", "h_spin", "m_spin", "cd_spin", "en_var", "mode_var"):
        check(f"关闭任务 vars 含 {key}", key in t["vars"])
    check("任务按钮文案为中文", t["vars"]["act_btn"]._text in ("启动", "暂停", "处理中"),
          t["vars"]["act_btn"]._text)

before_l = len(app.launch_tasks)
app._add_launch_task()
check("创建启动任务", len(app.launch_tasks) == before_l + 1, len(app.launch_tasks))
if app.launch_tasks:
    t = app.launch_tasks[-1]
    for key in ("act_btn", "st_lbl", "h_spin", "m_spin", "cd_spin", "en_var", "mode_var"):
        check(f"启动任务 vars 含 {key}", key in t["vars"])

# ============================================================
print("\n[7] 实例列表")
fake_ld = [{"name": "leidian0", "settings": {"cpu": 4, "memory": 4096, "root": True},
            "index": 0, "running": True},
           {"name": "leidian1", "settings": {"cpu": 2, "memory": 2048, "root": False},
            "index": 1, "running": False}]
fake_mumu = [{"index": 0, "name": "MuMu实例", "running": False,
              "cpu": 4, "memory": 4096, "root": True}]
app._ld_paths = app._ld_paths or {}
app._display_instances(fake_ld, fake_mumu)
root.update()
n_children = len(app.inst_rows_frame.winfo_children())
check("实例列表已渲染", n_children > 0, n_children)
check("勾选变量数量正确", len(app._inst_vars) == 3, len(app._inst_vars))
check("实例列表在滚动区内", mod._find_scroll_canvas(app.inst_rows_frame) is not None)
sig = app._inst_signature
app._display_instances(fake_ld, fake_mumu)
check("内容不变时签名一致", app._inst_signature == sig)
check("内容不变时未重建", len(app.inst_rows_frame.winfo_children()) == n_children)
fake_ld[0]["running"] = False
app._display_instances(fake_ld, fake_mumu)
check("运行状态变化时重建", app._inst_signature != sig)
app._display_instances([], [])
check("空实例列表可渲染", len(app.inst_rows_frame.winfo_children()) > 0)

# ---- 选择实例弹窗：这里也做了滚轮统一，值得覆盖 ----
print("\n[7b] 选择实例弹窗")
app._display_instances(fake_ld, fake_mumu)
root.update()
before = len([w for w in root.winfo_children() if isinstance(w, tk.Toplevel)])
try:
    app._pick_instances({"instances": []}, None)
    root.update()
    toplevels = [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]
    check("弹窗已打开", len(toplevels) == before + 1, len(toplevels))
    dlg = toplevels[-1]
    check("弹窗背景为浅色主题", str(dlg.cget("bg")).lower() == mod.BG.lower(),
          dlg.cget("bg"))
    canvases = find_scrollable(dlg, [])
    check("弹窗内有滚动容器", len(canvases) >= 1, len(canvases))
    check("弹窗滚动容器已登记到全局滚轮分发",
          all(getattr(c, "_scroll_canvas", None) is not None for c in canvases))
    # 悬停在内部勾选行上时也应能解析到同一个 canvas
    deep = canvases[0]
    for _ in range(4):
        kids = deep.winfo_children()
        if not kids:
            break
        deep = kids[0]
    check("弹窗内深层控件能解析到 canvas",
          mod._find_scroll_canvas(deep) in canvases, mod._find_scroll_canvas(deep))
    dlg.grab_release()
    dlg.destroy()
    root.update()
    check("弹窗已关闭",
          len([w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]) == before)
except Exception as e:
    import traceback
    check("选择实例弹窗可用", False, repr(e))
    print(traceback.format_exc())

# ============================================================
print("\n[8] 环境诊断页")
try:
    app._rebuild_env_ui([{"name": "hyperv", "label": "Hyper-V", "enabled": True, "raw": "已启用"},
                         {"name": "vbs", "label": "VBS", "enabled": False, "raw": "已关闭"}])
    check("_rebuild_env_ui 可运行", True)
except Exception as e:
    check("_rebuild_env_ui 可运行", False, repr(e))
try:
    app.env_score_lbl.config(fg=mod.GREEN)
    check("env_score_lbl.config 不再抛异常（原先该控件不存在）", True)
except Exception as e:
    check("env_score_lbl.config 不再抛异常（原先该控件不存在）", False, repr(e))

# ============================================================
print("\n[9] 日志面板")
mod._log_info("面板刷新测试行")
app._log_displayed_count = 0
app._refresh_log_display()
shown = app._log_text.get("1.0", "end-1c")
check("日志面板显示内容", "面板刷新测试行" in shown)
mod._log_info("面板第三行")
app._refresh_log_display()
shown2 = app._log_text.get("1.0", "end-1c")
check("增量追加而非重复整块", shown2.count("面板刷新测试行") == 1,
      shown2.count("面板刷新测试行"))
if app._log_refresh_id:
    root.after_cancel(app._log_refresh_id)
    app._log_refresh_id = None

# ============================================================
print("\n[10] 按钮 API 与配色")
btn = app.launch_btn
check("按钮是 Canvas 自绘圆角", isinstance(btn, tk.Canvas))
for meth in ("set_text", "config_bg", "config"):
    check(f"RoundedButton 保留 {meth}", hasattr(btn, meth))
btn.set_text("测试文本")
check("set_text 生效", btn._text == "测试文本")
btn.config_bg(mod.TEXT_LIGHT)
check("忙碌态走描边样式", btn._outlined, btn._fill)
btn.config_bg(mod.GREEN)
check("恢复为实心填充", (not btn._outlined) and btn._fill == mod.GREEN, btn._fill)
btn.config(command=lambda: None)
check("config(command=) 不抛异常", True)
light_fill_btn = mod.RoundedButton(root, text="取消", bg=mod.SLATE, font=app.f_small)
check("白底按钮自动转描边+深色文字",
      light_fill_btn._outlined and light_fill_btn._text_color == mod.TEXT,
      (light_fill_btn._outlined, light_fill_btn._text_color))
danger_btn = mod.RoundedButton(root, text="删除", bg=mod.WHITE,
                               variant="outline-danger", font=app.f_small)
check("危险描边按钮文字为红色", danger_btn._text_color == mod.RED, danger_btn._text_color)
check("主色为 Windows 11 蓝", mod.PRIMARY == "#0067C0", mod.PRIMARY)

# ============================================================
print("\n[10b] MuMu 路径与引擎版本（不再写死 12.0）")
import shutil
import ld_instance_manager as lm

# 目录名解析：引擎版本必须能变
check("解析 12.0 实例目录", lm.parse_mumu_vm_dir("MuMuPlayer-12.0-0") == ((12, 0), "0"))
check("解析 15.0 实例目录", lm.parse_mumu_vm_dir("MuMuPlayer-15.0-3") == ((15, 0), "3"))
check("解析三位版本", lm.parse_mumu_vm_dir("MuMuPlayer-16.1.2-11") == ((16, 1, 2), "11"))
check("缺少实例号的目录名不匹配", lm.parse_mumu_vm_dir("MuMuPlayer-15.0") is None)
check("无关键目录名不匹配", lm.parse_mumu_vm_dir("random-folder") is None)
check("空值不匹配", lm.parse_mumu_vm_dir(None) is None)

# 造一个假的「最新版」MuMu 布局：引擎 15.0，且同时留着一个 12.0 的同号残留
sandbox = Path(tempfile.gettempdir()) / "emutool_smoke_mumu"
if sandbox.is_dir():
    shutil.rmtree(sandbox, ignore_errors=True)
root_dir = sandbox / "MuMu Player 12"
(root_dir / "nx_main").mkdir(parents=True)
(root_dir / "nx_main" / "MuMuManager.exe").write_bytes(b"MZ")
(root_dir / "shell").mkdir()
for ver, idx in [("12.0", "0"), ("15.0", "0"), ("15.0", "1"), ("15.0", "2")]:
    cfg = root_dir / "vms" / f"MuMuPlayer-{ver}-{idx}" / "configs"
    cfg.mkdir(parents=True)
    (cfg / "vm_config.json").write_text(
        '{"vm": {"cpu": "4", "memory": "6", "root": "true"}}', encoding="utf-8")

fake_mgr = str(root_dir / "nx_main" / "MuMuManager.exe")
check("选目录能解析出 exe", lm.resolve_mumu_manager(str(root_dir)) == fake_mgr)
check("选 nx_main 能解析出 exe", lm.resolve_mumu_manager(str(root_dir / "nx_main")) == fake_mgr)
check("选 exe 原样返回", lm.resolve_mumu_manager(fake_mgr) == fake_mgr)
# 选了安装目录的上一级时，浅层搜索能兜住（对用户更友好）
check("选上层目录也能找到", lm.resolve_mumu_manager(str(sandbox)) == fake_mgr)
# 但深度有上限，不能把整个盘翻一遍
empty = sandbox / "empty"
empty.mkdir(exist_ok=True)
check("空目录返回 None", lm.resolve_mumu_manager(str(empty)) is None)
deep = sandbox / "deep" / "a" / "b" / "MuMu Player 12" / "nx_main"
deep.mkdir(parents=True, exist_ok=True)
(deep / "MuMuManager.exe").write_bytes(b"MZ")
check("超过 2 层的深层目录不再搜索", lm.resolve_mumu_manager(str(sandbox / "deep")) is None)
check("空路径返回 None", lm.resolve_mumu_manager("") is None)

found = lm.find_mumu_instances_on_disk(fake_mgr)
check("扫到 3 个实例（同号的 12.0 残留不算）", [f["index"] for f in found] == ["0", "1", "2"],
      [f["index"] for f in found])
by_index = {f["index"]: f for f in found}
check("同号实例保留更高引擎版本",
      by_index["0"]["version"] == (15, 0), by_index["0"]["version"])
check("实例目录解析正确",
      by_index["2"]["dir"].endswith("MuMuPlayer-15.0-2"), by_index["2"]["dir"])
check("按实例号查目录",
      lm.find_mumu_instance_dir("1", fake_mgr).endswith("MuMuPlayer-15.0-1"))
check("不存在的实例号返回 None", lm.find_mumu_instance_dir("9", fake_mgr) is None)
check("vms 目录发现",
      lm.find_mumu_vms_dirs(fake_mgr) == [str(root_dir / "vms")],
      lm.find_mumu_vms_dirs(fake_mgr))

# 内存单位：MuMu 用 GB，LDPlayer 用 MB
check("MuMu 内存按 GB 显示", mod._format_mumu_memory("6") == "6G")
check("大数按 MB 显示", mod._format_mumu_memory("6144") == "6144M")
check("小数 GB", mod._format_mumu_memory("3.5") == "3.5G")
check("非数字原样返回", mod._format_mumu_memory("?") == "?")
shutil.rmtree(sandbox, ignore_errors=True)

# 真实安装存在时，顺带验证注册表探测确实能定位到它
real = lm.detect_mumu_from_registry()
if real:
    check("注册表探测命中真实安装", Path(real).is_file(), real)
    check("探测结果确实叫 MuMuManager.exe",
          Path(real).name.lower() == "mumumanager.exe", real)
else:
    print("  跳过：本机注册表没有 MuMu 安装记录")

# ============================================================
print("\n[10c] 通知窗口（旧实现每次新建一个置顶窗口，会叠加盖住屏幕）")


def count_toplevels():
    return [w for w in root.winfo_children() if isinstance(w, tk.Toplevel)]


before_tl = len(count_toplevels())
for i in range(5):
    app._toast(f"标题{i}", f"第 {i} 条消息", 3000)
root.update()
after_tl = count_toplevels()
check("连发 5 条通知只产生 1 个窗口", len(after_tl) - before_tl == 1,
      f"新增 {len(after_tl) - before_tl} 个")
toast_win = app._toast_win
check("通知窗口是同一个实例", toast_win is not None and toast_win.winfo_exists())
check("显示的是最后一条消息", app._toast_msg.cget("text") == "第 4 条消息",
      app._toast_msg.cget("text"))
check("通知窗口是置顶的", bool(toast_win.attributes("-topmost")))
check("计时器已挂上", app._toast_timer is not None)

app._toast("再发一条", "复用同一个窗口", 3000)
root.update()
check("再次通知仍复用同一窗口",
      len(count_toplevels()) - before_tl == 1 and app._toast_win is toast_win)

app._hide_toast()
root.update()
check("收起后窗口仍在（可复用）", toast_win.winfo_exists())
check("收起后不可见", not toast_win.winfo_viewable())
check("收起后计时器已清空", app._toast_timer is None)

app._toast("恢复", "还能再显示", 3000)
root.update()
check("收起后能重新显示", toast_win.winfo_viewable() and app._toast_win is toast_win)

# ============================================================
print("\n[11] 退出（走真实的 _on_close 路径）")
# app 里所有 after_cancel 都与排期的控件一致，不会留下失效命令
import traceback
try:
    app._on_close()
    check("_on_close 未抛异常", True)
except Exception as e:
    check("_on_close 未抛异常", False, repr(e))
    print(traceback.format_exc())
check("关闭后标记为已销毁", app._destroyed is True)
check("关闭后定时器 id 已清空",
      app.scan_timer_id is None and app._log_refresh_id is None
      and app._rescan_timer_id is None)
try:
    check("root 已销毁", not root.winfo_exists())
except Exception:
    check("root 已销毁", True)
checks_after_close = True

print("\n" + "=" * 52)
if FAILS:
    print(f"失败 {len(FAILS)} 项:")
    for f in FAILS:
        print("  - " + f)
    sys.exit(1)
print("全部通过")
