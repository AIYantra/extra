"""
Project Extra — Complete System Uninstaller & Purge Subsystem
Implements native OS confirmation modals (default NO), MCP server deregistration,
user PATH cleanup, and recursive self-deletion across Windows and macOS.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger("extra.uninstall")

# System-wide launcher symlinks Extra's installer may have created (patched in tests).
_SYSTEM_BIN_LINKS = (Path("/opt/homebrew/bin/extra"), Path("/usr/local/bin/extra"))

DISCLAIMER_TEXT = (
    "EXTRA UNINSTALLATION DISCLAIMER\n\n"
    "WARNING: This will permanently and completely remove Extra from your computer.\n\n"
    "The following components will be deleted:\n"
    " • Extra Runtime, CLI & Virtual Environment (~/.extra in your user folder)\n"
    " • Episodic Memory & Learned Quirks (local SQLite database)\n"
    " • All Task Blueprints, Checkpoints & Workspace Files\n"
    " • AI Agent Skills & Global Rules\n"
    " • MCP Server Registrations (Claude Desktop, Antigravity, Cursor, Windsurf)\n\n"
    "This action cannot be undone.\n\n"
    "Are you sure you want to completely uninstall Extra from this device?"
)


def prompt_gui_confirmation(
    title: str = "Extra Uninstallation — Confirmation Required",
    force_no_gui: bool = False,
) -> bool:
    """
    Displays a native OS modal dialog with the disclaimer.
    CRITICAL: The default selected button is strictly set to 'NO' / 'Cancel'
    so accidental Enter/Space keypresses will abort safely.

    Returns:
        True if and only if the user explicitly confirms uninstallation.
    """
    if force_no_gui:
        return prompt_cli_confirmation(title)

    system = platform.system()

    # 1. Windows: Win32 MessageBoxW with MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2
    if system == "Windows":
        try:
            import ctypes

            MB_YESNO = 0x00000004
            MB_ICONWARNING = 0x00000030
            MB_DEFBUTTON2 = 0x00000100  # Button 2 (NO) is selected by default!
            MB_SETFOREGROUND = 0x00010000  # Bring window to foreground
            MB_TOPMOST = 0x00040000  # Always on top

            flags = MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SETFOREGROUND | MB_TOPMOST
            result = ctypes.windll.user32.MessageBoxW(0, DISCLAIMER_TEXT, title, flags)
            IDYES = 6
            return result == IDYES
        except Exception as ex:
            logger.warning("Windows native MessageBox failed: %s, falling back to Tkinter/CLI", ex)

    # 2. macOS: AppleScript display alert with default button 'Cancel'
    elif system == "Darwin":
        try:
            escaped_text = DISCLAIMER_TEXT.replace('"', '\\"').replace("\n", "\\n")
            script = (
                f'display alert "{title}" message "{escaped_text}" '
                f'as critical buttons {{"Cancel", "Uninstall Extra"}} '
                f'default button "Cancel" cancel button "Cancel"'
            )
            res = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
            return "Uninstall Extra" in res.stdout
        except Exception as ex:
            logger.warning("macOS osascript alert failed: %s, falling back to Tkinter/CLI", ex)

    # 3. Fallback: Tkinter (if available) with default 'no'
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        res = messagebox.askyesno(
            title=title,
            message=DISCLAIMER_TEXT,
            default=messagebox.NO,
            icon=messagebox.WARNING,
        )
        root.destroy()
        return bool(res)
    except Exception:
        pass

    # 4. Final Fallback: Terminal CLI prompt with default No
    return prompt_cli_confirmation(title)


def prompt_cli_confirmation(title: str = "Extra Uninstallation") -> bool:
    """Interactive console prompt with default NO."""
    print("\n" + "=" * 70)
    print(f" {title.upper()}")
    print("=" * 70)
    print(DISCLAIMER_TEXT)
    print("=" * 70)
    try:
        ans = input("\nType 'YES' to permanently delete Extra [default: No]: ").strip()
        return ans.upper() == "YES"
    except (EOFError, KeyboardInterrupt):
        return False


def cleanup_claude_desktop(config_path: Optional[Path] = None) -> bool:
    """Removes 'extra' entry from Claude Desktop mcpServers config."""
    if config_path is None:
        if platform.system() == "Windows":
            appdata = os.environ.get("APPDATA", "")
            if not appdata:
                return False
            config_path = Path(appdata) / "Claude" / "claude_desktop_config.json"
        elif platform.system() == "Darwin":
            config_path = (
                Path.home() / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
            )
        else:
            return False

    if not config_path.exists():
        return False

    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
        if "mcpServers" in data and "extra" in data["mcpServers"]:
            del data["mcpServers"]["extra"]
            from extra.core.rule_block import atomic_write_text

            atomic_write_text(config_path, json.dumps(data, indent=2))
            logger.info("Removed Extra from Claude Desktop config at %s", config_path)
            return True
    except Exception as ex:
        logger.warning("Failed to clean Claude Desktop config: %s", ex)
    return False


def _strip_legacy_heading_block(gemini_md: Path) -> bool:
    """Removes a pre-marker, frontmatter-less protocol section ("## Extra <OS> Desktop Automation Protocol").

    The section ends at the next top-level or second-level heading that is not Extra's own, so user
    sections placed after it survive. A `.bak` copy is written first.
    """
    if not gemini_md.exists():
        return False
    content = gemini_md.read_text(encoding="utf-8")
    markers = (
        "## Extra Windows Desktop Automation Protocol",
        "## Extra macOS Desktop Automation Protocol",
        "## Extra Linux Desktop Automation Protocol",
    )
    if not any(m in content for m in markers):
        return False
    kept_lines = []
    skipping = False
    for line in content.splitlines():
        if any(m in line for m in markers):
            skipping = True
        elif (
            skipping and (line.startswith("# ") or line.startswith("## ")) and not line.startswith("## Extra")
        ):
            skipping = False
        if not skipping:
            kept_lines.append(line)
    from extra.core.rule_block import atomic_write_text

    atomic_write_text(gemini_md.with_name(gemini_md.name + ".bak"), content)
    atomic_write_text(gemini_md, "\n".join(kept_lines).rstrip("\n") + "\n")
    return True


def cleanup_antigravity() -> List[str]:
    """Removes Extra MCP registrations and rule files from Antigravity environment."""
    removed_items: List[str] = []

    # 1. agy mcp remove extra
    try:
        res = subprocess.run(["agy", "mcp", "remove", "extra"], capture_output=True, text=True)
        if res.returncode == 0:
            removed_items.append("Antigravity MCP server 'extra' deregistered")
    except Exception:
        pass

    user_home = Path.home()

    # 2. Global skill: ~/.gemini/config/skills/extra-automation
    skill_dir = user_home / ".gemini" / "config" / "skills" / "extra-automation"
    if skill_dir.exists():
        try:
            shutil.rmtree(skill_dir, ignore_errors=True)
            removed_items.append(f"Removed global skill {skill_dir}")
        except Exception:
            pass

    # 3. Global MCP instructions: ~/.gemini/antigravity-cli/mcp/extra
    mcp_extra_dir = user_home / ".gemini" / "antigravity-cli" / "mcp" / "extra"
    if mcp_extra_dir.exists():
        try:
            shutil.rmtree(mcp_extra_dir, ignore_errors=True)
            removed_items.append(f"Removed MCP instructions {mcp_extra_dir}")
        except Exception:
            pass

    # 4. Clean GEMINI.md: remove only Extra's marked block (legacy unmarked installs included)
    gemini_md = user_home / ".gemini" / "GEMINI.md"
    try:
        from extra.core.rule_block import remove_from_file

        if remove_from_file(gemini_md) or _strip_legacy_heading_block(gemini_md):
            removed_items.append("Cleaned Extra protocol from ~/.gemini/GEMINI.md")
    except Exception:
        pass

    # 5. User workspace rule: ~/.agents/rules/extra_automation.md
    user_rule = user_home / ".agents" / "rules" / "extra_automation.md"
    if user_rule.exists():
        try:
            user_rule.unlink(missing_ok=True)
            removed_items.append(f"Removed user rule {user_rule}")
        except Exception:
            pass

    # 6. Remove ~/.agents/rules and ~/.agents when Extra left them empty
    for empty_dir in (user_home / ".agents" / "rules", user_home / ".agents"):
        try:
            if empty_dir.is_dir() and not any(empty_dir.iterdir()):
                empty_dir.rmdir()
                removed_items.append(f"Removed empty directory {empty_dir}")
        except Exception:
            pass

    # 7. IDE-side copy of the MCP instructions
    ide_extra_dir = user_home / ".gemini" / "antigravity-ide" / "mcp" / "extra"
    if ide_extra_dir.exists():
        shutil.rmtree(ide_extra_dir, ignore_errors=True)
        removed_items.append(f"Removed MCP instructions {ide_extra_dir}")

    return removed_items


def _remove_mcp_entry(cfg_path: Path, label: str) -> Optional[str]:
    """Deletes mcpServers.extra from a JSON MCP config. Returns a status line when changed."""
    if not cfg_path.exists():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        servers = data.get("mcpServers") if isinstance(data, dict) else None
        if isinstance(servers, dict) and "extra" in servers:
            del servers["extra"]
            from extra.core.rule_block import atomic_write_text

            atomic_write_text(cfg_path, json.dumps(data, indent=2))
            return f"Cleaned Extra from {label} MCP config"
    except Exception:
        pass
    return None


def cleanup_ide_configs() -> List[str]:
    """Cleans Extra from Windsurf, Cursor, Roo Code / Cline and Claude Code MCP configurations."""
    cleaned: List[str] = []
    home = Path.home()
    system = platform.system()
    if system == "Darwin":
        app_data_root = home / "Library" / "Application Support"
    elif system == "Windows":
        app_data_root = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    else:
        app_data_root = home / ".config"
    code_storage = app_data_root / "Code" / "User" / "globalStorage"
    cursor_storage = app_data_root / "Cursor" / "User" / "globalStorage"
    targets = [
        ("Windsurf", home / ".codeium" / "windsurf" / "mcp_config.json"),
        ("Cursor", home / ".cursor" / "mcp.json"),
        ("Cursor", cursor_storage / "cursor.mcp" / "mcp.json"),
        ("Roo Code", code_storage / "rooveterinaryinc.roo-cline" / "settings" / "cline_mcp_settings.json"),
        ("Cline", code_storage / "saoudrizwan.claude-dev" / "settings" / "cline_mcp_settings.json"),
    ]
    for label, path in targets:
        msg = _remove_mcp_entry(path, label)
        if msg:
            cleaned.append(msg)

    # Claude Code CLI registration
    try:
        res = subprocess.run(["claude", "mcp", "remove", "extra"], capture_output=True, text=True, timeout=15)
        if res.returncode == 0:
            cleaned.append("Claude Code MCP server 'extra' deregistered")
    except Exception:
        pass
    return cleaned


def cleanup_cli_wrapper_and_caches() -> List[str]:
    """Removes the ~/.local/bin/extra launcher and the temp FastEmbed model cache (POSIX)."""
    cleaned: List[str] = []
    if platform.system() in ("Darwin", "Linux"):
        wrapper = Path.home() / ".local" / "bin" / "extra"
        try:
            if wrapper.is_symlink() or wrapper.is_file():
                wrapper.unlink()
                cleaned.append(f"Removed CLI launcher {wrapper}")
        except Exception:
            pass
    legacy_cache = Path(tempfile.gettempdir()) / "fastembed_cache"
    if legacy_cache.exists():
        shutil.rmtree(legacy_cache, ignore_errors=True)
        cleaned.append(f"Removed model cache {legacy_cache}")
    return cleaned


def cleanup_shortcuts() -> List[str]:
    """Removes Desktop and Start Menu shortcuts across platforms."""
    cleaned = []
    system = platform.system()
    if system == "Windows":
        user_prof = Path(os.environ.get("USERPROFILE", str(Path.home())))
        desktop_shortcut = user_prof / "Desktop" / "Extra.lnk"
        if desktop_shortcut.exists():
            try:
                desktop_shortcut.unlink()
                cleaned.append(f"Removed Desktop shortcut: {desktop_shortcut}")
            except Exception:
                pass
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            start_shortcut = Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Extra.lnk"
            if start_shortcut.exists():
                try:
                    start_shortcut.unlink()
                    cleaned.append(f"Removed Start Menu shortcut: {start_shortcut}")
                except Exception:
                    pass
    elif system == "Darwin":
        apps_extra = Path.home() / "Applications" / "Extra.app"
        if apps_extra.exists():
            try:
                shutil.rmtree(apps_extra, ignore_errors=True)
                cleaned.append(f"Removed macOS application: {apps_extra}")
            except Exception:
                pass
    elif system == "Linux":
        desktop_entry = Path.home() / ".local" / "share" / "applications" / "extra.desktop"
        if desktop_entry.exists():
            try:
                desktop_entry.unlink()
                cleaned.append(f"Removed Linux desktop entry: {desktop_entry}")
            except Exception:
                pass
    return cleaned


def remove_from_user_path() -> bool:
    """Removes ~/.extra/bin from user PATH variable."""
    system = platform.system()
    extra_bin_name = ".extra"

    if system == "Windows":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, r"Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE
            ) as key:
                try:
                    val, val_type = winreg.QueryValueEx(key, "Path")
                except FileNotFoundError:
                    return False

                parts = [p.strip() for p in val.split(";") if p.strip()]
                new_parts = [p for p in parts if extra_bin_name not in p.lower()]

                if len(parts) != len(new_parts):
                    new_val = ";".join(new_parts)
                    winreg.SetValueEx(key, "Path", 0, val_type, new_val)
                    # Broadcast environment change
                    try:
                        import ctypes

                        HWND_BROADCAST = 0xFFFF
                        WM_SETTINGCHANGE = 0x001A
                        SMTO_ABORTIFHUNG = 0x0002
                        ctypes.windll.user32.SendMessageTimeoutW(
                            HWND_BROADCAST,
                            WM_SETTINGCHANGE,
                            0,
                            "Environment",
                            SMTO_ABORTIFHUNG,
                            1000,
                            ctypes.byref(ctypes.c_ulong()),
                        )
                    except Exception:
                        pass
                    logger.info("Removed Extra from Windows User PATH")
                    return True
        except Exception as ex:
            logger.warning("Failed to clean Windows User PATH: %s", ex)
            return False

    elif system in ("Darwin", "Linux"):
        user_home = Path.home()
        modified = False
        for sh_rc in [user_home / ".zshrc", user_home / ".bashrc", user_home / ".bash_profile"]:
            if sh_rc.exists():
                try:
                    content = sh_rc.read_text(encoding="utf-8")
                    if ".extra/bin" in content or "# Extra CLI Path" in content:
                        new_lines = []
                        for line in content.splitlines():
                            # Drop only Extra's own marker comment and ~/.extra/bin entries.
                            # ~/.local/bin is shared with other tools and must stay on PATH.
                            if line.strip() == "# Extra CLI Path":
                                continue
                            if ".extra/bin" in line:
                                continue
                            new_lines.append(line)
                        from extra.core.rule_block import atomic_write_text

                        atomic_write_text(sh_rc, "\n".join(new_lines) + "\n")
                        modified = True
                except Exception:
                    pass
        for sys_bin in _SYSTEM_BIN_LINKS:
            try:
                if sys_bin.is_symlink():
                    target_str = str(sys_bin.resolve())
                    if ".local/bin/extra" in target_str or ".extra" in target_str:
                        sys_bin.unlink()
                        modified = True
            except Exception:
                pass
        return modified

    return False


def purge_extra_directory(extra_dir: Optional[Path] = None, delay_sec: int = 2) -> None:
    """
    Completely and permanently purges the .extra directory.
    Uses a detached process to allow the currently running Python interpreter to exit
    before removing locked binaries.
    """
    target = extra_dir or (Path.home() / ".extra")
    if not target.exists():
        return

    # 1. Delete immediately accessible subdirectories
    immediate_subdirs = [
        "workspace",
        "blueprints",
        "checkpoints",
        "memory",
        "skills",
        "archive_legacy_scratch",
        "extracted_deliverables",
    ]
    for sub in immediate_subdirs:
        sub_path = target / sub
        if sub_path.exists():
            try:
                shutil.rmtree(sub_path, ignore_errors=True)
            except Exception:
                pass

    # Delete non-locked loose files
    for item in target.glob("*"):
        if item.is_file() and not item.name.endswith(".exe"):
            try:
                item.unlink(missing_ok=True)
            except Exception:
                pass

    system = platform.system()

    # 2. Spawn detached cleanup script to remove venv and root directory after exit
    if system == "Windows":
        temp_dir = Path(tempfile.gettempdir())
        bat_script = temp_dir / f"extra_purge_{int(time.time())}.bat"
        script_content = f"""@echo off
timeout /t {delay_sec} /nobreak >nul
if exist "{target}" (
    rmdir /s /q "{target}" >nul 2>&1
)
del "%~f0" >nul 2>&1
"""
        bat_script.write_text(script_content, encoding="utf-8")
        try:
            DETACHED_PROCESS = 0x00000008
            CREATE_NEW_PROCESS_GROUP = 0x00000200
            subprocess.Popen(
                ["cmd.exe", "/c", str(bat_script)],
                creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
                close_fds=True,
            )
        except Exception as ex:
            logger.warning("Failed to spawn Windows detached purge script: %s", ex)

    elif system in ("Darwin", "Linux"):
        cmd = f"sleep {delay_sec} && rm -rf '{target}'"
        try:
            subprocess.Popen(["sh", "-c", cmd], start_new_session=True)
        except Exception as ex:
            logger.warning("Failed to spawn POSIX detached purge script: %s", ex)


def perform_uninstall(
    force: bool = False,
    dry_run: bool = False,
    extra_dir: Optional[Path] = None,
) -> int:
    """
    Main orchestrator for 'extra uninstall'.
    Presents the confirmation modal with default NO, cleans integrations, and purges all files.
    """
    print("\n" + "=" * 70)
    print(" EXTRA COMPLETE SYSTEM UNINSTALLATION")
    print("=" * 70)

    # 1. Dry run never prompts
    if dry_run:
        target_dir = extra_dir or (Path.home() / ".extra")
        print("\n[DRY RUN] The following actions would be performed:")
        print(f"  • Purge directory: {target_dir}")
        print(
            "  • Deregister from Claude Desktop, Claude Code, Antigravity, Cursor, Windsurf, Roo Code and Cline"
        )
        print("  • Remove Extra's block from ~/.gemini/GEMINI.md (your own content is kept)")
        print("  • Remove the ~/.local/bin/extra launcher and the temp model cache")
        print("  • Remove all learned skills, memory, and blueprints")
        print("\n[DRY RUN COMPLETE] No files were deleted.\n")
        return 0

    # 2. Confirmation Modal
    if not force:
        confirmed = prompt_gui_confirmation()
        if not confirmed:
            print("\n[CANCELLED] Uninstallation aborted by user. Extra remains installed.\n")
            return 0
    else:
        print("\n[--yes / force] Confirmation bypassed via command line flag.")

    target_dir = extra_dir or (Path.home() / ".extra")

    print("\nStarting uninstallation process...")

    # 2. Deregister from Claude Desktop
    claude_ok = cleanup_claude_desktop()
    if claude_ok:
        print("  [OK] Deregistered Extra from Claude Desktop")

    # 3. Deregister from Antigravity & clean rules
    agy_cleaned = cleanup_antigravity()
    for item in agy_cleaned:
        print(f"  [OK] {item}")

    # 4. Deregister from IDEs
    ide_cleaned = cleanup_ide_configs()
    for item in ide_cleaned:
        print(f"  [OK] {item}")

    # 5. Clean PATH
    path_cleaned = remove_from_user_path()
    if path_cleaned:
        print("  [OK] Removed Extra from user PATH environment variable")

    # 5b. Remove Desktop & Start Menu shortcuts
    shortcuts_cleaned = cleanup_shortcuts()
    for item in shortcuts_cleaned:
        print(f"  [OK] {item}")

    # 5c. Remove CLI launcher and temp caches
    for item in cleanup_cli_wrapper_and_caches():
        print(f"  [OK] {item}")

    # 6. Purge files & directory
    print(f"  [OK] Purging Extra installation directory: {target_dir}")
    purge_extra_directory(target_dir)

    print("\n" + "=" * 70)
    print(" [COMPLETE] EXTRA HAS BEEN COMPLETELY REMOVED FROM YOUR DEVICE.")
    print(" All background files, memory databases, and configs have been purged.")
    print("=" * 70 + "\n")
    return 0
