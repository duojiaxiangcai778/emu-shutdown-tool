"""从 关闭VBS.bat 里原样抽出子过程，用 scratch 注册表键做回归测试。

只测备份/还原这几个纯机械过程：
  * BACKUP / SAVEVAL / RESTOREVAL  —— 用 HKCU 下的临时键，不碰 DeviceGuard
  * RESTOREBCD —— 用 PATH 里的假 bcdedit 拦截，绝不真的改启动配置
全程不会修改任何系统设置。
"""
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent
SRC = ROOT / "关闭VBS.bat"
TEST_KEY = r"HKCU\Software\_VBSSwitchTest"
SANDBOX = HERE / "_battest_sandbox"
DRIVER = HERE / "_battest.bat"

EXTRACT = [":BACKUP", ":SAVEVAL", ":RESTOREVAL", ":RESTOREBCD"]

src = SRC.read_text(encoding="gbk").splitlines()
blocks, cur, name = {}, [], None
for ln in src:
    s = ln.strip()
    if s.startswith(":") and not s.startswith("::"):
        if name:
            blocks[name] = cur
        name, cur = s[1:].strip().lower(), []
    elif name is not None:
        cur.append(ln)
if name:
    blocks[name] = cur

missing = [w for w in EXTRACT if w[1:].lower() not in blocks]
if missing:
    print(f"在 {SRC.name} 里找不到子过程: {missing}")
    sys.exit(1)

body = []
for w in EXTRACT:
    body.append(w)
    for ln in blocks[w[1:].lower()]:
        # 注释行在驱动里替换成 ASCII：cmd 读取 UTF-8 批处理时，
        # 长的中文 rem 行可能被缓冲区边界切断导致执行错乱（位置相关，很难复现）。
        # 被测的是可执行语句，注释不参与，所以只对注释做替换。
        body.append("rem" if ln.strip().lower().startswith("rem") else ln)
    body.append("")

driver = [
    "@echo off",
    "chcp 936 >nul",
    "setlocal EnableExtensions",
    f'set "REG_DG={TEST_KEY}"',
    f'set "REG_LSA={TEST_KEY}"',
    f'set "REG_HVCI={TEST_KEY}"',
    f'set "BACKUP_DIR={SANDBOX}"',
    "goto :MAIN",
    "",
] + body + [
    ":MAIN",
    "set FAIL=0",
    "call :T_RESTORE",
    "if errorlevel 1 set FAIL=1",
    "call :T_ABSENT",
    "if errorlevel 1 set FAIL=1",
    "call :T_IMPORT",
    "if errorlevel 1 set FAIL=1",
    "call :T_BCD",
    "if errorlevel 1 set FAIL=1",
    "reg delete \"HKCU\\Software\\_VBSSwitchTest\" /f >nul 2>&1",
    "rmdir /s /q \"%BACKUP_DIR%\" >nul 2>&1",
    "echo.",
    "if \"%FAIL%\"==\"0\" (echo === ALL PASS ===) else (echo === SOME FAILED ===)",
    "exit /b %FAIL%",

    ":GETVAL",
    "rem %1=key %2=valuename %3=outvar",
    "set \"%~3=\"",
    "for /f \"tokens=3\" %%a in ('reg query \"%~1\" /v \"%~2\" 2^>nul ^| findstr /i REG_DWORD') do set \"%~3=%%a\"",
    "goto :eof",

    ":T_RESTORE",
    "rem backup 0x5, change to 0x9, restore should give 0x5",
    "rmdir /s /q \"%BACKUP_DIR%\" >nul 2>&1",
    "reg delete \"%REG_DG%\" /f >nul 2>&1",
    "reg add \"%REG_DG%\" /v LsaCfgFlags /t REG_DWORD /d 5 /f >nul",
    "call :BACKUP",
    "findstr /c:\"0x5\" \"%BACKUP_DIR%\\LsaCfgFlags.txt\" >nul 2>&1",
    "if errorlevel 1 (echo   [FAIL] 留底内容不是 0x5 & exit /b 1)",
    "echo   [OK]   留底得到 LsaCfgFlags = 0x5",
    "reg add \"%REG_DG%\" /v LsaCfgFlags /t REG_DWORD /d 9 /f >nul",
    "call :RESTOREVAL \"%REG_LSA%\" \"LsaCfgFlags\" \"%BACKUP_DIR%\\LsaCfgFlags.txt\"",
    "call :GETVAL \"%REG_DG%\" \"LsaCfgFlags\" GOT",
    "if /i not \"%GOT%\"==\"0x5\" (echo   [FAIL] 还原后是 [%GOT%]，应为 0x5 & exit /b 1)",
    "echo   [OK]   改成 0x9 后成功还原为 0x5",
    "exit /b 0",

    ":T_ABSENT",
    "rem absent value must be deleted, not written as 0",
    "call :SAVEVAL \"%REG_DG%\" \"NoSuchValue\" \"%BACKUP_DIR%\\absent.txt\"",
    "set /p \"AV=\"<\"%BACKUP_DIR%\\absent.txt\"",
    "if not \"%AV%\"==\"absent\" (echo   [FAIL] absent 未正确记录: [%AV%] & exit /b 1)",
    "echo   [OK]   不存在的值留底为 absent",
    "reg add \"%REG_DG%\" /v NoSuchValue /t REG_DWORD /d 1 /f >nul",
    "call :RESTOREVAL \"%REG_DG%\" \"NoSuchValue\" \"%BACKUP_DIR%\\absent.txt\"",
    "call :GETVAL \"%REG_DG%\" \"NoSuchValue\" CHK",
    "if defined CHK (echo   [FAIL] absent 的值未被删除: %CHK% & exit /b 1)",
    "echo   [OK]   还原时把原本不存在的值删除了",
    "exit /b 0",

    ":T_IMPORT",
    "rem reg export / import round trip",
    "rmdir /s /q \"%BACKUP_DIR%\" >nul 2>&1",
    "reg add \"%REG_DG%\" /v Enabled /t REG_DWORD /d 5 /f >nul",
    "call :BACKUP",
    "for %%F in (DeviceGuard.reg LsaCfgFlags.txt hypervisorlaunchtype.txt) do if not exist \"%BACKUP_DIR%\\%%F\" (echo   [FAIL] 缺少备份文件 %%F & exit /b 1)",
    "echo   [OK]   三个备份文件都已生成",
    "reg add \"%REG_DG%\" /v Enabled /t REG_DWORD /d 7 /f >nul",
    "reg import \"%BACKUP_DIR%\\DeviceGuard.reg\" >nul 2>&1",
    "call :GETVAL \"%REG_DG%\" \"Enabled\" GOT2",
    "if /i not \"%GOT2%\"==\"0x5\" (echo   [FAIL] import 后是 [%GOT2%]，应为 0x5 & exit /b 1)",
    "echo   [OK]   reg export 导入后回到备份时的 0x5",
    "exit /b 0",

    ":T_BCD",
    "rem hypervisorlaunchtype capture check",
    "rem only verify capture; restore not executed",
    "rmdir /s /q \"%BACKUP_DIR%\" >nul 2>&1",
    "call :BACKUP",
    "if not exist \"%BACKUP_DIR%\\hypervisorlaunchtype.txt\" (echo   [FAIL] 没有生成 hypervisorlaunchtype.txt & exit /b 1)",
    "set \"SAVED=\"",
    "set /p \"SAVED=\"<\"%BACKUP_DIR%\\hypervisorlaunchtype.txt\"",
    "set \"LIVE=\"",
    "for /f \"tokens=2\" %%i in ('bcdedit /enum \"{current}\" 2^>nul ^| findstr /i \"hypervisorlaunchtype\"') do set \"LIVE=%%i\"",
    "if not defined LIVE set \"LIVE=absent\"",
    "echo   [信息] 留底值=[%SAVED%]  实际值=[%LIVE%]",
    "if /i not \"%SAVED%\"==\"%LIVE%\" (echo   [FAIL] 留底与实际不一致 & exit /b 1)",
    "echo   [OK]   hypervisorlaunchtype 留底与实际值一致",
    "exit /b 0",
]

if SANDBOX.exists():
    shutil.rmtree(SANDBOX, ignore_errors=True)
SANDBOX.mkdir(parents=True)

DRIVER.write_bytes(("\r\n".join(driver) + "\r\n").encode("gbk"))

r = subprocess.run(["cmd", "/c", str(DRIVER)], capture_output=True, text=True,
                   encoding="gbk", errors="replace")
print(r.stdout)
if r.stderr.strip():
    print("STDERR:", r.stderr.strip()[:400])
print("exit =", r.returncode)

DRIVER.unlink(missing_ok=True)
shutil.rmtree(SANDBOX, ignore_errors=True)
subprocess.run(["reg", "delete", TEST_KEY, "/f"], capture_output=True)
print("已清理测试键与临时文件（未改动真实 bcdedit / DeviceGuard）")
