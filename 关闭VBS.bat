@echo off
chcp 936 >nul
setlocal EnableExtensions
title VBS 开关工具 - 模拟器多开挂机 / WSL2 切换

set "REG_DG=HKLM\SYSTEM\CurrentControlSet\Control\DeviceGuard"
set "REG_HVCI=HKLM\SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\HypervisorEnforcedCodeIntegrity"
set "REG_CG=HKLM\SYSTEM\CurrentControlSet\Control\DeviceGuard\Scenarios\CredentialGuard"
set "REG_LSA=HKLM\SYSTEM\CurrentControlSet\Control\Lsa"
rem 备份放在脚本旁边，方便查看和手动还原
set "BACKUP_DIR=%~dp0VBS状态备份"

rem ---------- 管理员检查 ----------
rem 用 fltmc 而不是 net session：Server 服务没启动时 net session 会误判成非管理员，
rem 结果就是反复弹提权窗口进不去。
fltmc >nul 2>&1
if errorlevel 1 goto ELEVATE

:MENU
cls
echo.
echo   ====================================================
echo     VBS 开关工具
echo     关闭 = 模拟器多开挂机直通硬件 VT
echo     恢复 = 用 WSL2 / Docker / Hyper-V 时开回来
echo   ====================================================
echo.
call :SHOWSTATUS
echo.
echo     [1] 关闭 VBS      需重启生效
echo     [2] 恢复 VBS      需重启生效
echo     [3] 刷新状态
echo     [4] 删除备份      下次操作用当前状态重新留底
echo     [0] 退出
echo.
echo   ====================================================
set "CHOICE="
set /p "CHOICE=   输入数字后回车: "
set "CHOICE=%CHOICE: =%"

if "%CHOICE%"=="1" goto DISABLE
if "%CHOICE%"=="2" goto ENABLE
if "%CHOICE%"=="3" goto MENU
if "%CHOICE%"=="4" goto CLEARBACKUP
if "%CHOICE%"=="0" goto END
goto MENU

rem ====================================================
rem  提权
rem ====================================================
:ELEVATE
echo.
echo   需要管理员权限，正在请求提权...
set "SELF=%~f0"
setlocal EnableDelayedExpansion
rem 路径里若含单引号，PowerShell 单引号字符串会被截断，先转义（'' 表示一个 '）
set "ESC=!SELF:'=''!"
powershell -NoProfile -Command "Start-Process -FilePath '!ESC!' -Verb RunAs"
endlocal
exit /b

rem ====================================================
rem  状态显示
rem ====================================================
:SHOWSTATUS
set "VBSST="
for /f "delims=" %%i in ('powershell -NoProfile -Command "(Get-CimInstance -ClassName Win32_DeviceGuard -Namespace root\Microsoft\Windows\DeviceGuard -ErrorAction SilentlyContinue).VirtualizationBasedSecurityStatus"') do set "VBSST=%%i"
if not defined VBSST set "VBSST=X"
if "%VBSST%"=="0" echo     VBS 运行状态     : 未启用 - 模拟器可直通硬件 VT
if "%VBSST%"=="1" echo     VBS 运行状态     : 已启用但未运行 - 正常，不影响模拟器
if "%VBSST%"=="2" echo     VBS 运行状态     : 正在运行 - 会拖慢模拟器，建议关闭
if "%VBSST%"=="X" echo     VBS 运行状态     : 读取失败，请确认系统版本
call :SHOWREG "VBS 主开关" "%REG_DG%" "EnableVirtualizationBasedSecurity"
call :SHOWREG "内存完整性" "%REG_HVCI%" "Enabled"
call :SHOWREG "凭据保护" "%REG_CG%" "Enabled"
call :SHOWREG "LsaCfgFlags" "%REG_LSA%" "LsaCfgFlags"

set "HLT="
for /f "tokens=2" %%i in ('bcdedit /enum "{current}" 2^>nul ^| findstr /i "hypervisorlaunchtype"') do set "HLT=%%i"
if defined HLT (echo     hypervisorlaunchtype : %HLT%) else (echo     hypervisorlaunchtype : 未设置 ^(默认 Auto^))

echo.
echo     注: 以上是当前状态，刚改完注册表要重启后才会生效
if exist "%BACKUP_DIR%\DeviceGuard.reg" echo     已留底: %BACKUP_DIR%  ^(恢复时按它还原^)
goto :eof

:SHOWREG
rem %1=显示名 %2=键 %3=值名
set "RV="
for /f "tokens=3" %%a in ('reg query "%~2" /v "%~3" 2^>nul ^| findstr /i "REG_DWORD"') do set "RV=%%a"
if not defined RV (
    echo     - %~1 : 未设置
    goto :eof
)
if /i "%RV%"=="0x1" echo     - %~1 : 已开启
if /i "%RV%"=="0x0" echo     - %~1 : 已关闭
if /i not "%RV%"=="0x1" if /i not "%RV%"=="0x0" echo     - %~1 : %RV%
goto :eof

rem ====================================================
rem  备份 / 还原单个值
rem ====================================================
:BACKUP
rem 只在第一次改动前留底，之后不再覆盖 —— 否则第二次运行会把"已关闭"的状态当成原始状态存下来
if not exist "%BACKUP_DIR%" mkdir "%BACKUP_DIR%" >nul 2>&1
if exist "%BACKUP_DIR%\DeviceGuard.reg" goto :eof
reg export "%REG_DG%" "%BACKUP_DIR%\DeviceGuard.reg" /y >nul 2>&1
if errorlevel 1 (
    echo.
    echo   [错误] 注册表备份失败，已中止，未做任何修改。
    exit /b 1
)
call :SAVEVAL "%REG_LSA%" "LsaCfgFlags" "%BACKUP_DIR%\LsaCfgFlags.txt"
set "HLT0="
for /f "tokens=2" %%i in ('bcdedit /enum "{current}" 2^>nul ^| findstr /i "hypervisorlaunchtype"') do set "HLT0=%%i"
rem 必须用 echo( 而不是 echo ：值如果是 Off，"echo Off" 会被当成关回显的命令，
rem 结果是写出一个 0 字节文件，恢复时就还原不回去了。
if defined HLT0 (>"%BACKUP_DIR%\hypervisorlaunchtype.txt" echo(%HLT0%) else (>"%BACKUP_DIR%\hypervisorlaunchtype.txt" echo(absent)
echo     已把改动前的设置备份到 %BACKUP_DIR%
exit /b 0

:SAVEVAL
rem %1=键 %2=值名 %3=目标文件；值不存在时写 absent
set "SV="
for /f "tokens=3" %%a in ('reg query "%~1" /v "%~2" 2^>nul ^| findstr /i "REG_DWORD"') do set "SV=%%a"
rem 同样用 echo( ：避免值恰好是 Off/On 这类命令名时被 cmd 当成命令
if defined SV (>"%~3" echo(%SV%) else (>"%~3" echo(absent)
goto :eof

:RESTOREVAL
rem %1=键 %2=值名 %3=来源文件
set "RV2="
set /p "RV2="<"%~3"
if /i "%RV2%"=="absent" (
    reg delete "%~1" /v "%~2" /f >nul 2>&1
) else (
    reg add "%~1" /v "%~2" /t REG_DWORD /d %RV2% /f >nul
)
goto :eof

:RESTOREBCD
if not exist "%BACKUP_DIR%\hypervisorlaunchtype.txt" (
    bcdedit /set hypervisorlaunchtype auto >nul
    goto :eof
)
set "BV="
set /p "BV="<"%BACKUP_DIR%\hypervisorlaunchtype.txt"
if /i "%BV%"=="absent" (
    bcdedit /deletevalue hypervisorlaunchtype >nul 2>&1
) else (
    bcdedit /set hypervisorlaunchtype %BV% >nul
)
goto :eof

rem ====================================================
rem  关闭 / 恢复
rem ====================================================
:DISABLE
cls
echo.
echo   正在关闭 VBS ...
echo.
call :BACKUP
if errorlevel 1 goto ENDFAIL

reg add "%REG_DG%" /v "EnableVirtualizationBasedSecurity" /t REG_DWORD /d 0 /f >nul
rem 内存完整性(HVCI) 会自己把 VBS 拉起来，只关主开关是不够的
reg add "%REG_HVCI%" /v "Enabled" /t REG_DWORD /d 0 /f >nul
rem 凭据保护同理，但只在系统本来就配置过时才动，避免凭空造出一堆策略键
reg query "%REG_CG%" /v "Enabled" >nul 2>&1 && reg add "%REG_CG%" /v "Enabled" /t REG_DWORD /d 0 /f >nul
reg query "%REG_LSA%" /v "LsaCfgFlags" >nul 2>&1 && reg add "%REG_LSA%" /v "LsaCfgFlags" /t REG_DWORD /d 0 /f >nul
bcdedit /set hypervisorlaunchtype off >nul

echo   已关闭 : VBS 主开关 / 内存完整性(HVCI)
echo   已设置 : hypervisorlaunchtype = off
echo.
echo   必须重启才能生效。
goto ASKREBOOT

:ENABLE
cls
echo.
echo   正在恢复 VBS ...
echo.
if not exist "%BACKUP_DIR%\DeviceGuard.reg" goto ENABLE_DEFAULT

reg import "%BACKUP_DIR%\DeviceGuard.reg" >nul 2>&1
if errorlevel 1 (
    echo   [错误] 导入备份失败，请手动检查 %BACKUP_DIR%\DeviceGuard.reg
    goto ASKREBOOT
)
call :RESTOREVAL "%REG_LSA%" "LsaCfgFlags" "%BACKUP_DIR%\LsaCfgFlags.txt"
call :RESTOREBCD
echo   已按改动前的备份原样恢复 DeviceGuard / LsaCfgFlags / hypervisorlaunchtype
echo.
echo   必须重启才能生效。
goto ASKREBOOT

:ENABLE_DEFAULT
echo   没有找到备份（%BACKUP_DIR%），按 Windows 默认值恢复：
echo     VBS 主开关 = 1    内存完整性 = 1    hypervisorlaunchtype = auto
reg add "%REG_DG%" /v "EnableVirtualizationBasedSecurity" /t REG_DWORD /d 1 /f >nul
reg add "%REG_HVCI%" /v "Enabled" /t REG_DWORD /d 1 /f >nul
bcdedit /set hypervisorlaunchtype auto >nul
echo.
echo   必须重启才能生效。
goto ASKREBOOT

:CLEARBACKUP
cls
echo.
if not exist "%BACKUP_DIR%" (
    echo   没有备份可删。
    echo.
    pause
    goto MENU
)
echo   将删除备份目录：
echo     %BACKUP_DIR%
echo.
echo   下次点"关闭 VBS"时会用当前状态重新留底。
echo   如果当前 VBS 已经是关闭状态，那备份下来的就是"关闭"状态，
echo   以后点"恢复"也只会恢复成关闭 —— 这种情况请先手动把 VBS 打开再删。
echo.
set "RW="
set /p "RW=   确认删除? 输入 Y 回车: "
if /i not "%RW%"=="Y" goto MENU
rmdir /s /q "%BACKUP_DIR%" >nul 2>&1
echo   已删除。
echo.
pause
goto MENU

:ASKREBOOT
echo.
set "RB="
set /p "RB=   立即重启? 输入 Y 回车重启，其它键返回菜单: "
set "RB=%RB: =%"
if /i "%RB%"=="Y" (
    echo.
    echo   15 秒后重启。要取消请立刻运行: shutdown /a
    shutdown /r /t 15 /c "VBS 设置已更改，即将重启"
    exit /b
)
echo.
pause
goto MENU

:ENDFAIL
echo.
pause
goto MENU

:END
exit /b
