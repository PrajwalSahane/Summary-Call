# Build PVS Tally Bridge Windows tray app + optional Inno Setup installer.
# Usage:
#   .\build.ps1              # exe only
#   .\build.ps1 -Installer   # exe + setup if ISCC is on PATH

param(
    [switch]$Installer,
    [switch]$SkipPip
)

$ErrorActionPreference = "Stop"
$Root = $PSScriptRoot
Set-Location $Root

# The build uses its own environment, never the application's or system Python.
$Python = Join-Path $Root ".venv-build\Scripts\python.exe"
if (-not $SkipPip) {
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { throw "Install uv 0.12.5 before building." }
    & uv venv --python 3.13.15 --allow-existing .venv-build
    if ($LASTEXITCODE -ne 0) { throw "Build environment creation failed" }
    & uv pip sync --python $Python --require-hashes requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "Locked dependency installation failed" }
}
if (-not (Test-Path $Python)) { throw "Run build.ps1 without -SkipPip once to create the build environment" }

Write-Host "Generating icon..."
& $Python .\scripts\generate_icon.py
if ($LASTEXITCODE -ne 0) { throw "Icon generation failed" }

Write-Host "Running PyInstaller..."
& $Python -m PyInstaller --noconfirm .\build.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }

$DistExe = Join-Path $Root "dist\PVS-Tally-Bridge\PVS-Tally-Bridge.exe"
if (-not (Test-Path $DistExe)) {
    throw "Build failed: $DistExe not found"
}
Write-Host "Built: $DistExe"

if ($Installer) {
    $Iscc = Get-Command iscc -ErrorAction SilentlyContinue
    if (-not $Iscc) {
        $DefaultIscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
        if (Test-Path $DefaultIscc) { $Iscc = @{ Source = $DefaultIscc } }
    }
    if (-not $Iscc) {
        Write-Warning "Inno Setup (iscc) not found. Install from https://jrsoftware.org/isinfo.php"
        Write-Warning "Skipping installer. Re-run: .\build.ps1 -Installer"
    }
    else {
        Write-Host "Building installer with Inno Setup..."
        & $Iscc.Source .\installer\PVS-Tally-Bridge.iss
        if ($LASTEXITCODE -ne 0) { throw "Installer generation failed" }
        $Setup = Join-Path $Root "dist\installer\PVS-Tally-Bridge-Setup.exe"
        if (Test-Path $Setup) {
            Write-Host "Built installer: $Setup"
        }
    }
}

Write-Host "Done."
