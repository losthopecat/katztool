#!/usr/bin/env python3
"""katztool - addon updater for OctoWoW (1.12). Engine and command line.

Run with no arguments to open the window (see gui.py).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

INTERFACE = "11200"
PREVIOUS = "refs/katztool/previous"  # the commit to go back to on rollback
IGNORED_REF = "refs/katztool/ignored"  # the upstream commit the user chose to skip
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "katztool/config.json"

# Entry.status values
UNCHECKED = "Not checked"
CURRENT = "Up to date"
UPDATE = "Update available"
MODIFIED = "Update blocked: local edits"
DIVERGED = "Update blocked: history differs"
IGNORED = "Update ignored"
UNTRACKED = "Not linked to Git"
ERROR = "Error"
PENDING = (UPDATE, MODIFIED, DIVERGED)  # there is a newer version


class KatzError(Exception):
    """A problem worth showing to the user as is."""


# ---------------------------------------------------------------- settings

def load_config():
    try:
        data = json.loads(CONFIG.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(data):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(CONFIG)


# --------------------------------------------------------------------- git

def git(*args, cwd=None, timeout=60):
    env = dict(os.environ, LC_ALL="C", GIT_TERMINAL_PROMPT="0")
    env.setdefault("GIT_SSH_COMMAND", "ssh -oBatchMode=yes")
    # Never run hooks or helpers that came with an addon folder, and ignore
    # permission-bit noise from NTFS/exFAT game drives.
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
           "-c", "core.fileMode=false", "-c", "user.name=katztool",
           "-c", "user.email=katztool@localhost", *map(str, args)]
    try:
        r = subprocess.run(cmd, cwd=cwd, env=env, timeout=timeout, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, errors="replace")
    except FileNotFoundError:
        raise KatzError("git is not installed. Run: sudo dnf install git") from None
    except subprocess.TimeoutExpired:
        raise KatzError(f"git {args[0]} timed out") from None
    if r.returncode:
        if "could not determine hash algorithm" in r.stderr:
            raise KatzError("That site sent a web page instead of Git data, so it may be blocking "
                            "Git. Look for the addon's original link, often on GitHub.")
        raise KatzError((r.stderr or r.stdout).strip() or f"git {args[0]} failed")
    return r.stdout.strip()


def parse_url(text):
    """Return (url, branch or None) from a clone URL or a pasted web page link."""
    text = text.strip()
    m = re.match(r"(https?://(?:www\.)?(?:github|gitlab|codeberg|gitea)\.(?:com|org)/[^/\s]+/[^/\s?#]+)"
                 r"(?:/(?:-/)?(?:tree|src/branch)/([^\s?#]+))?", text)
    if m:
        return m[1], (m[2].rstrip("/") if m[2] else None)
    m = re.match(r"(https?://[^\s?#]+?)/src/branch/([^\s?#]+)", text)  # any Gitea site
    if m:
        return m[1], m[2].rstrip("/")
    if re.match(r"(https?://|ssh://|git@[\w.-]+:|/)\S", text):
        return text, None
    raise KatzError("That does not look like a Git link. Example: https://github.com/name/addon")


# ------------------------------------------------------------- addon files

def read_toc(path):
    """Return the '## Key: value' fields of a .toc file, keys in lower case."""
    fields = {}
    try:
        text = path.read_text("utf-8-sig", errors="replace")
    except OSError:
        return fields
    for line in text.splitlines():
        m = re.match(r"##\s*([^:]+?)\s*:\s*(.*)", line)
        if m:
            value = re.sub(r"\|c[0-9a-fA-F]{8}|\|r", "", m[2])
            fields.setdefault(m[1].lower(), value.strip())
    return fields


def child(folder, name):
    """Find name in folder ignoring case, as the game does under Wine."""
    try:
        return next((p for p in folder.iterdir() if p.name.lower() == name.lower()), None)
    except OSError:
        return None


def is_112(toc):
    return read_toc(toc).get("interface") == INTERFACE


def find_addons(repo, repo_name=""):
    """Return {addon folder name: path in the repo} for a fresh clone."""
    tocs = [p for p in repo.iterdir() if p.is_file() and p.suffix.lower() == ".toc"]
    if tocs:
        # Several .toc files usually means one per game version: prefer 1.12.
        best = min(tocs, key=lambda t: (not is_112(t), t.stem.lower() != repo_name.lower(),
                                        len(t.stem), t.stem))
        return {best.stem: repo}
    found = {}
    for root, dirs, _files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for d in list(dirs):
            toc = child(Path(root, d), d + ".toc")
            if toc:
                found.setdefault(toc.stem, (Path(root, d), is_112(toc)))
                dirs.remove(d)
    if any(ok for _, ok in found.values()):
        found = {n: v for n, v in found.items() if v[1]}
    return {n: p for n, (p, _) in found.items()}


def resolve_game_dir(path):
    """Accept the game, Interface or AddOns folder. Return (game, addons)."""
    path = Path(path).expanduser().absolute()
    if not path.is_dir():
        raise KatzError(f"Folder not found: {path}")
    if path.name.lower() == "addons" and path.parent.name.lower() == "interface":
        path = path.parent.parent
    elif path.name.lower() == "interface":
        path = path.parent
    interface = child(path, "Interface")
    has_exe = any(re.fullmatch(r".*wow.*\.exe", p.name, re.I) for p in path.iterdir())
    if not (has_exe or (interface and child(interface, "AddOns"))):
        raise KatzError(f"No game found in {path}\n"
                        "Pick the folder that contains WoW.exe.")
    interface = interface or path / "Interface"
    addons = child(interface, "AddOns") or interface / "AddOns"
    addons.mkdir(parents=True, exist_ok=True)
    return path, addons


# ------------------------------------------------------------------ engine

@dataclass
class Entry:
    """One row: a Git repo and its addon folders, or one untracked folder."""
    name: str
    folders: list
    repo: Path = None
    title: str = ""
    version: str = ""
    url: str = ""
    date: str = ""
    status: str = UNTRACKED
    detail: str = ""
    can_rollback: bool = False
    changes: list = field(default_factory=list)


class Manager:
    def __init__(self, game_dir):
        self.game, self.addons = resolve_game_dir(game_dir)
        # Beside AddOns: the game ignores it, and renames stay on one drive.
        self.store = self.addons.parent / ".katztool"
        self.repos = self.store / "repos"
        self.backups = self.store / "backups"

    # -- reading

    def scan(self):
        """List installed addons without using the network."""
        entries, by_repo = [], {}
        for p in sorted(self.addons.iterdir(), key=lambda p: p.name.lower()):
            if p.name.startswith((".", "Blizzard_")) or not p.is_dir():
                continue
            repo = self._repo_of(p)
            if repo and repo in by_repo:
                by_repo[repo].folders.append(p)
                continue
            toc = read_toc(child(p, p.name + ".toc") or p / "none")
            e = Entry(p.name, [p], repo, toc.get("title") or p.name, toc.get("version", ""))
            if not child(p, p.name + ".toc"):
                e.detail = f"No {p.name}.toc inside, so the game will not load this folder."
            if repo:
                by_repo[repo] = e
                self._refresh(e)
            entries.append(e)
        return entries

    def _repo_of(self, folder):
        real = folder.resolve()
        try:
            top = Path(git("rev-parse", "--show-toplevel", cwd=real)).resolve()
        except KatzError:
            return None
        # A real folder must be the repo itself; otherwise the game folder
        # happens to be inside some other repo.
        return top if top == real or folder.is_symlink() else None

    def _refresh(self, e):
        try:
            e.date = git("log", "-1", "--format=%cs", cwd=e.repo)
            try:
                e.url = git("remote", "get-url", "origin", cwd=e.repo)
            except KatzError:
                e.url = ""
            e.can_rollback = self._previous(e) is not None
            e.status = UNCHECKED
        except KatzError as err:
            e.status, e.detail = ERROR, str(err)

    def _previous(self, e):
        return self._ref(e, PREVIOUS)

    def _ref(self, e, ref):
        try:
            return git("rev-parse", "--verify", "--quiet", ref, cwd=e.repo)
        except KatzError:
            return None

    def _dirty(self, e):
        return bool(git("status", "--porcelain", "--untracked-files=no", cwd=e.repo))

    # -- checking

    def check(self, e, fetch=True):
        """Fetch and set e.status. Does not change the addon's files."""
        if not e.repo:
            return e
        e.changes, e.detail = [], ""
        try:
            try:
                git("rev-parse", "--abbrev-ref", "@{u}", cwd=e.repo)
            except KatzError:
                raise KatzError("This repo does not follow a remote branch.") from None
            if fetch:
                git("fetch", "--quiet", "--prune", cwd=e.repo, timeout=180)
            ahead, behind = map(int, git("rev-list", "--left-right", "--count",
                                         "HEAD...@{u}", cwd=e.repo).split())
            if not behind:
                e.status = CURRENT
                if ahead:
                    e.detail = f"{ahead} local commit(s) not pushed."
                return e
            e.changes = git("log", "--format=%cs  %s", "-n", "50", "HEAD..@{u}",
                            cwd=e.repo).splitlines()
            if self._ref(e, IGNORED_REF) == git("rev-parse", "@{u}", cwd=e.repo):
                e.status = IGNORED
                e.detail = "You ignored this update. You will be told when a newer one comes out."
                return e
            e.status = DIVERGED if ahead else MODIFIED if self._dirty(e) else UPDATE
        except KatzError as err:
            e.status, e.detail = ERROR, str(err)
        return e

    def check_all(self, entries, progress=lambda text: None):
        todo = [e for e in entries if e.repo]
        with ThreadPoolExecutor(8) as pool:
            for n, e in enumerate(pool.map(self.check, todo), 1):
                progress(f"Checked {n} of {len(todo)}: {e.name}")
        return entries

    def ignore(self, e, on=True):
        """Skip the update last fetched for e, or stop skipping it. Newer ones still show."""
        if not e.repo:
            raise KatzError(f"{e.name} is not linked to Git.")
        if on:
            git("update-ref", IGNORED_REF, "@{u}", cwd=e.repo)
        else:
            git("update-ref", "-d", IGNORED_REF, cwd=e.repo)
        return self.check(e, fetch=False)

    # -- changing

    def update(self, e, force=False):
        """Move to the fetched version. force stashes edits and drops local commits."""
        if not e.repo:
            raise KatzError(f"{e.name} is not linked to Git.")
        old = git("rev-parse", "HEAD", cwd=e.repo)
        if force:
            if self._dirty(e):
                git("stash", "push", "-m", "katztool: edits before update", cwd=e.repo)
            git("reset", "--hard", "@{u}", cwd=e.repo)
        else:
            if self._dirty(e):
                raise KatzError(f"{e.name} has local edits, so it was not updated.")
            git("merge", "--ff-only", "@{u}", cwd=e.repo)
        if git("rev-parse", "HEAD", cwd=e.repo) != old:
            git("update-ref", PREVIOUS, old, cwd=e.repo)
        self._after_move(e)

    def rollback(self, e):
        previous = self._previous(e) if e.repo else None
        if not previous:
            raise KatzError(f"{e.name} has no earlier version to go back to.")
        if self._dirty(e):
            raise KatzError(f"{e.name} has local edits, so it was not rolled back.")
        git("reset", "--hard", previous, cwd=e.repo)
        git("update-ref", "-d", PREVIOUS, cwd=e.repo)
        self._after_move(e)

    def _after_move(self, e):
        if (e.repo / ".gitmodules").exists():
            git("submodule", "update", "--init", "--recursive", cwd=e.repo, timeout=300)
        if e.repo.parent == self.repos.resolve():
            # The set of addons inside a multi-addon repo may have changed.
            for link in e.folders:
                if link.is_symlink() and not link.exists():
                    link.unlink()
            for name, path in find_addons(e.repo).items():
                if not child(self.addons, name):
                    self._link(name, path)

    def _link(self, name, target):
        (self.addons / name).symlink_to(os.path.relpath(target.resolve(), self.addons.resolve()))

    def install(self, text, replace=False, branch=None):
        """Clone a repo and put its addon(s) in AddOns. Returns (names, warnings).

        Raises FileExistsError listing folders in the way unless replace is set;
        replaced folders go to the backups folder.
        """
        url, link_branch = parse_url(text)
        branch = branch or link_branch
        repo_name = re.sub(r"\.git$", "", re.split(r"[/:]", url.rstrip("/"))[-1])
        self.repos.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="staging-", dir=self.store))
        moved, made = [], []
        try:
            clone = staging / "clone"
            args = ["--branch", branch] if branch else []
            git("clone", "--quiet", "--recurse-submodules", *args, "--", url, clone, timeout=900)
            found = find_addons(clone, repo_name)
            if not found:
                raise KatzError("No addon (.toc file) found in that repo.")
            warnings = [f"{n} is not marked as a 1.12 addon and may not work."
                        for n, p in found.items() if not is_112(child(p, n + ".toc"))]
            single = list(found.values()) == [clone]
            clashes = [c for n in found if (c := child(self.addons, n))]
            home = self.repos / repo_name
            if not single and home.exists():
                clashes.append(home)
            if clashes and not replace:
                raise FileExistsError(", ".join(c.name for c in clashes))
            for c in clashes:
                moved.append((c, self._backup(c)))
            if single:
                name = next(iter(found))
                clone.rename(self.addons / name)
                made.append(self.addons / name)
            else:
                clone.rename(home)
                made.append(home)
                for name, path in found.items():
                    self._link(name, home / path.relative_to(clone))
                    made.append(self.addons / name)
            return sorted(found), warnings
        except BaseException:
            if moved or made:
                for p in reversed(made):
                    p.unlink() if p.is_symlink() else shutil.rmtree(p)
                for original, backup in moved:
                    backup.rename(original)
            raise
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def _backup(self, path):
        self.backups.mkdir(parents=True, exist_ok=True)
        base = f"{path.name}-{time.strftime('%Y%m%d-%H%M%S')}"
        target, n = self.backups / base, 1
        while target.exists() or target.is_symlink():
            n += 1
            target = self.backups / f"{base}-{n}"
        path.rename(target)
        return target

    def remove(self, e):
        """Take an addon out of the game. Files go to backups, never deleted."""
        for folder in e.folders:
            if folder.is_symlink():
                folder.unlink()
            else:
                self._backup(folder)
        if e.repo and e.repo.parent == self.repos.resolve() and e.repo.exists():
            self._backup(e.repo)


# ------------------------------------------------------------ command line

def update_many(manager, entries, progress=lambda text: None):
    """Update every entry that has a clean update. Returns (updated names, errors)."""
    import extras
    done, errors = [], []
    entries = [e for e in entries if e.status == UPDATE]
    if entries:
        progress("Backing up settings")
        try:
            extras.backup_settings(manager, auto=True)
        except OSError as err:  # updates do not touch WTF, so carry on
            errors.append(f"Settings backup failed: {err}")
    for e in entries:
        progress(f"Updating {e.name}")
        try:
            manager.update(e)
            done.append(e.name)
        except (KatzError, OSError) as err:
            errors.append(f"{e.name}: {err}")
    return done, errors


def pick(entries, names):
    wanted = {n.lower() for n in names}
    hits = [e for e in entries if wanted & {f.name.lower() for f in e.folders}]
    missing = wanted - {f.name.lower() for e in hits for f in e.folders}
    if missing:
        raise KatzError("Not installed: " + ", ".join(sorted(missing)))
    return hits


def report(result):
    done, present, problems = result
    print("Installed: " + (", ".join(done) or "nothing"))
    if present:
        print("Already installed: " + ", ".join(present))
    print(*problems, sep="\n", end="\n" if problems else "", file=sys.stderr)
    return 1 if problems else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="katztool", description="Addon updater for OctoWoW. "
                                 "With no command, opens the window.")
    ap.add_argument("--game", metavar="FOLDER", help="use this game folder for one run")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("folder", help="save where OctoWoW is installed").add_argument("path")
    sub.add_parser("list", help="list installed addons")
    sub.add_parser("check", help="check for updates")
    sub.add_parser("update", help="update all addons, or the named ones").add_argument("names", nargs="*")
    p = sub.add_parser("add", help="install addons by name from the addon list, or from a Git link")
    p.add_argument("what", nargs="+", metavar="NAME_OR_LINK")
    p.add_argument("--replace", action="store_true", help="back up and replace an existing folder")
    sub.add_parser("ignore", help="skip the current update of addons").add_argument("names", nargs="+")
    sub.add_parser("unignore", help="stop skipping an update").add_argument("names", nargs="+")
    sub.add_parser("rollback", help="undo the last update").add_argument("names", nargs="+")
    sub.add_parser("remove", help="move addons to the backups folder").add_argument("names", nargs="+")
    sub.add_parser("browse", help="search the addon list").add_argument("words", nargs="*")
    sub.add_parser("export", help="save your addon list to a file").add_argument("file")
    sub.add_parser("import", help="install addons from a saved list").add_argument("file")
    sub.add_parser("backup", help="back up game settings (WTF)")
    sub.add_parser("backups", help="list settings backups")
    sub.add_parser("restore", help="restore a settings backup").add_argument("backup")
    sub.add_parser("notifications", help="turn update notifications on or off").add_argument(
        "state", choices=["on", "off"])
    sub.add_parser("notify", help="check now and notify if there is something new")
    a = ap.parse_args(argv)

    if not a.cmd:
        try:
            import gui
        except ImportError as err:
            sys.exit(f"The window needs PyQt6 ({err}).\nRun: sudo dnf install python3-pyqt6")
        return gui.run(a.game)
    import extras
    try:
        if a.cmd == "folder":
            m = Manager(a.path)
            save_config(load_config() | {"game_dir": str(m.game)})
            print(f"Saved. Addons folder: {m.addons}")
            return 0
        game = a.game or load_config().get("game_dir")
        if not game:
            raise KatzError("Set the game folder first: katztool folder /path/to/OctoWoW")
        m = Manager(game)
        if a.cmd == "add":
            links = [w for w in a.what if "/" in w]
            catalog = extras.load_catalog()
            by_name = {i["name"].lower(): i for i in catalog}
            unknown = [w for w in a.what if w not in links and w.lower() not in by_name]
            if unknown:
                raise KatzError(f"Not in the addon list: {', '.join(unknown)}. Try: katztool browse")
            for link in links:
                try:
                    names, warnings = m.install(link, a.replace)
                except FileExistsError as err:
                    raise KatzError(f"Already there: {err}. Add --replace to back up and replace.") from None
                print("Installed " + ", ".join(names), *warnings, sep="\n")
            items = [by_name[w.lower()] for w in a.what if w not in links]
            return report(extras.install_items(m, extras.with_requirements(items, catalog), print)) if items else 0
        if a.cmd == "browse":
            for i in extras.search(extras.load_catalog(), " ".join(a.words)):
                mark = "*" if extras.is_installed(m, i) else " "
                print(f"{mark} {i['name']:<24} {i['category']:<20} {i['about']}")
            print("* = installed. Install with: katztool add NAME")
            return 0
        if a.cmd == "export":
            saved, left_out = extras.export_list(m, a.file)
            print(f"Saved {len(saved)} addon(s) to {a.file}")
            if left_out:
                print("Left out, no Git link: " + ", ".join(left_out))
            return 0
        if a.cmd == "import":
            return report(extras.install_items(m, extras.read_list(a.file), print))
        if a.cmd == "backup":
            print(extras.backup_settings(m) or "No settings found to back up.")
            return 0
        if a.cmd == "backups":
            print(*(b.name for b in extras.list_backups(m)), sep="\n")
            return 0
        if a.cmd == "restore":
            hit = [b for b in extras.list_backups(m) if a.backup in (b.name, b.stem)]
            if not hit:
                raise KatzError("No such backup. List them with: katztool backups")
            extras.restore_settings(m, hit[0])
            print(f"Restored {hit[0].name}. The settings it replaced were backed up first.")
            return 0
        if a.cmd == "notifications":
            extras.set_notifications(a.state == "on")
            print(f"Notifications are {a.state}.")
            return 0
        if a.cmd == "notify":
            print("Notified: " + (", ".join(extras.notify(m)) or "nothing new"))
            return 0
        entries = m.scan()
        if getattr(a, "names", None):
            entries = pick(entries, a.names)
        if a.cmd in ("rollback", "remove"):
            for e in entries:
                getattr(m, a.cmd)(e)
                print(f"{a.cmd}: {e.name} done")
            return 0
        if a.cmd in ("ignore", "unignore"):
            m.check_all(entries)
            for e in entries:
                if e.status in (PENDING if a.cmd == "ignore" else (IGNORED,)):
                    m.ignore(e, a.cmd == "ignore")
                print(f"{e.name}: {e.status}" + (f" ({e.detail})" if e.detail else ""))
            return 1 if any(e.status == ERROR for e in entries) else 0
        if a.cmd in ("check", "update"):
            m.check_all(entries)
        errors = []
        if a.cmd == "update":
            done, errors = update_many(m, entries)
            print("Updated: " + (", ".join(done) or "nothing"))
            entries = [e for e in entries if e.status in (MODIFIED, DIVERGED, IGNORED, ERROR)]
        for e in entries:
            print(f"{e.name:<28} {e.version:<12} {e.status}" + (f" ({e.detail})" if e.detail else ""))
        print(*errors, sep="\n", end="\n" if errors else "", file=sys.stderr)
        return 1 if errors or any(e.status == ERROR for e in entries) else 0
    except (KatzError, OSError) as err:
        print(f"katztool: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.modules.setdefault("katztool", sys.modules["__main__"])
    sys.exit(main())
