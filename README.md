# katztool

just another addon manager

Addon updater for OctoWoW (1.12) on Linux. Addons are updated straight from their Git repos. Does not track updates for anything not pulled from a git repo.

## Install (DNF)

    sudo dnf install git python3-pyqt6
    ./install.sh

Open **katztool** from the app menu and choose the folder that contains `WoW.exe`.
Keep this folder where it is: the menu entry points here.

## What it does

- Checks every Git addon at once and shows what is new
- Updates one or all, and can roll back the last update
- **Ignore update** skips one version of an addon; it shows up again when a newer one comes out
- **Browse addons**: searchable list of 1.12 addons, with one-click install
- Installs from a GitHub, GitLab, Codeberg or other Git link, including repos that hold several addons
- Links a manually installed addon to its repo so it can be updated
- Never overwrites your local edits without asking
- **More > Export / Import addon list**: move your addons to a new PC or share them
- **More > Back up / Restore game settings**: copies of the `WTF` folder, also made automatically before updates
- **More > Notify me about updates**: checks every 6 hours and shows a desktop notification
- Replaced and removed addons go to `Interface/.katztool/backups`

It does not update DLL mods such as SuperWoW, nampower or UnitXP.

Settings backups are in `~/.local/share/katztool/settings-backups`. The newest 10 automatic ones are
kept; manual ones are never deleted. Some addons store logins in `WTF`, so do not share these files.

The addon list is `catalog.json`. Add your own entries there; `folders` are the names used in `AddOns`.

## Command line

    katztool folder "/path/to/OctoWoW"
    katztool list | check
    katztool update [names]
    katztool browse [words]
    katztool add NAME            (from the list)
    katztool add https://github.com/name/addon
    katztool export FILE | import FILE
    katztool backup | backups | restore BACKUP
    katztool notifications on|off
    katztool ignore NAME | unignore NAME
    katztool rollback NAME
    katztool remove NAME

## Tests

    python3 tests/test_katztool.py
    python3 tests/test_extras.py

AI assistance was used to create this.
