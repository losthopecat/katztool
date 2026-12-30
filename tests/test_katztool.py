import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import katztool as k


def g(cwd, *a):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *a], cwd=cwd,
                   check=True, capture_output=True)


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.game = self.tmp / "Octo WoW"
        (self.game / "interface/addons").mkdir(parents=True)  # odd case on purpose
        (self.game / "WoW.exe").touch()
        self.m = k.Manager(self.game)

    def repo(self, name, files):
        r = self.tmp / "src" / name
        r.mkdir(parents=True)
        g(r, "init", "-q", "-b", "main")
        self.commit(r, files, "first")
        return r

    def commit(self, r, files, msg):
        for f, text in files.items():
            (r / f).parent.mkdir(parents=True, exist_ok=True)
            (r / f).write_text(text)
        g(r, "add", "-A")
        g(r, "commit", "-qm", msg)

    def one(self):
        [e] = self.m.scan()
        return self.m.check(e)


TOC = "## Interface: 11200\n## Title: |cff00ff00Foo|r\n## Version: 1\n"


class Tests(Base):
    def test_folder(self):
        for p in (self.game, self.game / "interface", self.game / "interface/addons"):
            self.assertEqual(k.Manager(p).addons, self.game / "interface/addons")
        with self.assertRaises(k.KatzError):
            k.Manager(self.tmp)

    def test_urls(self):
        self.assertEqual(k.parse_url("https://github.com/a/b/tree/dev/x"), ("https://github.com/a/b", "dev/x"))
        self.assertEqual(k.parse_url("https://github.com/a/b.git"), ("https://github.com/a/b.git", None))
        self.assertEqual(k.parse_url("https://github.com/a/b/releases"), ("https://github.com/a/b", None))
        self.assertEqual(k.parse_url("git@github.com:a/b.git")[0], "git@github.com:a/b.git")
        for bad in ("--upload-pack=x", "ext::sh -c id", "hello"):
            with self.assertRaises(k.KatzError):
                k.parse_url(bad)

    def test_update_and_rollback(self):
        r = self.repo("Foo-master", {"Foo.toc": TOC, "Foo-tbc.toc": "## Interface: 20400\n", "a.lua": "1"})
        self.assertEqual(self.m.install(str(r)), (["Foo"], []))
        e = self.one()
        self.assertEqual((e.name, e.title, e.status), ("Foo", "Foo", k.CURRENT))
        self.commit(r, {"a.lua": "2"}, "second")
        e = self.one()
        self.assertEqual(e.status, k.UPDATE)
        self.assertIn("second", e.changes[0])
        self.assertEqual(k.update_many(self.m, [e]), (["Foo"], []))
        lua = self.m.addons / "Foo/a.lua"
        self.assertEqual(lua.read_text(), "2")
        e = self.one()
        self.assertTrue(e.can_rollback)
        self.m.rollback(e)
        self.assertEqual(lua.read_text(), "1")
        self.assertEqual(self.one().status, k.UPDATE)

    def test_ignore_update(self):
        r = self.repo("Foo", {"Foo.toc": TOC, "a.lua": "1"})
        self.m.install(str(r))
        self.commit(r, {"a.lua": "2"}, "second")
        self.assertEqual(self.m.ignore(self.one()).status, k.IGNORED)
        e = self.one()  # still ignored after a fresh scan and fetch
        self.assertEqual(e.status, k.IGNORED)
        self.assertEqual(k.update_many(self.m, [e]), ([], []))
        self.assertEqual(self.m.ignore(e, False).status, k.UPDATE)
        self.m.ignore(e)
        self.commit(r, {"a.lua": "3"}, "third")
        self.assertEqual(self.one().status, k.UPDATE)

    def test_local_edits_kept(self):
        r = self.repo("Foo", {"Foo.toc": TOC, "a.lua": "1"})
        self.m.install(str(r))
        self.commit(r, {"a.lua": "2"}, "second")
        lua = self.m.addons / "Foo/a.lua"
        lua.write_text("mine")
        e = self.one()
        self.assertEqual(e.status, k.MODIFIED)
        with self.assertRaises(k.KatzError):
            self.m.update(e)
        self.assertEqual(lua.read_text(), "mine")
        self.m.update(e, force=True)
        self.assertEqual(lua.read_text(), "2")
        self.assertIn("katztool", k.git("stash", "list", cwd=e.repo))

    def test_rewritten_history(self):
        r = self.repo("Foo", {"Foo.toc": TOC, "a.lua": "1"})
        self.m.install(str(r))
        (r / "a.lua").write_text("2")
        g(r, "commit", "-qam", "new", "--amend")
        e = self.one()
        self.assertEqual(e.status, k.DIVERGED)
        self.m.update(e, force=True)
        self.assertEqual(self.one().status, k.CURRENT)

    def test_multi_addon_repo(self):
        r = self.repo("Pack", {"AddOns/A/A.toc": TOC, "AddOns/B/B.toc": TOC,
                               "AddOns/B-tbc/B-tbc.toc": "## Interface: 20400\n"})
        self.assertEqual(self.m.install(str(r))[0], ["A", "B"])
        g(r, "rm", "-rq", "AddOns/A")
        self.commit(r, {"AddOns/C/C.toc": TOC}, "swap")
        self.m.update(self.one())
        e = self.one()
        self.assertEqual([f.name for f in e.folders], ["B", "C"])
        self.m.remove(e)
        self.assertEqual(list(self.m.addons.iterdir()), [])
        self.assertEqual(len(list(self.m.backups.iterdir())), 1)

    def test_replace_backs_up(self):
        old = self.m.addons / "foo"
        old.mkdir()
        (old / "foo.toc").write_text(TOC)
        [e] = self.m.scan()
        self.assertEqual(e.status, k.UNTRACKED)
        r = self.repo("Foo", {"Foo.toc": TOC})
        with self.assertRaises(FileExistsError):
            self.m.install(str(r))
        self.assertTrue(old.exists())
        self.m.install(str(r), replace=True)
        self.assertEqual(self.one().status, k.CURRENT)
        [b] = self.m.backups.iterdir()
        self.assertTrue((b / "foo.toc").exists())

    def test_bad_repo_leaves_nothing(self):
        r = self.repo("Nope", {"README": "x"})
        with self.assertRaises(k.KatzError):
            self.m.install(str(r))
        self.assertEqual(list(self.m.addons.iterdir()), [])
        self.assertEqual([p.name for p in self.m.store.iterdir()], ["repos"])

    def test_dev_symlink_not_deleted(self):
        r = self.repo("Foo", {"Foo.toc": TOC})
        (self.m.addons / "Foo").symlink_to(r)
        self.m.remove(self.m.scan()[0])
        self.assertTrue((r / "Foo.toc").exists())
        self.assertFalse((self.m.addons / "Foo").is_symlink())


if __name__ == "__main__":
    unittest.main()
