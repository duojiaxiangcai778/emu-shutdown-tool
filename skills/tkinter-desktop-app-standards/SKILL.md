# Tkinter Desktop App Standards

适用于本项目的 Tkinter 开发与维护规范，源自 Hermes Desktop 的桌面应用经验并已移除平台专属指令。

## 核心规则

- 所有耗时的模拟器探测、进程扫描、PowerShell/DISM 调用和启动/关闭命令必须放到后台线程。
- 后台线程不得直接操作 Tk 控件或读写 `tk.Variable`，统一使用 `root.after(0, callback)` 回到主线程。
  启动间隔这类需要跨线程读取的值，用主线程镜像变量（`_launch_interval_cache` + `_read_launch_interval()`）。
- `_toast` 可以在任意线程调用，它自己会回到主线程；不要绕过它直接建 Toplevel。
- UI 回调和 daemon 线程必须捕获 `Exception`，并通过项目现有日志函数记录。
  不要写 `except Exception: pass` —— `root.report_callback_exception` 已接管未捕获异常，静默吞掉会让"界面没反应"变成无头悬案。
- 用户修改任务、勾选实例或改变开关后立即保存配置，关闭窗口前再次保存。
- 配置加载完成前不要允许保存操作覆盖磁盘文件。
- 定时器循环必须在异常时将任务恢复为非运行状态并记录日志。
- `_flush_log()` 只写尚未落盘的部分。改回"每次重写整个缓冲"会让主线程每 50 秒做一次越来越长的文件写入，运行越久越卡。
- 保持 `shutdown_tasks_frame`、`launch_tasks_frame`、`inst_rows_frame` 和任务 `vars` 字典等现有业务契约。

## UI 约束

- 主界面用顶部分段标签分流（自定义页面切换，不是 ttk.Notebook）。每个页面只有一个滚动区，由 `make_scroll_page()` 创建，不要嵌套 Canvas 滚动区。
- 滚轮事件由全局唯一的 `_global_mousewheel` 处理，靠控件上的 `_scroll_canvas` 标记沿父链定位目标。
  不要在单个控件上再绑 `<MouseWheel>`；也不要用 `event.delta // 120` 换算步长（向下取整对正负不对称，触摸板会单向失灵）。
- 新增控件优先使用现有颜色常量与 `RoundedButton`，不要硬编码十六进制色值或 `"white"`。
- 需要指定按钮层级时给 `RoundedButton` 传 `variant`（`outline` / `outline-danger` / `outline-success` / `ghost`）。
- 路径输入必须支持回车和失焦验证，并在无效时恢复可用状态。
- 不要在主线程周期性调用可能阻塞的 MuMu 扫描。

## 验证

```powershell
.venv\Scripts\python.exe -m py_compile 模拟器管理工具.pyw ld_instance_manager.py
.venv\Scripts\python.exe _ui_smoke.py
```

`_ui_smoke.py` 是结构冒烟测试：覆盖滚轮换算、日志只增量落盘、控件契约、分段标签切换、
实例列表重建与跳过、环境页重建、按钮 API 和真实退出路径。
它把 `_lazy_init` 替换为空操作，所以不会真实探测模拟器、也不会自动恢复快照。

完成 UI 改动后至少验证：启动、标签页切换、创建任务、关闭窗口和配置保存。
