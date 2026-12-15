# One-time setup for PLAN Phases 1 and 3 (Windows). Safe to re-run.
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot

# ── Phase 1: SDK paths ───────────────────────────────────────────────
$sdk = "$env:LOCALAPPDATA\Android\Sdk"
if (-not (Test-Path "$sdk\platform-tools\adb.exe")) { throw "Android SDK platform-tools not found under $sdk. Install them in SDK Manager." }
[Environment]::SetEnvironmentVariable("ANDROID_HOME", $sdk, "User")
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
foreach ($p in @("$sdk\platform-tools", "$sdk\emulator")) {
    if ($userPath -notlike "*$p*") { $userPath = "$userPath;$p" }
}
[Environment]::SetEnvironmentVariable("Path", $userPath, "User")
$env:ANDROID_HOME = $sdk
$env:Path += ";$sdk\platform-tools;$sdk\emulator"
Write-Host "ANDROID_HOME and PATH set (new terminals pick them up)." -ForegroundColor Green

& emulator -accel-check

# ── Phase 1: AgentLab AVD (Play Store image, 4 GB RAM, host GPU) ──────
$avdRoot = "$env:USERPROFILE\.android\avd"
$img = Get-ChildItem "$sdk\system-images" -Directory | Sort-Object Name -Descending |
    ForEach-Object { Join-Path $_.FullName "google_apis_playstore\x86_64" } | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $img) { throw "No x86_64 Google Play system image installed. Install one in SDK Manager > SDK Platforms." }
$api = Split-Path (Split-Path (Split-Path $img -Parent) -Parent) -Leaf    # e.g. android-37.0
if (-not (Test-Path "$avdRoot\AgentLab.avd\config.ini")) {
    New-Item -ItemType Directory -Force "$avdRoot\AgentLab.avd" | Out-Null
    @"
avd.ini.encoding=UTF-8
path=$avdRoot\AgentLab.avd
path.rel=avd\AgentLab.avd
target=$api
"@ | Set-Content -Encoding ascii "$avdRoot\AgentLab.ini"
    @"
AvdId=AgentLab
avd.ini.displayname=AgentLab
avd.ini.encoding=UTF-8
PlayStore.enabled=true
abi.type=x86_64
hw.cpu.arch=x86_64
hw.cpu.ncore=4
hw.ramSize=4096
vm.heapSize=512
disk.dataPartition.size=8G
hw.device.manufacturer=Google
hw.device.name=pixel_8
hw.lcd.width=1080
hw.lcd.height=2400
hw.lcd.density=420
hw.gpu.enabled=yes
hw.gpu.mode=host
hw.keyboard=yes
hw.mainKeys=no
hw.accelerometer=yes
hw.gyroscope=yes
hw.gps=yes
hw.battery=yes
hw.audioInput=yes
hw.camera.back=virtualscene
hw.camera.front=emulated
hw.sensors.proximity=yes
hw.sensors.light=yes
hw.sensors.magnetic_field=yes
hw.sensors.orientation=yes
hw.sensors.pressure=yes
hw.initialOrientation=portrait
hw.sdCard=yes
sdcard.size=512M
fastboot.forceColdBoot=no
fastboot.forceFastBoot=yes
image.sysdir.1=system-images\$api\google_apis_playstore\x86_64\
tag.id=google_apis_playstore
tag.display=Google Play
target=$api
showDeviceFrame=no
"@ | Set-Content -Encoding ascii "$avdRoot\AgentLab.avd\config.ini"
    Write-Host "Created AVD 'AgentLab' ($api, Google Play, 4 GB)." -ForegroundColor Green
} else { Write-Host "AVD 'AgentLab' already exists." }

# ── Phase 3: Python env (Agent B) and Mobilerun CLI (Agent A) ─────────
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { winget install astral-sh.uv }
$env:UV_HTTP_TIMEOUT = "120"
Push-Location $Root
uv sync --python 3.12
if ($LASTEXITCODE -ne 0) { Pop-Location; throw "uv sync failed: re-run this script." }
Pop-Location
# Mobilerun 1.0 moved the LLM agent into the mobilerun-agents add-on (`mobilerun agent run`).
uv tool install --python 3.12 mobilerun --with mobilerun-agents
if ($LASTEXITCODE -ne 0) { throw "Mobilerun install failed (often a PyPI timeout): re-run this script." }
Write-Host "`nDone. Next: scripts\start_emulator.ps1, then see README.md." -ForegroundColor Green
