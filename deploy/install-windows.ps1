<#
.SYNOPSIS
    Sets up pidash as a native fullscreen dashboard on Windows (no browser required).

.DESCRIPTION
    1. Installs Pillow and tzdata (for IANA timezones in .ics calendar feeds).
    2. Creates %APPDATA%\pidash\config.toml from config.example.toml if missing.
    3. Optionally (-AutoStart) creates a borderless pythonw.exe Startup shortcut
       so pidash launches automatically when you sign into Windows.

.EXAMPLE
    .\deploy\install-windows.ps1
.EXAMPLE
    .\deploy\install-windows.ps1 -AutoStart
.EXAMPLE
    .\deploy\install-windows.ps1 -AutoStart -GridView
#>
[CmdletBinding()]
param(
    [switch]$AutoStart,
    [switch]$GridView,
    [switch]$Kiosk
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

# Locate Python 3.11+
$PyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $PyCmd) {
    $PyCmd = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $PyCmd) {
    Write-Error "Python 3.11+ was not found on PATH. Install it from https://www.python.org/downloads/ (check 'Add Python to PATH')."
    exit 1
}

$PythonExe = $PyCmd.Source
Write-Host "Using Python: $PythonExe" -ForegroundColor Cyan

# Verify version >= 3.11 and tkinter availability
& $PythonExe -c "import sys, tkinter; assert sys.version_info >= (3, 11), 'Python 3.11+ required'"
if ($LASTEXITCODE -ne 0) {
    Write-Error "Python 3.11+ with tkinter (included in standard python.org installers) is required."
    exit 1
}

Write-Host "Installing Pillow and tzdata..." -ForegroundColor Cyan
& $PythonExe -m pip install --upgrade pillow tzdata
if ($LASTEXITCODE -ne 0) {
    Write-Error "pip install failed."
    exit 1
}

# Create %APPDATA%\pidash\config.toml if missing
$ConfigDir = Join-Path $env:APPDATA "pidash"
$ConfigPath = Join-Path $ConfigDir "config.toml"
if (-not (Test-Path $ConfigPath)) {
    New-Item -ItemType Directory -Force -Path $ConfigDir | Out-Null
    Copy-Item (Join-Path $RepoRoot "config.example.toml") $ConfigPath
    if ($GridView) {
        $content = Get-Content $ConfigPath -Raw
        $content = $content -replace 'view = "agenda"', 'view = "grid"'
        # Write UTF-8 without BOM (Windows PowerShell 5.1 Set-Content -Encoding UTF8 adds a BOM)
        [System.IO.File]::WriteAllText($ConfigPath, $content, (New-Object System.Text.UTF8Encoding($false)))
    }
    Write-Host "Created config file: $ConfigPath" -ForegroundColor Green
} else {
    Write-Host "Keeping existing config file: $ConfigPath" -ForegroundColor Yellow
}

# Find pythonw.exe for silent (no-console) launch
$PythonDir = Split-Path -Parent (& $PythonExe -c "import sys; print(sys.executable)")
$PythonwExe = Join-Path $PythonDir "pythonw.exe"
if (-not (Test-Path $PythonwExe)) {
    $PythonwExe = $PythonExe
}

$LaunchArgs = "-m pidash --renderer window"
if ($GridView) { $LaunchArgs += " --calendar-view grid" }
if ($Kiosk) { $LaunchArgs += " --kiosk" }

if ($AutoStart) {
    $StartupDir = [Environment]::GetFolderPath("Startup")
    $ShortcutPath = Join-Path $StartupDir "pidash.lnk"
    $WshShell = New-Object -ComObject WScript.Shell
    $Shortcut = $WshShell.CreateShortcut($ShortcutPath)
    $Shortcut.TargetPath = $PythonwExe
    $Shortcut.Arguments = $LaunchArgs
    $Shortcut.WorkingDirectory = $RepoRoot
    $Shortcut.Description = "pidash Kitchen Wall Dashboard"
    $Shortcut.Save()
    Write-Host "Added Windows Startup shortcut: $ShortcutPath" -ForegroundColor Green
}

Write-Host ""
Write-Host "Setup complete!" -ForegroundColor Green
Write-Host "  1. Edit your config (weather & iCal URLs): notepad `"$ConfigPath`""
Write-Host "  2. Try demo mode (grid view)             : python -m pidash --demo --calendar-view grid"
Write-Host "  3. Run fullscreen with your config       : `"$PythonwExe`" $LaunchArgs"
Write-Host "  4. Controls: F11 fullscreen, v grid/agenda, t theme, l layout, a ambient, d dim, q/Esc exit"
