"""What a Windows user sees after installing the MSI (public #920, #925).

The v0.2.0 MSI had no setup screens and no Start menu entry: it copied files
to Program Files and added bin\\ to PATH, so to a new user it looked like
nothing happened. The installer now shows the license, its progress and a
last page that names the install folder and offers to start Freefall; the
Start menu entry starts the tray app (freefall-app), and freefall.cmd stays
for a terminal; Apps and features lists Freefall, and removing it also
removes the remover's "Start when I sign in" entry. The CI and release msi
jobs install the built MSI, check all of that and remove it (check-msi.ps1).
These tests read the files; the MSI is built and installed on Windows in CI.
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "clients/windows/packaging"
WXS_TEXT = (PKG / "Freefall.wxs").read_text(encoding="utf-8")
SCRIPT = (PKG / "build-msi.ps1").read_text(encoding="utf-8")
START = (PKG / "freefall.cmd").read_text(encoding="utf-8")
CHECK = (PKG / "check-msi.ps1").read_text(encoding="utf-8")
WORKFLOWS = {
    name: (ROOT / ".github/workflows" / name).read_text(encoding="utf-8") for name in ("ci.yml", "release.yml")
}
W = "{http://wixtoolset.org/schemas/v4/wxs}"
UI = "{http://wixtoolset.org/schemas/v4/wxs/ui}"


def wxs() -> ET.Element:
    return ET.fromstring(WXS_TEXT)


def test_the_package_keeps_its_identity():
    pkg = wxs().find(f"{W}Package")
    # The same upgrade code, so a new MSI upgrades the v0.2.0 one in place.
    assert pkg.get("UpgradeCode") == "8CE23E8A-4ACA-422D-93C7-FC73103F1D20"
    assert pkg.get("Scope") == "perMachine" and pkg.get("Name") == pkg.get("Manufacturer") == "JARVIS"
    # A rebuild of the same version replaces the installed one.
    assert pkg.find(f"{W}MajorUpgrade").get("AllowSameVersionUpgrades") == "yes"
    # Inside, Freefall's names stay: the folder (the sign-in entry points there).
    (folder,) = [d for d in pkg.iter(f"{W}Directory") if d.get("Id") == "INSTALLFOLDER"]
    assert folder.get("Name") == "Freefall"


def test_the_package_has_the_jarvis_icon():
    pkg = wxs().find(f"{W}Package")
    (icon,) = pkg.findall(f"{W}Icon")
    assert icon.get("Id") == "JarvisIcon.ico" and icon.get("SourceFile") == "$(var.Icon)"
    props = {p.get("Id"): p.get("Value") for p in pkg.findall(f"{W}Property")}
    assert props["ARPPRODUCTICON"] == "JarvisIcon.ico"
    build = (PKG / "build-msi.ps1").read_text(encoding="utf-8")
    assert '$Icon = Join-Path $Root "clients\\windows\\assets\\jarvis.ico"' in build and '-d "Icon=$Icon"' in build
    ico = (ROOT / "clients/windows/assets/jarvis.ico").read_bytes()
    assert ico[:4] == b"\x00\x00\x01\x00", "an .ico file"
    sizes = {ico[6 + 16 * n] or 256 for n in range(int.from_bytes(ico[4:6], "little"))}
    assert {16, 24, 32, 48, 256} <= sizes


def test_the_start_menu_entry_starts_the_tray_app():
    pkg = wxs().find(f"{W}Package")
    menu = [d for d in pkg.findall(f"{W}StandardDirectory") if d.get("Id") == "ProgramMenuFolder"]
    assert len(menu) == 1
    (comp,) = menu[0].findall(f"{W}Component")
    (link,) = comp.findall(f"{W}Shortcut")
    assert link.get("Name") == "JARVIS" and link.get("Target") == "[INSTALLFOLDER]bin\\freefall-app.exe"
    assert link.get("Icon") == "JarvisIcon.ico"
    assert link.get("WorkingDirectory") == "INSTALLFOLDER"
    key = comp.find(f"{W}RegistryValue")
    assert key.get("KeyPath") == "yes" and key.get("Root") == "HKCU"  # ICE43
    feature = pkg.find(f"{W}Feature")
    assert comp.get("Id") in {r.get("Id") for r in feature.findall(f"{W}ComponentRef")}


def test_the_installer_has_pages_and_says_where_freefall_went():
    pkg = wxs().find(f"{W}Package")
    assert pkg.find(f"{UI}WixUI").get("Id") == "WixUI_Minimal"
    rtf = [v for v in pkg.findall(f"{W}WixVariable") if v.get("Id") == "WixUILicenseRtf"]
    assert rtf and rtf[0].get("Value") == "$(var.LicenseRtf)"
    (last,) = [p for p in pkg.findall(f"{W}SetProperty") if p.get("Id") == "WIXUI_EXITDIALOGOPTIONALTEXT"]
    # Set at run time in the UI sequence, so [INSTALLFOLDER] is the real folder.
    assert last.get("Sequence") == "ui" and last.get("After") == "CostFinalize"
    assert "[INSTALLFOLDER]" in last.get("Value") and "Start menu" in last.get("Value")
    assert len(last.get("Value")) <= 120, "the last page has room for about three short lines"


def test_the_last_page_offers_to_start_freefall_as_the_user():
    pkg = wxs().find(f"{W}Package")
    props = {p.get("Id"): p.get("Value") for p in pkg.findall(f"{W}Property")}
    assert props["WIXUI_EXITDIALOGOPTIONALCHECKBOX"] == "1", "ticked"
    assert props["WIXUI_EXITDIALOGOPTIONALCHECKBOXTEXT"] == "Start JARVIS now"
    (target,) = [p for p in pkg.findall(f"{W}SetProperty") if p.get("Id") == "WixShellExecTarget"]
    assert target.get("Value") == "[INSTALLFOLDER]bin\\freefall-app.exe" and target.get("Sequence") == "ui"
    (start,) = [a for a in pkg.findall(f"{W}CustomAction") if a.get("Id") == "StartFreefall"]
    assert start.get("DllEntry") == "WixShellExec" and start.get("Impersonate") == "yes"
    assert start.get("BinaryRef") == "Wix4UtilCA_$(sys.BUILDARCHSHORT)"
    (publish,) = pkg.find(f"{W}UI").findall(f"{W}Publish")
    assert (publish.get("Dialog"), publish.get("Control"), publish.get("Value")) == (
        "ExitDialog",
        "Finish",
        "StartFreefall",
    )
    assert publish.get("Condition") == "WIXUI_EXITDIALOGOPTIONALCHECKBOX = 1 AND NOT Installed"


def test_removing_freefall_forgets_the_sign_in_entry_and_an_upgrade_keeps_it():
    pkg = wxs().find(f"{W}Package")
    (forget,) = [a for a in pkg.findall(f"{W}CustomAction") if a.get("Id") == "ForgetSignIn"]
    assert forget.get("ExeCommand") == '"[INSTALLFOLDER]bin\\freefall-app.exe" --forget-sign-in'
    # As the user who removes it (their HKCU), before the files go; a failure
    # does not stop the removal.
    assert (forget.get("Execute"), forget.get("Impersonate"), forget.get("Return")) == ("deferred", "yes", "ignore")
    (custom,) = pkg.find(f"{W}InstallExecuteSequence").findall(f"{W}Custom")
    assert custom.get("Action") == "ForgetSignIn" and custom.get("Before") == "RemoveFiles"
    assert custom.get("Condition") == 'REMOVE~="ALL" AND NOT UPGRADINGPRODUCTCODE'
    app = (ROOT / "clients/windows/src/win/app.rs").read_text(encoding="utf-8")
    assert 'any(|a| a == "--forget-sign-in")' in app and "startup::set(false)" in app


def test_apps_and_features_lists_it_with_links_and_no_modify():
    pkg = wxs().find(f"{W}Package")
    props = {p.get("Id"): p.get("Value") for p in pkg.findall(f"{W}Property")}
    assert props["ARPURLINFOABOUT"].startswith("https://github.com/")
    assert props["ARPHELPLINK"].startswith("https://github.com/")
    # No Modify button: WixUI_Minimal sets ARPNOMODIFY=1 (and so must not be
    # set here, see below); check-msi.ps1 sees the result on Windows.
    assert pkg.find(f"{UI}WixUI").get("Id") == "WixUI_Minimal"
    assert "ARPNOMODIFY" in WIXUI_MINIMAL_502["Property"]


# What <ui:WixUI Id="WixUI_Minimal"/> links in from the WiX 5.0.2 UI extension
# (wixtoolset/wix tag v5.0.2, src/ext/UI/wixlib: WixUI_Minimal.wxs, Common.wxs,
# Common_Platform.wxi for x64, and the dialogs they reference). A symbol defined
# both there and in Freefall.wxs fails the link: public msi job on 3008523,
# "WIX0091: Duplicate Property with identifier ARPNOMODIFY". Taken from the
# sources by following UIRef, DialogRef, Publish and Show references; update it
# when build-msi.ps1 moves to another WiX version.
WIXUI_MINIMAL_VERSION = "5.0.2"
WIXUI_MINIMAL_502 = {
    "Property": {
        "ARPNOMODIFY",
        "BURNMSIMODIFY",
        "BURNMSIREPAIR",
        "BURNMSIUNINSTALL",
        "DefaultUIFont",
        "ErrorDialog",
        "WixUIRMOption",
    },
    "Dialog": {
        "CancelDlg",
        "ErrorDlg",
        "ExitDialog",
        "FatalError",
        "FilesInUse",
        "MaintenanceTypeDlg",
        "MaintenanceWelcomeDlg",
        "MsiRMFilesInUse",
        "OutOfDiskDlg",
        "OutOfRbDiskDlg",
        "PrepareDlg",
        "ProgressDlg",
        "ResumeDlg",
        "UserExit",
        "VerifyReadyDlg",
        "WaitForCostingDlg",
        "WelcomeDlg",
        "WelcomeEulaDlg",
    },
    "TextStyle": {"WixUI_Font_Bigger", "WixUI_Font_Normal", "WixUI_Font_Title"},
    "Binary": {
        "WixUI_Bmp_Banner",
        "WixUI_Bmp_Dialog",
        "WixUI_Bmp_New",
        "WixUI_Bmp_Up",
        "WixUI_Ico_Exclam",
        "WixUI_Ico_Info",
        "WixUiCa_X64",
    },
    "CustomAction": {"WixUIPrintEula_X64"},
    "UI": {"WixUI_Common", "WixUI_Minimal", "WixUI_Minimal_X64"},
}


def test_freefall_wxs_defines_nothing_wixui_minimal_defines():
    assert f'[string] $WixVersion = "{WIXUI_MINIMAL_VERSION}"' in SCRIPT, "re-read the UI wixlib for the new WiX"
    ours = {kind: set() for kind in WIXUI_MINIMAL_502}
    for el in wxs().iter():
        kind = el.tag.removeprefix(W)
        if kind in ours and el.get("Id"):
            ours[kind].add(el.get("Id").split()[-1])
    # SetProperty is a custom action named Set<Id>; the property it sets is not defined.
    clashes = {kind: ours[kind] & WIXUI_MINIMAL_502[kind] for kind in ours}
    assert not any(clashes.values()), clashes
    assert ours["Property"] == {
        "ARPPRODUCTICON",
        "ARPURLINFOABOUT",
        "ARPHELPLINK",
        "WIXUI_EXITDIALOGOPTIONALCHECKBOX",
        "WIXUI_EXITDIALOGOPTIONALCHECKBOXTEXT",
    }, "the check sees our properties"


def test_the_build_pins_the_ui_and_util_extensions_and_passes_the_license():
    assert '$UiExt = "WixToolset.UI.wixext/$WixVersion"' in SCRIPT
    assert '$UtilExt = "WixToolset.Util.wixext/$WixVersion"' in SCRIPT
    assert "foreach ($Ext in @($UiExt, $UtilExt))" in SCRIPT and "& $Wix extension add $Ext" in SCRIPT
    assert "-ext $UiExt -ext $UtilExt" in SCRIPT
    assert '-d "LicenseRtf=$LicenseRtf"' in SCRIPT
    assert "{\\rtf1\\ansi" in SCRIPT and ".Replace('{', '\\{').Replace('}', '\\}')" in SCRIPT


def test_the_build_ships_the_two_programs_it_builds():
    # The tray app and the terminal client, both from this cargo build; cmd.exe
    # runs the launchers.
    assert "-p freefall-windows --bin freefall-windows --bin freefall-app" in SCRIPT
    assert 'foreach ($Exe in @("freefall-windows.exe", "freefall-app.exe"))' in SCRIPT
    copies = re.findall(r"Copy-Item [^\n]*", SCRIPT)
    assert [c for c in copies if ".exe" in c or "$Exe" in c] == [
        'Copy-Item -LiteralPath (Join-Path $Root "clients\\target\\release\\$Exe") -Destination (Join-Path $Stage "bin")'
    ]
    assert 'foreach ($Launcher in @("freefall.cmd", "freefall-brain.cmd"))' in SCRIPT
    assert '($Text -replace "`r?`n", "`r`n")' in SCRIPT, "launchers are written with CRLF"


def test_the_launcher_starts_the_brain_once_and_runs_tasks_in_dry_run():
    assert START.isascii()
    lines = [ln.strip() for ln in START.splitlines() if not ln.strip().lower().startswith(("rem", "echo"))]
    body = "\n".join(lines)
    # Start the brain only when no brain answers the connection check. The
    # check runs on fake backends: no input hooks, no screen frame, and no
    # sharing notice the user would never see (output goes to nul).
    assert '"%CLIENT%" --fake >nul 2>&1\nif not errorlevel 1 goto ready' in body
    assert '"%CLIENT%" --fake >nul 2>&1 && goto ready' in body
    probes = re.findall(r'"%CLIENT%"[^\n]*>nul', body)
    assert len(probes) == 2 and all("--fake" in p for p in probes), probes
    # Says plainly, before anything, that the Windows preview does not act yet.
    notice = START.index("It does not click or type yet.")
    assert notice < START.index('"%CLIENT%"') and "plans each task and shows what it would do" in START
    assert 'start "Freefall brain" /min "%HERE%freefall-brain.cmd"' in body
    # A typed task stays text: delayed expansion, quotes dropped, one argument.
    assert "setlocal EnableDelayedExpansion" in body and 'set "TASK=!TASK:"=!"' in body
    assert '"!CLIENT!" --text "!TASK!"' in body
    assert "--mode" not in body, "the Start menu entry runs in the client's default mode, dry-run"


def test_ci_and_release_install_check_and_remove_the_msi():
    for name, text in WORKFLOWS.items():
        job = re.search(r"(?ms)^  msi:\n(.*?)(?=^  [\w-]+:\n|\Z)", text).group(1)
        assert job.index("build-msi.ps1") < job.index("check-msi.ps1"), name
    for needle in (
        'DisplayName -ceq "JARVIS"',
        "Start Menu\\Programs\\JARVIS.lnk",
        'Join-Path $InstallDir "freefall.cmd"',
        'Join-Path $InstallDir "bin\\freefall-app.exe"',
        "the sign-in entry is still there after uninstall",
        "/qn",
        "/l*v",
        "-notin @(0, 3010, 1641)",
        "still lists JARVIS after uninstall",
        "is still there after uninstall",
        "import freefall.cli, pywintypes, win32api, win32con, win32job, mcp.os.win32.utilities",
    ):
        assert needle in CHECK, needle


def test_only_what_the_brain_runs_is_shipped():
    for name in ('"setuptools"', '"_distutils_hack"', '"distutils-precedence.pth"', '"pythonwin"', '"win32comext"'):
        assert name in SCRIPT, name
    assert '$Win32Keep = @("win32api.pyd", "win32job.pyd", "_win32sysloader.pyd")' in SCRIPT
    # The build proves the pruned pywin32 still loads what mcp imports.
    assert "import pywintypes, win32api, win32con, win32job, mcp.os.win32.utilities" in SCRIPT
    prune = SCRIPT.index("$Win32Keep")
    assert prune < SCRIPT.index("import pywintypes, win32api") and prune < SCRIPT.index("-m compileall")


def test_mcp_needs_no_more_of_pywin32_than_is_kept():
    import mcp

    utilities = Path(mcp.__file__).parent / "os" / "win32" / "utilities.py"
    imported = set(re.findall(r"^\s*import (\w+)", utilities.read_text(encoding="utf-8"), re.M))
    pywin32 = {m for m in imported if m.startswith(("win32", "pywin", "pythoncom"))}
    assert pywin32 == {"pywintypes", "win32api", "win32con", "win32job"}


def test_the_lock_tool_reads_and_writes_utf8():
    # The Windows build runs check-lock and check-report, where the default
    # encoding is the ANSI code page.
    tool = (ROOT / "scripts/dmg_brain.py").read_text(encoding="utf-8")
    calls = re.findall(r"\.(?:read|write)_text\((.*)", tool)
    assert len(calls) >= 8
    for call in calls:
        assert 'encoding="utf-8"' in call, call
