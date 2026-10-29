@echo off
chcp 65001 >nul
title RaccoonX Web (134 dev) - SSH 隧道   [关闭本窗口 = 断开]
setlocal enabledelayedexpansion

rem ============================================================
rem  RaccoonX Web 一键打开 (134 dev)
rem  作用: 本地 127.0.0.1:5003  ->  134 dev 的 5003 (RaccoonX)
rem  为什么用隧道: 5003 在服务器上是 0.0.0.0 监听, 且被 iptables
rem                 挡了 (只放行 lo), 外部浏览器直接访问不通.
rem                 隧道从服务器内部走回环, 不需要放开任何防火墙.
rem  关闭本窗口即断开隧道.
rem ============================================================

set HOST=172.20.2.134
set LPORT=5003
set RPORT=5003
set URL=http://127.0.0.1:%LPORT%/

echo.
echo  ============================================================
echo    RaccoonX Web  -  134 dev
echo  ============================================================
echo.

where ssh >nul 2>nul
if errorlevel 1 (
    echo  [x] 没找到 ssh 客户端, 无法建立隧道.
    echo      Windows 10/11 一般自带, 请在 "可选功能" 里开启 OpenSSH 客户端.
    echo.
    pause
    exit /b 1
)

echo  [1/3] 读取 admin 口令 ...
set RXPWD=
rem  注意: -o 的值必须带引号 (-o"Key=value"), 否则 for /f 会把 "=" 吃掉,
rem        ssh 会报 "no argument after keyword".
for /f "usebackq delims=" %%p in (`ssh -o"StrictHostKeyChecking=no" -o"ConnectTimeout=15" root@%HOST% cat /root/raccoonx_admin_pwd.txt`) do set "RXPWD=%%p"

if not defined RXPWD (
    echo.
    echo  [x] 取口令失败. 请先确认这台电脑能 SSH 到 %HOST%.
    echo.
    pause
    exit /b 1
)
echo.
echo      --------------------------------------------------
echo       浏览器地址 : %URL%
echo       用户名     : admin
echo       口令       : !RXPWD!
echo      --------------------------------------------------
echo.

echo  [2/3] 建立隧道, 并自动打开浏览器 ...
start "" /B powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 6; Start-Process '%URL%'"

echo  [3/3] 隧道已就绪, 本窗口保持打开即可.
echo.
echo      ->  浏览器会自己打开; 若没开, 手动访问 %URL%
echo      ->  用上面的 admin 账号登录
echo      ->  用完后直接关掉本窗口 = 断开隧道
echo.
echo  --------------------------------------------------------------
echo.

ssh -o StrictHostKeyChecking=no -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes -L %LPORT%:127.0.0.1:%RPORT% -N root@%HOST%

echo.
echo  隧道已断开.
pause
endlocal
