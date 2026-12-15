# Build tools\fastdump\fastdump.jar (the screen reader used by agents/ui_guard.py). Re-run after editing FastDump.java.
#   powershell -ExecutionPolicy Bypass -File scripts\build_fastdump.ps1
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$sdk = "$env:LOCALAPPDATA\Android\Sdk"
$javac = "C:\Program Files\Android\Android Studio\jbr\bin\javac.exe"
if (-not (Test-Path $javac)) { $javac = "javac" }
$platform = Get-ChildItem "$sdk\platforms" -Directory | Sort-Object Name -Descending | Select-Object -First 1
$androidJar = Join-Path $platform.FullName "android.jar"
$d8 = Get-ChildItem "$sdk\build-tools" -Directory | Sort-Object Name -Descending |
    ForEach-Object { Join-Path $_.FullName "d8.bat" } | Where-Object { Test-Path $_ } | Select-Object -First 1

$src = "$Root\tools\fastdump"
$cls = "$src\classes"
Remove-Item -Recurse -Force $cls -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force $cls | Out-Null
& $javac -source 11 -target 11 -Xlint:-options -cp $androidJar -d $cls "$src\FastDump.java"
if ($LASTEXITCODE -ne 0) { throw "javac failed" }
& $d8 --min-api 30 --lib $androidJar --output "$src\fastdump.jar" (Get-ChildItem -Recurse "$cls\*.class").FullName
if ($LASTEXITCODE -ne 0) { throw "d8 failed" }
Remove-Item -Recurse -Force $cls
Write-Host "Built $src\fastdump.jar" -ForegroundColor Green
