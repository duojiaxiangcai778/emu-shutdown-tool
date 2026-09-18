@echo off
chcp 936 >nul
setlocal EnableExtensions
title MuMu 模拟器 - 屏蔽自动更新工具

rem ---------- 管理员检查 ----------
rem 用 fltmc 而不是 net session：Server 服务没启动时 net session 会误判成非管理员，
rem 结果就是反复弹提权窗口却始终进不去。
fltmc >nul 2>&1
if errorlevel 1 goto ELEVATE

set "HOSTS=%windir%\System32\drivers\etc\hosts"
set "MARK=# MuMu-Block"
set "MUMU="

rem ---------- 自动探测 MuMu 安装目录（注册表优先，多候选兜底） ----------
for /f "usebackq delims=" %%i in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "$p='HKLM:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*','HKLM:\Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'; $x=Get-ItemProperty $p -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -like '*MuMu*' } | Select-Object -First 1; if ($x) { $x.InstallLocation }"`) do set "MUMU=%%i"
if not defined MUMU if exist "D:\E\MuMu Player 12\nx_main\MuMuNxMain.exe" set "MUMU=D:\E\MuMu Player 12"
if not defined MUMU if exist "C:\Program Files\Netease\MuMuPlayer-12.0\nx_main\MuMuNxMain.exe" set "MUMU=C:\Program Files\Netease\MuMuPlayer-12.0"
if not defined MUMU if exist "D:\Program Files\Netease\MuMuPlayer-12.0\nx_main\MuMuNxMain.exe" set "MUMU=D:\Program Files\Netease\MuMuPlayer-12.0"
if defined MUMU echo [*] 已定位 MuMu 安装目录：%MUMU%
if not defined MUMU echo [*] 未找到 MuMu 安装目录，本次只处理 hosts

rem ---------- 菜单（支持命令行参数：1 屏蔽 / 0 还原） ----------
if /i "%~1"=="1" goto :BLOCK
if /i "%~1"=="0" goto :UNBLOCK
echo.
echo  ============================================
echo   MuMu 模拟器  自动更新屏蔽工具
echo  ============================================
echo    1  启用屏蔽 ^(阻止自动更新和更新提醒^)
echo    0  还原     ^(恢复官方更新能力^)
echo.
set "OP="
set /p "OP=请输入 1 或 0 后回车 [直接回车退出]："
if "%OP%"=="1" set "INTER=1"
if "%OP%"=="1" goto :BLOCK
if "%OP%"=="0" set "INTER=1"
if "%OP%"=="0" goto :UNBLOCK
exit /b

rem ====================================================
rem  提权
rem ====================================================
:ELEVATE
echo.
echo [*] 需要管理员权限，正在重新启动并申请提权...
set "SELF=%~f0"
setlocal EnableDelayedExpansion
rem 路径里若含单引号，PowerShell 单引号字符串会被截断，先转义（'' 表示一个 '）
set "ESC=!SELF:'=''!"
powershell -NoProfile -Command "Start-Process -FilePath '!ESC!' -Verb RunAs"
endlocal
exit /b

rem ====================================================
rem  屏蔽
rem ====================================================
:BLOCK
echo.
echo  [步骤 1/3] 修改 hosts 屏蔽 MuMu 更新服务器...
if not exist "%HOSTS%.mumu-backup" copy /y "%HOSTS%" "%HOSTS%.mumu-backup" >nul
call :ENSURE_HOST api.mumu.nie.netease.com
call :ENSURE_HOST api-pro.mumu.163.com
if not defined MUMU goto :BLOCK_HOSTS_ONLY

set "UPD_CFG=%MUMU%\configs\main\nx_updater_config.json"

echo  [步骤 2/3] 写入"永远跳过新版本"配置...
if exist "%UPD_CFG%" (
    if not exist "%UPD_CFG%.orig.bak" (
        copy /y "%UPD_CFG%" "%UPD_CFG%.orig.bak" >nul
        echo         已留底原始配置
    ) else (
        findstr /c:"99.99.99.99" "%UPD_CFG%.orig.bak" >nul 2>&1
        if not errorlevel 1 echo         [注意] 备份里已经是 99.99.99.99，说明它留底的是"已屏蔽"状态，以后点"还原"不会真正恢复更新
    )
    >"%UPD_CFG%" echo {"nxupdater": {"version": {"reminder": "99.99.99.99", "skip": "99.99.99.99"}}}
    echo         已写入 nx_updater_config.json ^(reminder/skip = 99.99.99.99^)
) else (
    echo         配置目录不存在，跳过 ^(路径: %UPD_CFG%^)
)

echo  [步骤 3/3] 禁用更新程序 MuMuNxUpdater.exe...
if exist "%MUMU%\nx_main\MuMuNxUpdater.exe" (
    if exist "%MUMU%\nx_main\MuMuNxUpdater.exe.disabled" del /f /q "%MUMU%\nx_main\MuMuNxUpdater.exe.disabled" >nul 2>&1
    move /y "%MUMU%\nx_main\MuMuNxUpdater.exe" "%MUMU%\nx_main\MuMuNxUpdater.exe.disabled" >nul
    echo         更新程序已重命名为 .disabled
) else (
    echo         更新程序已不存在 ^(之前已禁用^)，无需处理
)

:BLOCK_HOSTS_ONLY
ipconfig /flushdns >nul 2>&1
echo.
echo  [完成] 已屏蔽 MuMu 自动更新。以后想恢复，再次运行本脚本选 0。
if defined INTER pause
exit /b

rem ====================================================
rem  还原
rem ====================================================
:UNBLOCK
echo.
echo  [步骤 1/3] 还原 hosts...
findstr /i /c:"%MARK%" "%HOSTS%" >nul 2>&1
if errorlevel 1 (
    echo         hosts 里没有 MuMu-Block 规则，跳过
) else (
    findstr /v /i /c:"%MARK%" "%HOSTS%" > "%HOSTS%.tmp"
    rem 过滤结果异常时绝不覆盖 hosts，宁可不动
    if not exist "%HOSTS%.tmp" (
        echo         [错误] 生成临时文件失败，未改动 hosts
    ) else (
        for %%A in ("%HOSTS%.tmp") do if %%~zA LSS 10 (
            echo         [错误] 过滤结果异常 ^(文件过小^)，未改动 hosts，请手动检查
            del /f /q "%HOSTS%.tmp" >nul 2>&1
        ) else (
            move /y "%HOSTS%.tmp" "%HOSTS%" >nul
            echo         hosts 中 MuMu-Block 屏蔽规则已移除
        )
    )
)
if not defined MUMU goto :UNBLOCK_HOSTS_ONLY

set "UPD_CFG=%MUMU%\configs\main\nx_updater_config.json"

echo  [步骤 2/3] 还原更新配置...
if exist "%UPD_CFG%.orig.bak" (
    del /f /q "%UPD_CFG%" >nul 2>&1
    move /y "%UPD_CFG%.orig.bak" "%UPD_CFG%" >nul
    echo         已还原 nx_updater_config.json
) else (
    echo         无备份配置，跳过
)

echo  [步骤 3/3] 恢复更新程序...
rem 必须先判断 exe 是否已存在：更新程序自己会把 exe 装回来，
rem 这时若无条件用几个月前的 .bak 覆盖，就是把它降级。
if exist "%MUMU%\nx_main\MuMuNxUpdater.exe" (
    echo         更新程序已存在，无需恢复
    if exist "%MUMU%\nx_main\MuMuNxUpdater.exe.disabled" echo         提示: 仍残留 MuMuNxUpdater.exe.disabled，可手动删除
) else if exist "%MUMU%\nx_main\MuMuNxUpdater.exe.disabled" (
    move /y "%MUMU%\nx_main\MuMuNxUpdater.exe.disabled" "%MUMU%\nx_main\MuMuNxUpdater.exe" >nul
    echo         更新程序已恢复 ^(来自 .disabled^)
) else if exist "%MUMU%\nx_main\MuMuNxUpdater.exe.bak" (
    move /y "%MUMU%\nx_main\MuMuNxUpdater.exe.bak" "%MUMU%\nx_main\MuMuNxUpdater.exe" >nul
    echo         已将 MuMuNxUpdater.exe.bak 恢复为 MuMuNxUpdater.exe
) else (
    echo         未发现被禁用的更新程序，跳过
)

:UNBLOCK_HOSTS_ONLY
ipconfig /flushdns >nul 2>&1
echo.
echo  [完成] MuMu 更新已恢复官方默认。
if defined INTER pause
exit /b

rem ====================================================
rem  子过程
rem ====================================================
:ENSURE_HOST
rem %1=要屏蔽的域名。只认带 MuMu-Block 标记的行：
rem 别的脚本可能用 0.0.0.0 屏蔽过同名域名，那不是本脚本的规则，不能当成已屏蔽。
findstr /i /c:"%~1 %MARK%" "%HOSTS%" >nul 2>&1
if errorlevel 1 (
    >>"%HOSTS%" echo 127.0.0.1 %~1 %MARK%
    echo         已屏蔽 %~1
) else (
    echo         %~1 已在屏蔽列表中
)
goto :eof
