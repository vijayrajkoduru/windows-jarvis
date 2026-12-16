<#
.SYNOPSIS
  Install the built JARVIS MSI, check what a user sees, then remove it.

.DESCRIPTION
  For a throwaway Windows machine (the msi CI job), run as administrator. It
  installs the MSI silently and checks:
  - Apps and features lists JARVIS (an uninstall entry named JARVIS, with
    its version, its icon and the uninstall command);
  - the Start menu entry "JARVIS" points at the tray app in the install folder;
  - the installed files are there, and the installed brain imports, with the
    parts of pywin32 that mcp uses;
  - removing it takes away the entry, the Start menu entry and the folder, and
    this user's "Start when I sign in" value (set here as the tray app sets it).
  Both msiexec logs are written next to the MSI.

.EXAMPLE
  pwsh clients/windows/packaging/check-msi.ps1 -Msi clients/windows/packaging/out/JARVIS-0.2.0-x64.msi
#>
param(
  [Parameter(Mandatory = $true)] [string] $Msi,
  # Default: the version in the file name build-msi.ps1 gives it.
  [string] $Version = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$Msi = (Resolve-Path -LiteralPath $Msi).Path
if (-not $Version) {
  if ((Split-Path -Leaf $Msi) -notmatch '^JARVIS-(\d+\.\d+\.\d+)-x64\.msi$') { throw "pass -Version: no version in the file name $Msi" }
  $Version = $Matches[1]
}
$Logs = Split-Path -Parent $Msi
# The folder keeps Freefall's name (see Freefall.wxs).
$InstallDir = Join-Path $env:ProgramFiles "Freefall"
$Shortcut = Join-Path $env:ProgramData "Microsoft\Windows\Start Menu\Programs\JARVIS.lnk"
$RunKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$UninstallKeys = @(
  "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
  "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
)

function Get-AppsEntry {
  @(Get-ItemProperty -Path $UninstallKeys -ErrorAction SilentlyContinue |
    Where-Object { $_.PSObject.Properties["DisplayName"] -and $_.DisplayName -ceq "JARVIS" })
}

function Invoke-Msiexec([string[]] $Arguments) {
  $p = Start-Process -FilePath "msiexec.exe" -ArgumentList $Arguments -Wait -PassThru
  # 3010: done, a restart is needed to finish; 1641: done, a restart was started.
  if ($p.ExitCode -notin @(0, 3010, 1641)) { throw "msiexec $($Arguments -join ' ') exited with $($p.ExitCode)" }
}

if (Get-AppsEntry) { throw "JARVIS is already installed on this machine; this check needs a clean one" }
if (Get-ItemProperty -Path $RunKey -Name Freefall -ErrorAction SilentlyContinue) { throw "this user already has a Freefall sign-in entry; this check needs a clean machine" }

Write-Host "install"
Invoke-Msiexec @("/i", "`"$Msi`"", "/qn", "/norestart", "/l*v", "`"$(Join-Path $Logs 'install.log')`"")

$Entry = @(Get-AppsEntry)
if ($Entry.Count -ne 1) { throw "Apps and features: expected one JARVIS entry, found $($Entry.Count)" }
$Entry = $Entry[0]
if ($Entry.DisplayVersion -ne $Version) { throw "Apps and features: version $($Entry.DisplayVersion), expected $Version" }
if ($Entry.Publisher -ne "JARVIS") { throw "Apps and features: publisher '$($Entry.Publisher)'" }
# Windows Installer keeps ARPPRODUCTICON with the product, not in the uninstall entry.
$Product = @(Get-ItemProperty -Path "HKLM:\SOFTWARE\Classes\Installer\Products\*" -ErrorAction SilentlyContinue |
    Where-Object { $_.PSObject.Properties["ProductName"] -and $_.ProductName -ceq "JARVIS" })
if ($Product.Count -ne 1 -or -not ($Product[0].PSObject.Properties["ProductIcon"] -and $Product[0].ProductIcon -match "JarvisIcon\.ico")) { throw "Apps and features: no JARVIS icon" }
if (-not ($Entry.UninstallString -match "MsiExec\.exe")) { throw "Apps and features: no uninstall command ($($Entry.UninstallString))" }
Write-Host "Apps and features: $($Entry.DisplayName) $($Entry.DisplayVersion)"

foreach ($f in @("freefall.cmd", "freefall-brain.cmd", "bin\freefall-app.exe", "bin\freefall-windows.exe", "brain\python\python.exe", "LICENSE.txt")) {
  if (-not (Test-Path -LiteralPath (Join-Path $InstallDir $f))) { throw "missing after install: $f" }
}
# The launchers keep CRLF line ends (cmd can miss a goto label in LF-only files).
$Launcher = [IO.File]::ReadAllText((Join-Path $InstallDir "freefall.cmd"))
if ($Launcher -match "[^\r]`n") { throw "freefall.cmd was installed with LF-only line ends" }

if (-not (Test-Path -LiteralPath $Shortcut)) { throw "no Start menu entry at $Shortcut" }
$Link = (New-Object -ComObject WScript.Shell).CreateShortcut($Shortcut)
$Want = Join-Path $InstallDir "bin\freefall-app.exe"
if ($Link.TargetPath -ne $Want) { throw "the Start menu entry points at '$($Link.TargetPath)', expected '$Want'" }
if (-not ($Link.IconLocation -match "JarvisIcon\.ico")) { throw "the Start menu entry has no JARVIS icon ($($Link.IconLocation))" }
Write-Host "Start menu: JARVIS -> $($Link.TargetPath)"

$Python = Join-Path $InstallDir "brain\python\python.exe"
& $Python -I -B -c "import freefall.cli, pywintypes, win32api, win32con, win32job, mcp.os.win32.utilities; print('installed brain imports')"
if ($LASTEXITCODE -ne 0) { throw "the installed brain does not import" }

# "Start when I sign in", as the tray app writes it (win\startup.rs).
$App = Join-Path $InstallDir "bin\freefall-app.exe"
New-ItemProperty -Path $RunKey -Name Freefall -PropertyType String -Value "`"$App`" --at-sign-in" -Force | Out-Null

Write-Host "uninstall"
Invoke-Msiexec @("/x", "`"$Msi`"", "/qn", "/norestart", "/l*v", "`"$(Join-Path $Logs 'uninstall.log')`"")
if (Get-AppsEntry) { throw "Apps and features still lists JARVIS after uninstall" }
if (Test-Path -LiteralPath $Shortcut) { throw "the Start menu entry is still there after uninstall" }
if (Test-Path -LiteralPath $InstallDir) { throw "$InstallDir is still there after uninstall" }
if (Get-ItemProperty -Path $RunKey -Name Freefall -ErrorAction SilentlyContinue) { throw "the sign-in entry is still there after uninstall" }
Write-Host "install check: PASS"
