"""katztool extras: addon catalog, addon lists, settings backups, notifications."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

import katztool as k

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "katztool"
UNITS = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd/user"
KEEP_AUTO = 10  # automatic settings backups to keep per game folder


# ----------------------------------------------------------------- catalog

def load_catalog():
    try:
        addons = json.loads((HERE / "catalog.json").read_text("utf-8"))["addons"]
        return sorted(addons, key=lambda a: (a["category"], a["name"].lower()))
    except (OSError, ValueError, KeyError) as err:
        raise k.KatzError(f"The addon list could not be read: {err}") from None


def search(catalog, text, category=""):
    """Items matching every word of text, in the given category if any."""
    words = text.lower().split()
    return [a for a in catalog if (not category or a["category"] == category)
            and all(w in " ".join([a["name"], a["category"], a["about"], *a["folders"]]).lower()
                    for w in words)]


def is_installed(manager, item):
    return any(k.child(manager.addons, f) for f in item["folders"])


def with_requirements(items, catalog):
    """Add the addons these items need, ahead of them, without duplicates."""
    by_name = {a["name"]: a for a in catalog}
    out = []

    def visit(item):
        for name in item.get("requires", []):
            visit(by_name[name])
        if item not in out:
            out.append(item)
    for item in items:
        visit(item)
    return out


def install_items(manager, items, progress=lambda text: None):
    """Install catalog or list items. Returns (installed, already there, problems)."""
    done, present, problems = [], [], []
    for n, item in enumerate(items, 1):
        if is_installed(manager, item):
            present.append(item["name"])
            continue
        progress(f"Downloading {n} of {len(items)}: {item['name']}")
        try:
            names, warnings = manager.install(item["url"], branch=item.get("branch"))
            done.append(item["name"])
            problems += warnings
        except FileExistsError as err:
            problems.append(f"{item['name']}: already there: {err}")
        except (k.KatzError, OSError) as err:
            problems.append(f"{item['name']}: {err}")
    return done, present, problems


# ------------------------------------------------------------- addon lists

def public_url(url):
    """A link other people can use: no login details, no SSH key needed."""
    m = re.match(r"(?:ssh://)?git@(github\.com|gitlab\.com|codeberg\.org)[:/](.+)", url)
    if m:
        return f"https://{m[1]}/{m[2]}"
    return re.sub(r"^(https?://)[^/@]*@", r"\1", url)


def export_list(manager, path):
    """Write the installed Git addons to a file. Returns (saved, left out) names."""
    items, left_out = [], []
    for e in manager.scan():
        if not e.repo or not re.match(r"https?://|ssh://|git@", e.url):
            left_out.append(e.name)
            continue
        item = {"name": e.name, "folders": [f.name for f in e.folders], "url": public_url(e.url)}
        try:
            item["branch"] = k.git("rev-parse", "--abbrev-ref", "@{u}", cwd=e.repo).split("/", 1)[1]
        except (k.KatzError, IndexError):
            pass
        items.append(item)
    Path(path).write_text(json.dumps({"katztool": 1, "addons": items}, indent=2) + "\n", "utf-8")
    return [i["name"] for i in items], left_out


def read_list(path):
    """Read and check an exported list. It may come from someone else."""
    bad = k.KatzError("That file is not a katztool addon list.")
    try:
        data = json.loads(Path(path).read_text("utf-8"))
        addons = data["addons"]
        items = [{"name": a["name"], "folders": a["folders"], "url": a["url"],
                  "branch": a.get("branch")} for a in addons]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise bad from None
    for i in items:
        if not (isinstance(i["name"], str) and isinstance(i["url"], str)
                and isinstance(i["folders"], list) and i["folders"]
                and all(isinstance(f, str) for f in i["folders"])
                and re.match(r"https?://|ssh://|git@", i["url"])
                and (i["branch"] is None or re.fullmatch(r"\w[^\s]*", str(i["branch"])))):
            raise bad
    return items


# -------------------------------------------------------- settings backups

def game_running():
    """True if this user has a WoW client open."""
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        try:
            args = p.read_bytes().decode(errors="replace").split("\0")
        except OSError:
            continue
        if any(re.search(r"(^|[/\\])[^/\\]*wow[^/\\]*\.exe$", a, re.I) for a in args):
            return True
    return False


def backup_dir(manager):
    tag = hashlib.sha256(str(manager.game).encode()).hexdigest()[:8]
    return DATA / "settings-backups" / f"{manager.game.name}-{tag}"


def list_backups(manager):
    """Newest first."""
    return sorted(backup_dir(manager).glob("*.zip"), key=lambda p: p.name[:15], reverse=True)


def backup_settings(manager, auto=False):
    """Zip the WTF folder. Returns the file, or None if there is nothing (new) to save."""
    wtf = k.child(manager.game, "WTF")
    files = [p for p in wtf.rglob("*") if p.is_file()] if wtf else []
    if not files:
        return None
    old = list_backups(manager)
    if auto and old and max(p.stat().st_mtime for p in files) < old[0].stat().st_mtime:
        return None
    folder = backup_dir(manager)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    kind = "auto" if auto else "manual"
    stamp, n = time.strftime("%Y%m%d-%H%M%S"), 1
    target = folder / f"{stamp}-{kind}.zip"
    while target.exists():
        n += 1
        target = folder / f"{stamp}-{kind}-{n}.zip"
    # mkstemp makes the file private: some addons keep logins in WTF.
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f, zipfile.ZipFile(
                f, "w", zipfile.ZIP_DEFLATED, compresslevel=3, strict_timestamps=False) as z:
            for p in files:
                z.write(p, p.relative_to(wtf))
        os.replace(tmp, target)
    except BaseException:
        os.unlink(tmp)
        raise
    if auto:
        for p in [p for p in list_backups(manager) if "-auto" in p.name][KEEP_AUTO:]:
            p.unlink()
    return target


def restore_settings(manager, backup):
    """Replace WTF with a backup, after backing up the current one."""
    if game_running():
        raise k.KatzError("Close the game first. It overwrites its settings when it exits.")
    wtf = k.child(manager.game, "WTF") or manager.game / "WTF"
    real = wtf.resolve()
    staging = Path(tempfile.mkdtemp(prefix=".katztool-restore-", dir=real.parent))
    try:
        try:
            with zipfile.ZipFile(backup) as z:
                z.extractall(staging / "new")
        except (zipfile.BadZipFile, OSError) as err:
            raise k.KatzError(f"That backup could not be read: {err}") from None
        if not (staging / "new").is_dir():
            raise k.KatzError("That backup is empty.")
        saved = backup_settings(manager)
        if real.exists():
            real.rename(staging / "old")
        try:
            (staging / "new").rename(real)
        except OSError:
            if (staging / "old").exists():
                (staging / "old").rename(real)
            raise
        return saved
    finally:
        shutil.rmtree(staging, ignore_errors=True)


# ----------------------------------------------------------- notifications

def systemctl(*args):
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
    except FileNotFoundError:
        raise k.KatzError("Notifications need systemd, which was not found.") from None


def notifications_on():
    return (UNITS / "timers.target.wants/katztool.timer").is_symlink()


def set_notifications(on):
    if not on:
        systemctl("disable", "--now", "katztool.timer")
        for name in ("katztool.timer", "katztool.service"):
            (UNITS / name).unlink(missing_ok=True)
        systemctl("daemon-reload")
        return
    if not shutil.which("notify-send"):
        raise k.KatzError("notify-send is missing. Run: sudo dnf install libnotify")
    script = str(HERE / "katztool.py").replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    UNITS.mkdir(parents=True, exist_ok=True)
    (UNITS / "katztool.service").write_text(
        "[Unit]\nDescription=Check for OctoWoW addon updates\n\n"
        f'[Service]\nType=oneshot\nExecStart=/usr/bin/env python3 "{script}" notify\n')
    (UNITS / "katztool.timer").write_text(
        "[Unit]\nDescription=Check for OctoWoW addon updates\n\n"
        "[Timer]\nOnStartupSec=3min\nOnUnitActiveSec=6h\n\n[Install]\nWantedBy=timers.target\n")
    systemctl("daemon-reload")
    r = systemctl("enable", "--now", "katztool.timer")
    if r.returncode:
        raise k.KatzError(f"Could not turn on notifications: {r.stderr.strip()}")


def notify(manager):
    """Show one desktop notification per new set of updates. Returns the addon names."""
    entries = [e for e in manager.check_all(manager.scan()) if e.status == k.UPDATE]
    seen = sorted(f"{e.name}@{k.git('rev-parse', '@{u}', cwd=e.repo)}" for e in entries)
    if not seen or seen == k.load_config().get("notified"):
        return []
    names = [e.name for e in entries]
    text = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
    title = "1 addon update available" if len(names) == 1 else f"{len(names)} addon updates available"
    base = ["notify-send", "--app-name=katztool", "--icon=system-software-update"]
    try:
        try:  # a button to open katztool; waits until the notification closes
            r = subprocess.run([*base, "--action=open=Open katztool", "--", title, text],
                               capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            r = None
        if r and r.returncode:  # older notify-send without buttons
            r = subprocess.run([*base, "--", title, text], capture_output=True, text=True)
            if r.returncode:
                raise k.KatzError(f"Could not show a notification: {r.stderr.strip()}")
    except FileNotFoundError:
        raise k.KatzError("notify-send is missing. Run: sudo dnf install libnotify") from None
    k.save_config(k.load_config() | {"notified": seen})
    if r and r.stdout.strip() == "open":
        # Its own unit, so it outlives this background check.
        subprocess.run(["systemd-run", "--user", "--collect", "--quiet", "/usr/bin/env", "python3",
                        str(HERE / "katztool.py")], capture_output=True)
    return names
