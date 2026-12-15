# Start the AgentLab emulator (if it is not already running) and wait until THAT emulator has booted.
#   powershell -ExecutionPolicy Bypass -File scripts\start_emulator.ps1
param([string]$Avd = "AgentLab")
$sdk = "$env:LOCALAPPDATA\Android\Sdk"
$adb = "$sdk\platform-tools\adb.exe"

function Find-AvdSerial([string]$name) {
    $lines = & $adb devices | Select-Object -Skip 1 | Where-Object { $_ -match "^emulator-\d+\s+device" }
    foreach ($l in $lines) {
        $s = ($l -split "\s+")[0]
        $n = (& $adb -s $s emu avd name | Select-Object -First 1)
        if ($n -and $n.Trim() -eq $name) { return $s }
    }
    return $null
}

$serial = Find-AvdSerial $Avd
if (-not $serial) {
    Start-Process "$sdk\emulator\emulator.exe" -ArgumentList "-avd", $Avd, "-gpu", "host"
    $deadline = (Get-Date).AddMinutes(5)
    while (-not $serial -and (Get-Date) -lt $deadline) { Start-Sleep 3; $serial = Find-AvdSerial $Avd }
    if (-not $serial) { throw "Emulator '$Avd' did not come online within 5 minutes." }
}
do { Start-Sleep 2; $b = (& $adb -s $serial shell getprop sys.boot_completed 2>$null) } until ($b -match "1")
Write-Host "$Avd is $serial and has booted." -ForegroundColor Green
& $adb devices
