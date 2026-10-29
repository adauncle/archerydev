@echo off
chcp 65001 >nul
title RaccoonX Web (134 dev) - 一键打开
setlocal enabledelayedexpansion

rem ============================================================
rem  RaccoonX Web 一键打开 (134 dev)
rem
rem  原理: 5003 在 134 上是 0.0.0.0 监听, 且被 iptables 挡了
rem        (-A INPUT ! -i lo -p tcp --dport 5003 -j DROP).
rem        所以外部浏览器直连不通, 也不去放开防火墙 (RaccoonX 的
rem        /api/* 大面积无鉴权, 不能对外暴露).
rem        这里用 SSH 本地端口转发: 本机 127.0.0.1:5003 -> 134 的
rem        5003, 连接从服务器内部走回环, 防火墙零改动.
rem
rem  隧道跑在【后台独立进程】, 关掉本窗口也不受影响.
rem  看完之后双击 raccoonx_web_stop.bat 断开隧道.
rem ============================================================

set HOST=172.20.2.134
set LPORT=5003
set RPORT=5003
set URL=http://127.0.0.1:%LPORT%/um/login
set LOG=%TEMP%\raccoonx_tunnel.log
set PIDFILE=%TEMP%\raccoonx_tunnel.pid

echo.
echo  ============================================================
echo    RaccoonX Web  -  134 dev
echo  ============================================================
echo.

rem ---------- 1) 取 admin 口令 (服务器实时读, 不落盘到本机) ----------
echo  [1/4] 读取 admin 口令 ...
set RXPWD=
for /f "usebackq delims=" %%p in (`ssh -o"StrictHostKeyChecking=no" -o"ConnectTimeout=15" root@%HOST% cat /root/raccoonx_admin_pwd.txt`) do set "RXPWD=%%p"

if not defined RXPWD (
    echo.
    echo  [x] 取口令失败. 请确认这台电脑能 SSH 到 %HOST%.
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

rem ---------- 2) 幂等: 隧道是否已经在跑 ----------
echo  [2/4] 检查隧道状态 ...
set CODE=
for /f "usebackq delims=" %%c in (`curl -s -o NUL -w "%%{http_code}" --max-time 6 %URL%`) do set "CODE=%%c"

if "!CODE!"=="200" (
    echo       隧道已在运行, 直接打开浏览器.
    goto TUNNEL_OK
)

echo       隧道未建立, 正在后台启动 ...
if exist "%LOG%" del "%LOG%" >nul 2>nul
powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Start-Process -FilePath ssh -ArgumentList '-o','StrictHostKeyChecking=no','-o','ExitOnForwardFailure=yes','-o','ServerAliveInterval=30','-o','ServerAliveCountMax=3','-L','5003:127.0.0.1:5003','-N','root@172.20.2.134' -WindowStyle Hidden -PassThru -RedirectStandardError '%LOG%' -RedirectStandardOutput '%LOG%.out'; $p.Id | Out-File -Encoding ascii '%PIDFILE%'" >nul 2>nul

rem ---------- 3) 自检: 等端口真的通了再开浏览器 ----------
echo       等待隧道就绪 ...
set TRIES=0
:WAIT_LOOP
set /a TRIES+=1
set CODE=
for /f "usebackq delims=" %%c in (`curl -s -o NUL -w "%%{http_code}" --max-time 6 %URL%`) do set "CODE=%%c"
if "!CODE!"=="200" goto TUNNEL_OK
if !TRIES! GEQ 15 goto TUNNEL_FAIL
ping -n 2 127.0.0.1 >nul
goto WAIT_LOOP

:TUNNEL_FAIL
echo.
echo  [x] 隧道建立失败 (等了 15 次).
if exist "%LOG%" (
    echo      ---- ssh 错误输出 ----
    type "%LOG%"
    echo      ----------------------
)
echo.
pause
exit /b 1

:TUNNEL_OK
echo       隧道就绪 (HTTP !CODE!).
echo.

rem ---------- 4) 开浏览器 ----------
echo  [3/4] 打开浏览器 ...
start "" "%URL%"

echo  [4/4] 完成.
echo.
echo      -> 浏览器已打开, 用上面显示的 admin 账号登录
echo      -> 隧道在后台跑着, 关掉本窗口也不影响
echo      -> 看完了双击 raccoonx_web_stop.bat 断开隧道
echo.
pause
endlocal
