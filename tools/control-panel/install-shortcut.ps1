# Creates (or updates) "DS Agents Control.lnk" on the owner's desktop: a frameless Edge app window on the panel.
# The shortcut carries the panel's write token in the URL fragment (http://127.0.0.1:8790/#t=<token>); the UI moves it to
# sessionStorage and strips it from the address bar. The token lives in app\var\panel\panel.token (created by the panel on its
# first start); re-run this script after deleting that file. Idempotent. Usage: powershell -File install-shortcut.ps1
$ErrorActionPreference = 'Stop'

$candidates = @(
    (Join-Path ${env:ProgramFiles(x86)} 'Microsoft\Edge\Application\msedge.exe'),
    (Join-Path $env:ProgramFiles 'Microsoft\Edge\Application\msedge.exe')
)
$edge = $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $edge) { throw "msedge.exe not found under: $($candidates -join ', ')" }

$tokenFile = Join-Path $PSScriptRoot '..\..\var\panel\panel.token'
if (-not (Test-Path $tokenFile)) { throw "Panel token not found at $tokenFile. Start the panel once (docker compose -p dsa-panel ... up -d), then re-run this script." }
$token = (Get-Content -Raw $tokenFile).Trim()
if ($token -notmatch '^[0-9a-f]{64}$') { throw "Panel token file $tokenFile is malformed." }

$desktop = [Environment]::GetFolderPath('Desktop')
$lnk = Join-Path $desktop 'DS Agents Control.lnk'

$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = $edge
$s.Arguments = "--app=http://127.0.0.1:8790/#t=$token --window-size=1440,900"
$s.WorkingDirectory = Split-Path $edge
$s.IconLocation = "$edge,0"
$s.Description = 'DS Agents operator control panel (docker compose -p dsa-panel)'
$s.Save()

Write-Output $lnk
