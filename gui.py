"""katztool window (PyQt6, so it follows the KDE theme)."""
import sys
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QLineEdit, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget)

import extras
import katztool as k

ICONS = {
    k.CURRENT: "emblem-ok-symbolic", k.UPDATE: "update-none", k.MODIFIED: "emblem-warning",
    k.DIVERGED: "emblem-warning", k.ERROR: "emblem-error",
    k.IGNORED: "notifications-disabled",
}


class Job(QThread):
    """Runs one function off the UI thread. fn receives a progress callback."""
    progress = pyqtSignal(str)

    def __init__(self, fn, parent):
        super().__init__(parent)
        self.fn, self.result, self.error = fn, None, None

    def run(self):
        try:
            self.result = self.fn(self.progress.emit)
        except Exception as err:  # shown to the user by Window.finish
            self.error = err


class Browser(QDialog):
    """Pick addons from the catalog. chosen holds the result."""

    def __init__(self, parent, manager, catalog):
        super().__init__(parent)
        self.manager, self.catalog, self.chosen, self.picked = manager, catalog, [], set()
        self.setWindowTitle("Browse addons")
        self.resize(820, 560)
        self.search = QLineEdit(placeholderText="Search by name or what it does", clearButtonEnabled=True)
        self.category = QComboBox()
        self.category.addItems(["All categories", *sorted({a["category"] for a in catalog})])
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Addon", "Category", "What it does"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.page_btn = QPushButton(QIcon.fromTheme("internet-web-browser"), "Open web page")
        self.install_btn = QPushButton(QIcon.fromTheme("download"), "Install")
        self.install_btn.setDefault(True)
        close = QPushButton("Close")
        top, row, layout = QHBoxLayout(), QHBoxLayout(), QVBoxLayout(self)
        top.addWidget(self.search, 1)
        top.addWidget(self.category)
        row.addWidget(self.page_btn)
        row.addStretch()
        row.addWidget(self.install_btn)
        row.addWidget(close)
        layout.addLayout(top)
        layout.addWidget(self.tree, 1)
        layout.addWidget(QLabel("Made by other players. This list was picked by katztool, not by OctoWoW."))
        layout.addLayout(row)
        self.search.textChanged.connect(self.fill)
        self.category.currentIndexChanged.connect(self.fill)
        self.tree.itemChanged.connect(self.ticked)
        self.tree.currentItemChanged.connect(lambda *_: self.buttons())
        self.page_btn.clicked.connect(self.open_page)
        self.install_btn.clicked.connect(self.install)
        close.clicked.connect(self.reject)
        self.fill()

    def fill(self, *_):
        self.tree.blockSignals(True)
        self.tree.clear()
        category = self.category.currentText() if self.category.currentIndex() else ""
        for a in extras.search(self.catalog, self.search.text(), category):
            there = extras.is_installed(self.manager, a)
            item = QTreeWidgetItem([a["name"], "Installed" if there else a["category"], a["about"]])
            item.setData(0, Qt.ItemDataRole.UserRole, a)
            on = there or a["name"] in self.picked
            item.setCheckState(0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
            item.setDisabled(there)
            self.tree.addTopLevelItem(item)
        self.tree.blockSignals(False)
        self.buttons()

    def ticked(self, item, _column):
        name = item.data(0, Qt.ItemDataRole.UserRole)["name"]
        (self.picked.add if item.checkState(0) == Qt.CheckState.Checked else self.picked.discard)(name)
        self.buttons()

    def buttons(self):
        n = len(self.picked)
        self.install_btn.setText(f"Install {n} addon{'s' if n > 1 else ''}" if n else "Install")
        self.install_btn.setEnabled(n > 0)
        self.page_btn.setEnabled(self.tree.currentItem() is not None)

    def open_page(self):
        QDesktopServices.openUrl(QUrl(self.tree.currentItem().data(0, Qt.ItemDataRole.UserRole)["url"]))

    def install(self):
        self.chosen = extras.with_requirements(
            [a for a in self.catalog if a["name"] in self.picked], self.catalog)
        self.accept()


class Window(QMainWindow):
    def __init__(self, game=None):
        super().__init__()
        self.manager, self.entries, self.job, self.on_done = None, [], None, None
        self.setWindowTitle("katztool")
        self.resize(900, 600)

        self.path = QLabel()
        self.path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.folder_btn = self.button("Change game folder…", "folder-open", self.choose_folder)
        top = QHBoxLayout()
        top.addWidget(self.path, 1)
        top.addWidget(self.folder_btn)

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Addon", "Version", "Status", "Last change", "Source"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.tree.setSortingEnabled(True)
        self.tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.tree.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemSelectionChanged.connect(self.show_selection)
        self.details = QPlainTextEdit(readOnly=True)
        self.details.setPlaceholderText("Select an addon to see what is new.")
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.tree)
        split.addWidget(self.details)
        split.setSizes([400, 130])

        self.check_btn = self.button("Check for updates", "view-refresh", self.check)
        self.all_btn = self.button("Update all", "system-software-update", self.update_all)
        self.add_btn = self.button("Add from link…", "list-add", self.add)
        self.update_btn = self.button("Update", "download", self.update_selected)
        self.ignore_btn = self.button("Ignore update", "notifications-disabled", self.toggle_ignore)
        self.back_btn = self.button("Roll back", "edit-undo", self.rollback)
        self.link_btn = self.button("Link to Git…", "insert-link", self.link)
        self.open_btn = self.button("Open folder", "document-open-folder", self.open_folder)
        self.remove_btn = self.button("Remove", "edit-delete", self.remove)
        self.browse_btn = self.button("Browse addons…", "edit-find", self.browse)
        self.more_btn = QPushButton(QIcon.fromTheme("application-menu"), "More")
        menu = QMenu(self)
        for text, icon, slot in (
                ("Export addon list…", "document-export", self.export_list),
                ("Import addon list…", "document-import", self.import_list),
                ("Back up game settings", "document-save", self.backup),
                ("Restore game settings…", "document-revert", self.restore)):
            menu.addAction(QIcon.fromTheme(icon), text, slot)
        menu.addSeparator()
        self.notify_action = menu.addAction("Notify me about updates")
        self.notify_action.setCheckable(True)
        self.notify_action.setChecked(extras.notifications_on())
        self.notify_action.triggered.connect(self.toggle_notify)
        self.more_btn.setMenu(menu)
        main_row, row = QHBoxLayout(), QHBoxLayout()
        for b in (self.check_btn, self.all_btn, self.browse_btn, self.add_btn, self.more_btn):
            main_row.addWidget(b)
        main_row.addStretch()
        row.addWidget(QLabel("Selected:"))
        for b in (self.update_btn, self.ignore_btn, self.back_btn, self.link_btn, self.open_btn, self.remove_btn):
            row.addWidget(b)
        row.addStretch()

        body = QWidget()
        layout = QVBoxLayout(body)
        layout.addLayout(top)
        layout.addLayout(main_row)
        layout.addWidget(split, 1)
        layout.addLayout(row)
        self.setCentralWidget(body)
        self.set_game(game or k.load_config().get("game_dir"), save=False)

    def button(self, text, icon, slot):
        b = QPushButton(QIcon.fromTheme(icon), text)
        b.clicked.connect(lambda: slot())
        return b

    # -- game folder

    def set_game(self, path, save=True):
        if path:
            try:
                self.manager = k.Manager(path)
                if save:
                    k.save_config(k.load_config() | {"game_dir": str(self.manager.game)})
            except (k.KatzError, OSError) as err:
                QMessageBox.warning(self, "Game folder", str(err))
        self.path.setText(f"Game folder: {self.manager.game}" if self.manager
                          else "Choose the folder where OctoWoW is installed to begin.")
        self.reload()
        if self.manager:
            self.check()

    def choose_folder(self):
        start = str(self.manager.game if self.manager else Path.home())
        path = QFileDialog.getExistingDirectory(self, "Choose the folder that contains WoW.exe", start)
        if path:
            self.set_game(path)

    # -- background jobs

    def start(self, message, fn, on_done=None):
        if self.job:
            return
        self.on_done = on_done
        self.job = Job(fn, self)
        self.job.progress.connect(self.statusBar().showMessage)
        self.job.finished.connect(self.finish)
        self.statusBar().showMessage(message)
        self.show_selection()
        self.job.start()

    def finish(self):
        job, self.job = self.job, None
        self.statusBar().clearMessage()
        if job.error and not isinstance(job.error, FileExistsError):
            self.reload()
            QMessageBox.warning(self, "katztool", str(job.error))
        elif self.on_done:
            self.on_done(job.error or job.result)
        job.deleteLater()

    def closeEvent(self, event):
        if self.job:  # never stop Git halfway through an update
            self.statusBar().showMessage("Finishing the current task, then you can close…")
            event.ignore()
        else:
            event.accept()

    # -- list

    def reload(self, *_):
        """Rescan the disk, keeping check results that still apply."""
        old = {e.folders[0]: e for e in self.entries}
        try:
            self.entries = self.manager.scan() if self.manager else []
        except OSError as err:
            self.entries = []
            QMessageBox.warning(self, "katztool", str(err))
        for e in self.entries:
            was = old.get(e.folders[0])
            if was and e.repo and was.repo == e.repo and e.status == k.UNCHECKED:
                e.status, e.detail, e.changes = was.status, was.detail, was.changes
        self.fill()

    def fill(self):
        chosen = {e.name for e in self.selected()}
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        for e in self.entries:
            name = e.title if len(e.folders) == 1 else f"{e.title} (+{len(e.folders) - 1} more)"
            item = QTreeWidgetItem([name, e.version, e.status, e.date, e.url])
            item.setData(0, Qt.ItemDataRole.UserRole, e)
            item.setIcon(2, QIcon.fromTheme(ICONS.get(e.status, "")))
            if e.status == k.UPDATE:
                font = item.font(2)
                font.setBold(True)
                item.setFont(2, font)
            self.tree.addTopLevelItem(item)
            item.setSelected(e.name in chosen)
        self.tree.setSortingEnabled(True)
        self.show_selection()

    def selected(self):
        return [i.data(0, Qt.ItemDataRole.UserRole) for i in self.tree.selectedItems()]

    def show_selection(self):
        sel, idle = self.selected(), self.job is None
        ready = idle and self.manager is not None
        updates = sum(e.status == k.UPDATE for e in self.entries)
        self.all_btn.setText(f"Update all ({updates})" if updates else "Update all")
        self.folder_btn.setEnabled(idle)
        self.check_btn.setEnabled(ready)
        for b in (self.add_btn, self.browse_btn, self.more_btn):
            b.setEnabled(ready)
        self.all_btn.setEnabled(ready and updates > 0)
        self.update_btn.setEnabled(ready and any(e.status in k.PENDING for e in sel))
        pending, ignored = (any(e.status in s for e in sel) for s in (k.PENDING, (k.IGNORED,)))
        self.ignore_btn.setText("Stop ignoring" if ignored and not pending else "Ignore update")
        self.ignore_btn.setEnabled(ready and (pending or ignored))
        self.back_btn.setEnabled(ready and any(e.can_rollback for e in sel))
        self.link_btn.setEnabled(ready and len(sel) == 1 and sel[0].repo is None)
        self.open_btn.setEnabled(len(sel) == 1)
        self.remove_btn.setEnabled(ready and bool(sel))
        text = []
        if len(sel) == 1:
            e = sel[0]
            text.append("Folders: " + ", ".join(f.name for f in e.folders))
            if e.detail:
                text.append(e.detail)
            if e.repo is None:
                text.append("Use “Link to Git…” to let katztool update this addon.")
            if e.changes:
                text += ["", "What is new:", *e.changes]
        self.details.setPlainText("\n".join(text))

    # -- actions

    def ask(self, title, text):
        return QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes

    def check(self, note=""):
        def done(entries):
            self.entries = entries
            self.fill()
            n = sum(e.status == k.UPDATE for e in entries)
            self.statusBar().showMessage(
                note or (f"{n} update(s) available." if n else "No updates to install."))
        m = self.manager
        self.start("Checking…", lambda progress: m.check_all(m.scan(), progress), done)

    def after_update(self, result):
        done, errors = result
        if errors:
            self.reload()
            QMessageBox.warning(self, "Some addons were not updated", "\n\n".join(errors))
        self.check(f"Updated {len(done)} addon(s). If the game is running, type /reload in chat."
                   if done else "")

    def update_all(self):
        m, entries = self.manager, self.entries
        self.start("Updating…", lambda progress: k.update_many(m, entries, progress), self.after_update)

    def update_selected(self):
        m, sel = self.manager, self.selected()
        blocked = [e for e in sel if e.status in (k.MODIFIED, k.DIVERGED)]
        if blocked and not self.ask(
                "Replace local changes?",
                "These addons differ from the author's version:\n\n" +
                "\n".join(e.name for e in blocked) +
                "\n\nUpdate anyway? Uncommitted edits are saved with git stash, and "
                "Roll back returns to your current commit."):
            blocked = []

        def work(progress):
            done, errors = k.update_many(m, sel, progress)
            for e in blocked:
                try:
                    m.update(e, force=True)
                    done.append(e.name)
                except (k.KatzError, OSError) as err:
                    errors.append(f"{e.name}: {err}")
            return done, errors
        self.start("Updating…", work, self.after_update)

    def toggle_ignore(self):
        """Ignore the selected updates, or stop ignoring if all of them already are."""
        sel = self.selected()
        todo = [e for e in sel if e.status in k.PENDING]
        on = bool(todo)
        todo = todo or [e for e in sel if e.status == k.IGNORED]

        def done(_):
            self.fill()
            self.statusBar().showMessage(
                f"Ignored {len(todo)} update(s). Newer versions will still show up." if on
                else f"No longer ignoring {len(todo)} update(s).")
        m = self.manager
        self.start("Saving…", lambda _: [m.ignore(e, on) for e in todo], done)

    def rollback(self):
        m, sel = self.manager, [e for e in self.selected() if e.can_rollback]
        self.start("Rolling back…", lambda _: [m.rollback(e) for e in sel], lambda _: self.check())

    def browse(self):
        try:
            dialog = Browser(self, self.manager, extras.load_catalog())
        except k.KatzError as err:
            QMessageBox.warning(self, "Browse addons", str(err))
            return
        if dialog.exec():
            self.install_items(dialog.chosen)

    def install_items(self, items):
        def done(result):
            installed, present, problems = result
            if problems:
                self.reload()
                QMessageBox.warning(self, "Some addons need attention", "\n\n".join(problems))
            self.check(f"Installed {len(installed)} addon(s)."
                       + (f" {len(present)} already there." if present else "")
                       + (" Restart the game to load new addons." if installed else ""))
        m = self.manager
        self.start("Downloading…", lambda progress: extras.install_items(m, items, progress), done)

    def export_list(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export addon list",
                                              str(Path.home() / "octowow-addons.json"), "Addon list (*.json)")
        if not path:
            return

        def done(result):
            saved, left_out = result
            self.statusBar().showMessage(f"Saved {len(saved)} addon(s) to {path}")
            self.show_selection()
            if left_out:
                QMessageBox.information(self, "Export addon list", "Left out because they have no Git link:\n\n"
                                        + "\n".join(left_out))
        m = self.manager
        self.start("Exporting…", lambda _: extras.export_list(m, path), done)

    def import_list(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import addon list", str(Path.home()), "Addon list (*.json)")
        if not path:
            return
        try:
            items = [i for i in extras.read_list(path) if not extras.is_installed(self.manager, i)]
        except (k.KatzError, OSError) as err:
            QMessageBox.warning(self, "Import addon list", str(err))
            return
        if not items:
            QMessageBox.information(self, "Import addon list", "You already have every addon in that list.")
        elif self.ask("Import addon list", f"Install these {len(items)} addon(s)?\n\n"
                      + "\n".join(f"{i['name']}  ({i['url']})" for i in items)):
            self.install_items(items)

    def backup(self):
        def done(path):
            self.statusBar().showMessage(f"Saved {path}" if path else "No settings found to back up.")
            self.show_selection()
        m = self.manager
        self.start("Backing up settings…", lambda _: extras.backup_settings(m), done)

    def restore(self):
        backups = extras.list_backups(self.manager)
        if not backups:
            QMessageBox.information(self, "Restore game settings", "There are no backups yet.")
            return
        names = [b.stem for b in backups]
        name, ok = QInputDialog.getItem(
            self, "Restore game settings", "Close the game first. Your current settings are "
            "backed up before they are replaced.\n\nBackup (newest first):", names, 0, False)
        if ok:
            m, chosen = self.manager, backups[names.index(name)]

            def done(_):
                self.statusBar().showMessage(f"Restored {name}.")
                self.show_selection()
            self.start("Restoring settings…", lambda _: extras.restore_settings(m, chosen), done)

    def toggle_notify(self, on):
        try:
            extras.set_notifications(on)
            self.statusBar().showMessage("Checking for updates every 6 hours in the background." if on
                                         else "Notifications are off.")
        except (k.KatzError, OSError) as err:
            QMessageBox.warning(self, "Notifications", str(err))
        self.notify_action.setChecked(extras.notifications_on())

    def add(self):
        url, ok = QInputDialog.getText(self, "Add addon", "Git link, such as https://github.com/name/addon")
        if ok and url.strip():
            self.install(url)

    def link(self):
        e = self.selected()[0]
        url, ok = QInputDialog.getText(
            self, "Link to Git", f"Git link for {e.name}.\n"
            "The current folder is moved to backups and replaced with a fresh copy.")
        if ok and url.strip():
            self.install(url)

    def install(self, url, replace=False):
        def done(result):
            if isinstance(result, FileExistsError):
                if self.ask("Replace existing addon?", f"Already in your AddOns folder: {result}\n\n"
                            "Move to backups and install the new copy?"):
                    self.install(url, replace=True)
                return
            names, warnings = result
            if warnings:
                QMessageBox.information(self, "Installed " + ", ".join(names), "\n".join(warnings))
            self.check()
        m = self.manager
        self.start("Downloading…", lambda _: m.install(url, replace), done)

    def remove(self):
        m, sel = self.manager, self.selected()
        names = "\n".join(f.name for e in sel for f in e.folders)
        if self.ask("Remove addons?", f"Remove from the game?\n\n{names}\n\nFiles are kept in:\n{m.backups}"):
            self.start("Removing…", lambda _: [m.remove(e) for e in sel], self.reload)

    def open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.selected()[0].folders[0])))


def run(game=None):
    app = QApplication(sys.argv[:1])
    app.setApplicationName("katztool")
    app.setDesktopFileName("katztool")
    app.setWindowIcon(QIcon.fromTheme("system-software-update"))
    window = Window(game)
    window.show()
    return app.exec()
