$ErrorActionPreference = 'Continue'
$URL  = 'http://127.0.0.1:5003/um/login'

function Probe($u) {
    $c = curl.exe -s -o NUL -w "%{http_code}" --max-time 8 $u 2>$null
    if (-not $c) { return '000' }
    return $c
}
function Listening {
    if (Get-NetTCPConnection -LocalPort 5003 -State Listen -ErrorAction SilentlyContinue) { 'YES' } else { 'NO' }
}
function SshCount {
    $s = Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" -ErrorAction SilentlyContinue |
         Where-Object { $_.CommandLine -like '*5003:127.0.0.1:5003*' }
    return @($s).Count
}
function KillBatCmd {
    Get-CimInstance Win32_Process -Filter "Name='cmd.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*raccoonx_web*' } | ForEach-Object {
            Write-Output ("    kill cmd pid=" + $_.ProcessId)
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }
}

Write-Output "=== 0) initial ==="
Write-Output ("  listen=" + (Listening) + "  http=" + (Probe $URL) + "  ssh=" + (SshCount))

Write-Output "=== 1) start raccoonx_web_134.bat (background) ==="
$p = Start-Process -FilePath cmd.exe -ArgumentList '/c', 'raccoonx_web_134.bat' -WindowStyle Hidden -PassThru
Write-Output ("  cmd pid=" + $p.Id)
Start-Sleep -Seconds 22

Write-Output "=== 2) tunnel up? ==="
Write-Output ("  listen=" + (Listening) + "  http=" + (Probe $URL) + "  ssh=" + (SshCount))

Write-Output "=== 3) simulate user closing the bat window ==="
KillBatCmd
Start-Sleep -Seconds 4

Write-Output "=== 4) tunnel survives window close? (KEY ASSERT) ==="
$code = Probe $URL
Write-Output ("  listen=" + (Listening) + "  http=$code  ssh=" + (SshCount))
if ($code -eq '200') { Write-Output "  ==> PASS" } else { Write-Output "  ==> FAIL" }

Write-Output "=== 5) idempotent: double-click again ==="
$p2 = Start-Process -FilePath cmd.exe -ArgumentList '/c', 'raccoonx_web_134.bat' -WindowStyle Hidden -PassThru
Start-Sleep -Seconds 20
$code2 = Probe $URL
Write-Output ("  listen=" + (Listening) + "  http=$code2  ssh=" + (SshCount))
if ((SshCount) -eq 1) { Write-Output "  ==> PASS no duplicate tunnel" } else { Write-Output "  ==> FAIL duplicate ssh" }

Write-Output "=== 6) run raccoonx_web_stop.bat ==="
$stop = Start-Process -FilePath cmd.exe -ArgumentList '/c', 'raccoonx_web_stop.bat' -WindowStyle Hidden -PassThru
Start-Sleep -Seconds 14
KillBatCmd
Write-Output ("  listen=" + (Listening) + "  http=" + (Probe $URL) + "  ssh=" + (SshCount))
if ((SshCount) -eq 0) { Write-Output "  ==> PASS tunnel stopped" } else { Write-Output "  ==> FAIL ssh leftover" }

Write-Output "=== 7) cleanup ==="
Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" -ErrorAction SilentlyContinue | ForEach-Object {
    if ($_.CommandLine -like '*5003:127.0.0.1:5003*') {
        Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    }
}
Write-Output "  done"
