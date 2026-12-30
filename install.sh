#!/bin/sh
# Adds katztool to the KDE menu and to ~/.local/bin. Runs from this folder.
set -e
here=$(cd "$(dirname "$0")" && pwd)
command -v git >/dev/null || echo "Missing git. Run: sudo dnf install git"
python3 -c 'import PyQt6.QtWidgets' 2>/dev/null || echo "Missing PyQt6. Run: sudo dnf install python3-pyqt6"
command -v notify-send >/dev/null || echo "For notifications, run: sudo dnf install libnotify"
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/applications"
chmod +x "$here/katztool.py"
ln -sf "$here/katztool.py" "$HOME/.local/bin/katztool"
cat > "$HOME/.local/share/applications/katztool.desktop" <<END
[Desktop Entry]
Type=Application
Name=katztool
Comment=Addon updater for OctoWoW
Exec="$here/katztool.py"
Icon=system-software-update
Categories=Game;Utility;
END
echo "Installed. Open katztool from the app menu, or run: katztool"
