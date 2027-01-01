"""Update this Tofu folder from a downloaded zip, build it and install it.

update.bat runs this. One step instead of three (unzip, build_installer.bat, run the
installer):

1. finds the newest TofuServerManager*.zip next to update.bat or in Downloads
   (or takes the zip given on the command line / dropped onto update.bat),
2. copies its files into this folder - never over your own data (servers.json,
   settings.json, backups, logs, anything build_installer.bat made),
3. runs build_installer.bat,
4. runs the installer it made. Installing while Tofu runs is fine: the Watchdog moves
   to the new version by itself when nobody is playing.

With no zip to be found it builds and installs what is in this folder already.
Uses only what comes with Python.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable, List, Optional, Tuple

ZIP_PATTERN = "TofuServerManager*.zip"
# what makes a zip a Tofu update
MUST_HAVE = ("app.py", "tofusm_agent.py", "core/version.py", "build_installer.bat")
# the owner's own files and folders: never written, whatever a zip holds
KEEP_FILES = {"discord_config.json", "settings.json", "servers.json", "servers_activity.json",
              "servers_installs.json", "servers_boot.json", "deploy_target.txt", "boost_profiles.json",
              "ark_clusters.json", "ark_mod_things.json", "api_keys.json", "data_dir.txt",
              "agent_state.json", "web_users.json"}          # schedules; web panel sign-ins
KEEP_DIRS = {"build", "dist", "logs", "backups", "runtime", "settings", "steamcmd", "mods", "presets",
             "diagnostics", "smoke_test_data", "_backups", ".venv", "venv", ".git", "__pycache__"}
INSTALLER_ARGS = ["/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]     # the same ones Tofu's own updater uses
# Tofu's own files that a later version no longer ships. Copying a zip in never removes anything, so these
# few are named: each is removed from the folder when the zip being installed doesn't hold it either.
RETIRED = ("core/bulk_power.py", "tests/test_bulk_power.py")          # 1.1.7 only
_VERSION_RX = re.compile(r'^VERSION\s*=\s*"([^"]+)"', re.M)


class Stop(Exception):
    """Something the person can fix: shown as it is, no traceback."""


def parse_version(v: str) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", str(v or "").split("-")[0].split("+")[0])
    return tuple(int(n) for n in nums[:4]) or (0,)


def older(a: str, b: str) -> bool:
    """Is version a older than b?"""
    pa, pb = parse_version(a), parse_version(b)
    n = max(len(pa), len(pb))
    return pa + (0,) * (n - len(pa)) < pb + (0,) * (n - len(pb))


def _version_in(text: str) -> Optional[str]:
    m = _VERSION_RX.search(text or "")
    return m.group(1) if m else None


def folder_version(folder: Path) -> Optional[str]:
    try:
        return _version_in((Path(folder) / "core" / "version.py").read_text(encoding="utf-8"))
    except OSError:
        return None


def find_zip(folder: Path, downloads: Optional[Path]) -> Optional[Path]:
    """The TofuServerManager*.zip with the highest Tofu version next to update.bat or in
    Downloads (the newest file among equal versions). A zip that can't be read - a download
    still running or cut off - or isn't Tofu is passed over, so it can't hide a good one.
    With no good zip, the newest file is returned and read_zip() says what's wrong with it."""
    found: List[Path] = []
    for place in (folder, downloads):
        if place and Path(place).is_dir():
            found += [p for p in Path(place).glob(ZIP_PATTERN) if p.is_file()]
    if not found:
        return None
    good = []
    for p in found:
        try:
            good.append((parse_version(read_zip(p)[1]), p.stat().st_mtime, p))
        except (Stop, OSError):
            continue
    if good:
        return max(good, key=lambda g: (g[0], g[1]))[2]
    return max(found, key=lambda p: p.stat().st_mtime)


def read_zip(path: Path) -> Tuple[str, str]:
    """(folder inside the zip that holds Tofu, its version). Stops when it isn't a Tofu zip."""
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            hits = sorted((n[:-len("core/version.py")] for n in names if n.endswith("core/version.py")), key=len)
            for prefix in hits:
                if all(prefix + m in names for m in MUST_HAVE):
                    version = _version_in(z.read(prefix + "core/version.py").decode("utf-8", "replace"))
                    if version:
                        return prefix, version
    except (zipfile.BadZipFile, OSError) as e:
        raise Stop("%s can't be opened as a zip (%s). Download it again." % (path.name, e))
    raise Stop("%s doesn't look like a Tofu Server Manager zip (no app.py and core\\version.py inside)." % path.name)


def _skip(rel: PurePosixPath) -> bool:
    parts = rel.parts
    if not parts or rel.is_absolute() or ".." in parts or ":" in parts[0] or "\\" in str(rel):
        return True                                   # nothing may land outside this folder
    if parts[0].lower() in KEEP_DIRS or any(p == "__pycache__" for p in parts):
        return True
    if len(parts) == 1 and (parts[0].lower() in KEEP_FILES or parts[0].lower().endswith((".bak", ".tofu-new"))):
        return True
    return rel.suffix.lower() in (".exe", ".pyc")


UNFINISHED = ".tofu-update-unfinished"      # left while a copy into the folder isn't complete


def _replace(tmp: Path, dest: Path, tries: int = 8, wait: float = 0.5) -> None:
    """os.replace with a few tries: right after a file is written Windows Defender (or an editor
    that has it open) can hold it for a moment."""
    import time
    for i in range(tries):
        try:
            os.replace(tmp, dest)
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def copy_in(path: Path, prefix: str, folder: Path) -> int:
    """Write the zip's files into folder. Returns how many were written.
    First every new file is written beside the old one (a failure there changes nothing), then
    they are put in place, core/version.py last, so a folder that stops halfway never says it is
    the new version. If putting them in place fails, a marker stays until a run finishes it."""
    folder = Path(folder)
    staged: List[Tuple[Path, Path]] = []
    try:
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                name = info.filename
                if info.is_dir() or not name.startswith(prefix):
                    continue
                rel = PurePosixPath(name[len(prefix):])
                if _skip(rel):
                    continue
                dest = folder.joinpath(*rel.parts)
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + ".tofu-new")
                tmp.write_bytes(z.read(info))
                staged.append((tmp, dest))
    except (OSError, zipfile.BadZipFile) as e:
        for tmp, _d in staged:
            try:
                tmp.unlink()
            except OSError:
                pass
        raise Stop("Tofu couldn't unpack the update into %s (%s), so nothing was changed. Close any program "
                   "that has Tofu's files open and run update.bat again." % (folder, e))
    staged.sort(key=lambda td: td[1].as_posix().endswith("core/version.py"))
    marker = folder / UNFINISHED
    marker.write_text("update from %s not finished\n" % Path(path).name, encoding="utf-8")
    for n, (tmp, dest) in enumerate(staged):
        try:
            _replace(tmp, dest)
        except OSError as e:
            raise Stop("Tofu couldn't replace %s (%s) - another program has it open. %d of %d files are "
                       "updated. Close Tofu's window, any editor or antivirus scan of the folder, and run "
                       "update.bat again with the same zip: it finishes the job."
                       % (dest.relative_to(folder), e, n, len(staged)))
    marker.unlink()
    return len(staged)


def downloads_folder() -> Path:
    """The Downloads folder Windows really uses (it can be moved to another drive), else ~/Downloads."""
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
                v, _t = winreg.QueryValueEx(k, "{374DE290-123F-4565-9164-39C4925E467B}")
            p = Path(os.path.expandvars(v))
            if p.is_dir():
                return p
        except OSError:
            pass
    return Path(home) / "Downloads"


def clear_retired(path: Path, prefix: str, folder: Path) -> List[str]:
    """Remove the RETIRED files the zip no longer holds. Returns the ones removed."""
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
    gone = []
    for rel in RETIRED:
        target = Path(folder).joinpath(*rel.split("/"))
        if prefix + rel not in names and target.is_file():
            try:
                target.unlink()
                gone.append(rel)
            except OSError:
                pass
    return gone


OLD_PROGRAM = "BaoBunCP.exe"      # the program from before the rename (core/boot_task.py)


def old_program_running() -> bool:
    """Is the old BaoBun program still running? It runs as administrator from its own start-at-boot
    task, so the installer can't close or remove it, and it keeps running the servers with old code."""
    if os.name != "nt":
        return False
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq %s" % OLD_PROGRAM, "/NH"], capture_output=True,
                           text=True, timeout=20)
        return OLD_PROGRAM.lower() in (r.stdout or "").lower()
    except Exception:
        return False


def installed_program_missing() -> bool:
    """After the installer said it finished: is TofuSM.exe missing from where it installs to? (An
    antivirus can take a new, unsigned program away right after it is written.) False when this
    can't be told."""
    if os.name != "nt":
        return False
    places = [os.path.join(os.environ.get(v, ""), *rel) for v, rel in
              (("LOCALAPPDATA", ("Programs", "TofuSM")), ("ProgramFiles", ("TofuSM",)),
               ("ProgramFiles(x86)", ("TofuSM",)))]
    places = [p for p in places if os.path.isdir(p)]
    if not places:
        return False
    return not any(os.path.isfile(os.path.join(p, "TofuSM.exe")) for p in places)


def _run(cmd: List[str], cwd: Path) -> int:
    return subprocess.call(cmd, cwd=str(cwd))


def update(folder: Path, zip_path: Optional[Path] = None, downloads: Optional[Path] = None,
           install: bool = True, force: bool = False, run: Callable[[List[str], Path], int] = _run,
           say: Callable[[str], None] = print, old_running: Callable[[], bool] = old_program_running,
           exe_missing: Callable[[], bool] = installed_program_missing) -> dict:
    folder = Path(folder)
    have = folder_version(folder)
    if not (folder / "build_installer.bat").is_file() or not have:
        raise Stop("update.bat has to sit in the Tofu folder, next to build_installer.bat.")
    say("In this folder: Tofu %s" % have)
    picked = Path(zip_path) if zip_path else find_zip(folder, downloads)
    copied = 0
    if zip_path and not picked.is_file():
        raise Stop("There is no file %s." % picked)
    unfinished = (folder / UNFINISHED).is_file()
    if picked and not zip_path and not force and not unfinished:
        try:
            _p, found_v = read_zip(picked)
            if older(found_v, have):
                say("The newest zip found (%s, Tofu %s) is older than this folder's Tofu %s - leaving it."
                    % (picked.name, found_v, have))
                picked = None
        except Stop:
            pass
    if unfinished and not picked:
        raise Stop("An earlier update into this folder didn't finish, so it holds a mix of two versions. Run "
                   "update.bat again with the zip it was updating from (put it next to update.bat).")
    if picked:
        prefix, new = read_zip(picked)
        say("Update file:    %s (Tofu %s)" % (picked, new))
        if older(new, have) and not force and not unfinished:
            raise Stop("That zip is Tofu %s, older than the %s in this folder, so nothing was changed. "
                       "To go back to it on purpose, run:  update.bat --force" % (new, have))
        copied = copy_in(picked, prefix, folder)
        say("Copied %d files into %s" % (copied, folder))
        for rel in clear_retired(picked, prefix, folder):
            say("Removed %s (this version doesn't use it any more)" % rel.replace("/", os.sep))
        have = folder_version(folder) or new
    else:
        say("No newer %s next to update.bat or in Downloads (%s): building what is in this folder, Tofu %s."
            % (ZIP_PATTERN, downloads, have))
        say("If you downloaded a newer one, put it next to update.bat and run it again.")
    say("")
    say("Building Tofu %s - the build shows its own progress below..." % have)
    code = run(["cmd", "/c", "build_installer.bat", "/nopause"], folder)
    installer = folder / "build" / "installer" / ("TofuSM-Setup-%s.exe" % have)
    if code != 0 or not installer.is_file():
        raise Stop("The build didn't finish, so nothing was installed. The lines above and "
                   "logs\\build.log say why. Your installed Tofu is unchanged.")
    result = {"version": have, "zip": str(picked) if picked else None, "copied": copied,
              "installer": str(installer), "installed": False}
    if not install:
        say("Built: %s (not installed, as asked)" % installer)
        return result
    say("Installing Tofu %s..." % have)
    code = run([str(installer)] + INSTALLER_ARGS, folder)
    if code != 0:
        raise Stop("The installer stopped (code %s), so Tofu may not be updated. Run it yourself to see why:\n  %s"
                   % (code, installer))
    if exe_missing():
        raise Stop("The installer finished, but TofuSM.exe isn't in Tofu's program folder - an antivirus may have "
                   "taken it away as a new program it doesn't know. Check the antivirus's quarantine, allow "
                   "TofuSM.exe, and run update.bat again. Your servers and settings are untouched.")
    result["installed"] = True
    say("")
    say("Done: Tofu %s is installed." % have)
    if old_running():
        result["old_program"] = True
        say("")
        say("BUT: the old BaoBun program (%s) is still running. It keeps running your servers with its old"
            % OLD_PROGRAM)
        say("code, so the new version's fixes don't reach them yet. To retire it: open Tofu, go to Settings >")
        say("Nightly restart & start at boot > Set up (simple), and say yes to the one Windows admin prompt.")
        return result
    say("If Tofu was running, it moves to the new version by itself once nobody is playing.")
    say("To switch right away, press Update ready in Tofu's top bar.")
    return result


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    force = "--force" in argv
    install = "--no-install" not in argv
    rest = [a for a in argv if not a.startswith("--")]
    folder = Path(__file__).resolve().parent.parent
    try:
        update(folder, Path(rest[0]) if rest else None, downloads_folder(), install=install, force=force)
        return 0
    except Stop as e:
        print("")
        print("NOT UPDATED: %s" % e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
