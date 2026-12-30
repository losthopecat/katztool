import json
import os
import stat
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

from test_katztool import TOC, Base, k
import extras as x


class Tests(Base):
    def setUp(self):
        super().setUp()
        web = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_VALUE_0": "https://example.test/",
               "GIT_CONFIG_KEY_0": f"url.{self.tmp}/src/.insteadOf"}
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        for p in (mock.patch.dict(os.environ, web | {"PATH": f"{bin_}:{os.environ['PATH']}"}),
                  mock.patch.object(k, "CONFIG", self.tmp / "cfg/config.json"),
                  mock.patch.object(x, "DATA", self.tmp / "data"),
                  mock.patch.object(x, "UNITS", self.tmp / "units dir"),
                  mock.patch.object(x, "game_running", lambda: False)):
            p.start()
            self.addCleanup(p.stop)
        self.log = self.tmp / "log"
        for name, out in (("notify-send", "echo open"), ("systemctl", ""), ("systemd-run", "")):
            f = bin_ / name
            f.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.log}"\n{out}\n')
            f.chmod(0o755)

    def item(self, name, **more):
        return {"name": name, "folders": [name], "url": f"https://example.test/{name}"} | more

    def wtf(self, text):
        f = self.game / "wtf/Account/ME/SavedVariables/a.lua"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        return f

    def test_catalog_is_sound(self):
        items = x.load_catalog()
        names = [i["name"] for i in items]
        self.assertEqual(len(names), len(set(n.lower() for n in names)))
        for i in items:
            self.assertTrue(k.parse_url(i["url"])[0].startswith("https://"))
            self.assertTrue(i["folders"] and i["about"] and i["category"])
            self.assertTrue(set(i.get("requires", [])) <= set(names))
        self.assertIn("aux", [i["name"] for i in x.search(items, "AUCTION house")])
        self.assertEqual(x.search(items, "auction", "Map"), [])

    def test_requirements_and_install(self):
        self.repo("A", {"A.toc": TOC})
        self.repo("B", {"B.toc": TOC})
        cat = [self.item("B", requires=["A"]), self.item("A"), self.item("Gone")]
        items = x.with_requirements([cat[0], cat[2]], cat)
        self.assertEqual([i["name"] for i in items], ["A", "B", "Gone"])
        done, present, problems = x.install_items(self.m, items)
        self.assertEqual((done, present, len(problems)), (["A", "B"], [], 1))
        self.assertEqual(x.install_items(self.m, items[:2])[1], ["A", "B"])

    def test_export_import(self):
        r = self.repo("A", {"A.toc": TOC})
        subprocess.run(["git", "branch", "octo"], cwd=r, check=True)
        self.m.install("https://example.test/A", branch="octo")
        (self.m.addons / "Manual").mkdir()
        f = self.tmp / "list.json"
        # git reports the rewritten local address, so set the public one back
        k.git("remote", "set-url", "origin", "https://user:secret@example.test/A", cwd=self.m.addons / "A")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_COUNT": "0"}):
            self.assertEqual(x.export_list(self.m, f), (["A"], ["Manual"]))
        self.assertNotIn("secret", f.read_text())
        items = x.read_list(f)
        self.assertEqual((items[0]["url"], items[0]["branch"]), ("https://example.test/A", "octo"))
        self.m.remove(next(e for e in self.m.scan() if e.name == "A"))
        self.assertEqual(x.install_items(self.m, items), (["A"], [], []))
        self.assertEqual(k.git("branch", "--show-current", cwd=self.m.addons / "A"), "octo")

    def test_public_url(self):
        self.assertEqual(x.public_url("git@github.com:a/b.git"), "https://github.com/a/b.git")
        self.assertEqual(x.public_url("https://github.com/a/b"), "https://github.com/a/b")

    def test_bad_lists(self):
        f = self.tmp / "list.json"
        good = self.item("A")
        for data in ("nope", "[]", '{"addons": [1]}', *(json.dumps({"addons": [good | bad]}) for bad in (
                {"url": "/etc"}, {"url": "ext::sh"}, {"branch": "--x"}, {"folders": []}, {"folders": [1]}))):
            f.write_text(data)
            with self.assertRaises(k.KatzError, msg=data):
                x.read_list(f)

    def test_settings_backup_and_restore(self):
        self.assertIsNone(x.backup_settings(self.m))
        f = self.wtf("one")
        b = x.backup_settings(self.m)
        self.assertEqual(stat.S_IMODE(b.stat().st_mode), 0o600)
        self.wtf("two")
        (f.parent / "new.lua").write_text("x")
        saved = x.restore_settings(self.m, b)
        self.assertEqual(f.read_text(), "one")
        self.assertFalse((f.parent / "new.lua").exists())
        x.restore_settings(self.m, saved)
        self.assertEqual(f.read_text(), "two")
        self.assertEqual([p.name for p in self.game.iterdir() if "restore" in p.name], [])

    def test_restore_refuses(self):
        f = self.wtf("one")
        b = x.backup_settings(self.m)
        with mock.patch.object(x, "game_running", lambda: True), self.assertRaises(k.KatzError):
            x.restore_settings(self.m, b)
        b.write_bytes(b.read_bytes()[:40])
        with self.assertRaises(k.KatzError):
            x.restore_settings(self.m, b)
        self.assertEqual(f.read_text(), "one")

    def test_auto_backup_rules(self):
        f = self.wtf("one")
        manual = x.backup_settings(self.m)
        os.utime(f, (time.time() - 60,) * 2)
        self.assertIsNone(x.backup_settings(self.m, auto=True))  # nothing new
        os.utime(f, (time.time() + 60,) * 2)
        for _ in range(x.KEEP_AUTO + 3):
            self.assertTrue(x.backup_settings(self.m, auto=True))
        left = x.list_backups(self.m)
        self.assertEqual(len(left), x.KEEP_AUTO + 1)
        self.assertIn(manual, left)

    def test_update_backs_up_first(self):
        r = self.repo("A", {"A.toc": TOC})
        self.m.install("https://example.test/A")
        self.wtf("one")
        k.update_many(self.m, [self.one()])
        self.assertEqual(x.list_backups(self.m), [])
        self.commit(r, {"a.lua": "2"}, "second")
        k.update_many(self.m, [self.one()])
        self.assertEqual(len(x.list_backups(self.m)), 1)

    def test_notify_once_per_update(self):
        r = self.repo("A", {"A.toc": TOC})
        self.m.install("https://example.test/A")
        self.assertEqual(x.notify(self.m), [])
        self.commit(r, {"a.lua": "2"}, "second")
        self.assertEqual(x.notify(self.m), ["A"])
        self.assertEqual(x.notify(self.m), [])
        self.commit(r, {"a.lua": "3"}, "third")
        self.assertEqual(x.notify(self.m), ["A"])
        log = self.log.read_text()
        self.assertEqual(log.count("notify-send"), 2)
        self.assertIn("1 addon update available", log)
        self.assertIn("katztool.py", log.split("systemd-run")[1])  # "Open katztool" was clicked

    def test_notifications_switch(self):
        x.set_notifications(True)
        self.assertIn("enable --now katztool.timer", self.log.read_text())
        self.assertIn("katztool.py\" notify", (x.UNITS / "katztool.service").read_text())
        x.set_notifications(False)
        self.assertEqual(list(x.UNITS.iterdir()), [])


class Running(unittest.TestCase):
    def test_game_running(self):
        self.assertFalse(x.game_running())
        p = subprocess.Popen(["C:\\Games\\WoW.exe", "20"], executable="/usr/bin/sleep")
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        time.sleep(.2)
        self.assertTrue(x.game_running())


if __name__ == "__main__":
    unittest.main()
