@echo off
chcp 65001 >nul
title 断开 RaccoonX 隧道 (134 dev)
setlocal enabledelayedexpansion

rem ============================================================
rem  断开 raccoonx_web_134.bat 建立的 SSH 隧道.
rem  两种断法都试:
rem    1) 按端口找进程 (权威, 一定能找对)
rem    2) 按 PID 文件 (兜底)
rem ============================================================

set PIDFILE=%TEMP%\raccoonx_tunnel.pid
set URL=http://127.0.0.1:5003/um/login

echo.
echo  ============================================================
echo    断开 RaccoonX 隧道
echo  ============================================================
echo.

set KILLED=0

rem ---------- 1) 按端口找 ssh 进程 ----------
for /f "usebackq delims=" %%p in (`powershell -NoProfile -Command "(Get-NetTCPConnection -LocalPort 5003 -State Listen -ErrorAction SilentlyContinue).OwningProcess | Sort-Object -Unique"`) do (
    echo   结束进程 %%p ...
    taskkill /PID %%p /F >nul 2>nul
    set KILLED=1
)

rem ---------- 2) PID 文件兜底 ----------
if exist "%PIDFILE%" (
    set /p SPID=<"%PIDFILE%"
    if defined SPID (
        echo   结束进程 !SPID! (pid 文件) ...
        taskkill /PID !SPID! /F >nul 2>nul
        set KILLED=1
    )
)

ping -n 2 127.0.0.1 >nul

rem ---------- 3) 确认 ----------
set CODE=
for /f "usebackq delims=" %%c in (`curl -s -o NUL -w "%%{http_code}" --max-time 5 %URL%`) do set "CODE=%%c"

if "!CODE!"=="" set CODE=000

if "!CODE!"=="000" (
    echo.
    echo   隧道已断开.
) else (
    echo.
    echo   [i] 端口还有响应 (HTTP !CODE!), 可能有别的程序在用 5003.
)

echo.
pause
endlocal
