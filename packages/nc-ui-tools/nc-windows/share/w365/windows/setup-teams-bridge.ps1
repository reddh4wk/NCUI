param([switch]$Uninstall)

$ErrorActionPreference = 'Stop'
$InstallDir = Join-Path $env:LOCALAPPDATA 'w365-bridge'
$RegPath = 'HKCU:\Software\Classes\msteams'

if ($Uninstall) {
    if (Test-Path $RegPath) { Remove-Item -Path $RegPath -Recurse -Force }
    if (Test-Path $InstallDir) { Remove-Item -Path $InstallDir -Recurse -Force }
    Write-Host 'Removed w365 Teams link-bridge (HKCU msteams handler).'
    exit 0
}

New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
$SenderScript = Join-Path $InstallDir 'send-to-linux.ps1'

@'
param([string]$Url)

$Bridge = '\\tsclient\bridge'
if (-not (Test-Path $Bridge)) {
    Add-Type -AssemblyName PresentationFramework -ErrorAction SilentlyContinue
    [System.Windows.MessageBox]::Show(
        "Linux bridge folder (\\tsclient\bridge) is not connected. Start Windows 365 via w365 on Linux.",
        "w365 Teams Bridge"
    ) | Out-Null
    exit 1
}

$Id = [guid]::NewGuid().ToString('N')
$Tmp = Join-Path $Bridge ".call_$Id.tmp"
$Dst = Join-Path $Bridge "call_$Id.url"
[System.IO.File]::WriteAllText($Tmp, $Url, [System.Text.UTF8Encoding]::new($false))
Move-Item -Path $Tmp -Destination $Dst -Force
'@ | Set-Content -Path $SenderScript -Encoding UTF8

New-Item -Path "$RegPath\shell\open\command" -Force | Out-Null
Set-ItemProperty -Path $RegPath -Name '(Default)' -Value 'URL:Microsoft Teams (Linux Bridge)'
New-ItemProperty -Path $RegPath -Name 'URL Protocol' -Value '' -PropertyType String -Force | Out-Null
$Cmd = "powershell.exe -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$SenderScript`" `"%1`""
Set-ItemProperty -Path "$RegPath\shell\open\command" -Name '(Default)' -Value $Cmd

Write-Host 'Installed w365 Teams link-bridge! Any msteams:// call link will open in your Linux Brave Teams app.'
