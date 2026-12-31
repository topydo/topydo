# Topydo - A todo.txt client written in Python.
# Copyright (C) 2014 - 2015 Bram Schoenmakers <bram@topydo.org>
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.

import ctypes
import errno
import itertools
import os
import unittest
import zlib
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from topydo.commands import ArchiveCommand as archive_mod
from topydo.commands.ArchiveCommand import ArchiveCommand
from topydo.commands.RevertCommand import RevertCommand
from topydo.lib.ChangeSet import ChangeSet
from topydo.lib.Config import config
from topydo.lib.TodoFile import TodoFile
from topydo.lib.TodoList import TodoList

from .command_testcase import CommandTest
from .facilities import load_file_to_todolist

TODO_INIT = "Open archive review\nx 2020-01-02 Done\n"
TODO_ACTIVE = "Open archive review\n"
DONE_INIT = "x 2020-01-01 Earlier\n"
DONE_ARCHIVED = "x 2020-01-01 Earlier\nx 2020-01-02 Done\n"


def _patch_todo_write(p_kind):
    def fake_write(self, _todos):
        if p_kind == 'eacces':
            raise PermissionError(errno.EACCES, "Locked", self.path)
        with open(self.path, 'w', encoding='utf-8'):
            if p_kind == 'write':
                raise OSError(errno.ENOSPC, "No space left on device")
        raise OSError(errno.ENOSPC, "No space left on device")

    return patch.object(TodoFile, "write", fake_write)


def _patch_backup_write(p_bytes=None):
    def fake_write(p_cs):
        if p_bytes is not None:
            p_cs.json_file.seek(0)
            p_cs.json_file.truncate()
            p_cs.json_file.write(p_bytes)
            p_cs.json_file.flush()
        raise OSError(errno.ENOSPC, "Disk full")

    return patch.object(ChangeSet, "_write", fake_write)


class ArchiveCommandTest(CommandTest):
    def test_archive(self):
        todolist = load_file_to_todolist("test/data/ArchiveCommandTest.txt")
        archive = TodoList([])
        command = ArchiveCommand(todolist, archive)
        command.execute()
        command.execute_post_archive_actions()

        self.assertTrue(todolist.dirty)
        self.assertTrue(archive.dirty)
        self.assertEqual(todolist.print_todos(), "(C) Active")
        self.assertEqual(
            archive.print_todos(),
            "x 2014-10-19 Complete\nx 2014-10-20 Another one complete",
        )


class ArchiveCLITest(CommandTest):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        clock = patch(
            "topydo.lib.ChangeSet.time.time",
            side_effect=itertools.count(1000).__next__,
        )
        clock.start()
        self.addCleanup(clock.stop)
        os.chdir(directory.name)
        self.todo = Path("todo.txt")
        self.done = Path("done.txt")
        self.reset_files(p_conf="[topydo]\n")

    def reset_files(
        self, p_todo=TODO_INIT, p_done=DONE_INIT, p_conf=None,
        p_unlink=(".todo.bak",),
    ):
        for path, data in ((self.todo, p_todo), (self.done, p_done)):
            if data is None:
                if path.exists():
                    path.unlink()
            elif isinstance(data, bytes):
                path.write_bytes(data)
            else:
                path.write_text(data, encoding="utf-8")
        if p_conf is not None:
            Path("test.conf").write_text(p_conf, encoding="utf-8")
        for name in p_unlink:
            target = Path(name)
            if target.exists():
                target.unlink()

    def run_cli(self, *args):
        from topydo.ui.cli.CLI import CLIApplication

        with patch("sys.argv", ["topydo", "-c", "test.conf", *args]):
            CLIApplication().run()

    def run_cli_quiet(self, *args):
        with patch("sys.stdout"):
            self.run_cli(*args)

    def assert_files(
        self, p_todo, p_done=None, todo_path=None, done_path=None
    ):
        todo = todo_path or self.todo
        done = done_path or self.done
        self.assertEqual(todo.read_text(encoding="utf-8"), p_todo)
        if p_done is not None:
            self.assertEqual(done.read_text(encoding="utf-8"), p_done)

    def snapshot(self):
        return {p: p.read_bytes() for p in Path.cwd().iterdir() if p.is_file()}

    def assert_cli_fails(self, *args, msg=None, unchanged=True):
        before = self.snapshot()
        with patch("sys.stderr", StringIO()) as log, self.assertRaises(
            SystemExit
        ) as exc:
            self.run_cli(*args)
        self.assertEqual(exc.exception.code, 1)
        out = log.getvalue()
        self.assertTrue(out)
        if msg:
            msgs = (msg,) if isinstance(msg, str) else msg
            for item in msgs:
                self.assertIn(item, out)
        if unchanged:
            self.assertEqual(self.snapshot(), before)

    def assert_cli_raises(self, p_exc, *args, silent=True):
        with patch("sys.stdout", StringIO()) as out, self.assertRaises(p_exc):
            self.run_cli(*args)
        if silent:
            self.assertEqual(out.getvalue(), "")

    def test_manual_archive_and_flags(self):
        self.run_cli("archive")
        self.run_cli("archive")
        self.assert_files(TODO_ACTIVE, DONE_ARCHIVED)

        self.reset_files(p_unlink=())
        self.run_cli("-a", "-d", "other.txt", "archive")
        self.assert_files(TODO_ACTIVE, DONE_INIT)
        self.assertEqual(
            Path("other.txt").read_text(encoding="utf-8"),
            "x 2020-01-02 Done\n",
        )

    def test_no_final_newline_and_disabled_backup(self):
        self.reset_files(
            p_done=b"x 2020-01-01 Earlier",
            p_conf="[topydo]\nbackup_count = 0\n",
        )
        self.run_cli("archive")
        self.assert_files(TODO_ACTIVE, DONE_ARCHIVED)
        self.assertFalse(Path(".todo.bak").exists())

        self.reset_files(p_unlink=())
        Path(".todo.bak").mkdir()
        self.run_cli("archive")
        self.assert_files(TODO_ACTIVE, DONE_ARCHIVED)

    def test_archive_backup_and_keep_sorted(self):
        Path("test.conf").write_text(
            "[sort]\nkeep_sorted = 1\n", encoding="utf-8"
        )
        self.run_cli("archive")
        self.assert_files(TODO_ACTIVE, DONE_ARCHIVED)
        with patch("sys.stdout", StringIO()) as out:
            self.run_cli("revert")
        self.assertIn("Reverted to state before: archive", out.getvalue())
        self.assert_files(TODO_INIT, DONE_INIT)

    def test_empty_archive_filename_uses_working_directory(self):
        Path("test.conf").write_text(
            "[topydo]\narchive_filename =\n", encoding="utf-8"
        )
        Path("other").mkdir()
        todo = self.todo.rename("other/todo.txt")
        for flags in ([], ["-a"]):
            with self.subTest(flags):
                self.run_cli_quiet(*flags, "-t", str(todo), "archive")
                self.assert_files(TODO_ACTIVE, DONE_ARCHIVED, todo)
                self.run_cli_quiet(*flags, "-t", str(todo), "revert")
                self.assert_files(TODO_INIT, DONE_INIT, todo)

    def test_multistep_revert_after_manual_archive(self):
        for raw in (
            b"x 2020-01-01 Earlier\n",
            b"\nx 2020-01-01 Earlier   \n",
            b"  x 2020-01-01 Earlier\r\n",
        ):
            with self.subTest(raw=raw):
                self.reset_files(p_done=raw)
                self.run_cli_quiet("-a", "archive")
                self.run_cli_quiet("-a", "add", "Later")
                self.run_cli_quiet("-a", "revert")
                self.run_cli_quiet("-a", "revert")
                self.assert_files(TODO_INIT, DONE_INIT)

    def test_revert_wrong_archive_path_and_ordering(self):
        self.run_cli_quiet("-d", "other.txt", "archive")
        self.assert_cli_fails("revert", msg="Archive has changed")
        self.run_cli_quiet("do", "1")
        self.assert_cli_fails(
            "-d", "other.txt", "revert", "2", msg="Revert newer changes"
        )
        self.run_cli_quiet("revert")
        self.run_cli_quiet("-d", "other.txt", "revert")
        self.assert_files(TODO_INIT, DONE_INIT)
        self.assertEqual(Path("other.txt").read_bytes(), b"")

        Path("test.conf").write_text(
            "[topydo]\narchive_filename =\n", encoding="utf-8"
        )
        self.run_cli_quiet("add", "Added")
        self.run_cli_quiet("archive")
        self.assert_cli_fails(
            "revert", "2", msg="Revert the manual archive first."
        )
        self.run_cli_quiet("revert")
        self.run_cli_quiet("revert")
        self.assert_files(TODO_INIT, DONE_INIT)

    def test_revert_zero_deleted_todo_and_none_todolist(self):
        self.run_cli_quiet("-a", "archive")
        self.assert_cli_fails("-a", "revert", "0", msg="out range")

        self.todo.unlink()
        self.run_cli_quiet("revert", "1")
        self.assert_files(TODO_INIT, DONE_INIT)

        self.run_cli("archive")
        config("test.conf")
        snap = self.snapshot()
        out, err = [], []
        res = RevertCommand(["1"], None, out.append, err.append).execute()
        self.assertIs(res, False)
        self.assertEqual(out, [])
        self.assertTrue(err)
        self.assertEqual(self.snapshot(), snap)
        self.run_cli_quiet("revert")
        self.assert_files(TODO_INIT, DONE_INIT)

        # Ordinary non-manual-archive revert 0 keeps upstream behavior.
        self.reset_files(p_todo="Open\n", p_done=DONE_INIT)
        self.run_cli_quiet("-a", "add", "First")
        self.run_cli_quiet("-a", "add", "Second")
        self.run_cli_quiet("-a", "revert", "0")
        self.assertEqual(self.todo.read_text(encoding="utf-8"), "Open\n")

    def test_initialized_dependency_graph_cleanup_and_revert(self):
        deps = (
            "x 2016-01-02 Parent id:1\nChild p:1\n"
            "Active id:4\nx 2025-01-02 Other p:4\n"
        )
        self.todo.write_text(deps, encoding="utf-8")
        config("test.conf")
        todolist = TodoList(deps.splitlines())
        self.assertEqual(len(todolist.parents(todolist.todo(2))), 1)
        self.assertIsNot(ArchiveCommand([], todolist).execute(), False)
        self.assertEqual(todolist.print_todos(), "Child\nActive")
        self.assertEqual(todolist.parents(todolist.todo(1)), [])
        self.assertEqual(
            self.done.read_text(encoding="utf-8"),
            DONE_INIT + "x 2016-01-02 Parent\nx 2025-01-02 Other\n",
        )
        self.todo.write_text(todolist.print_todos() + "\n", encoding="utf-8")
        self.run_cli_quiet("-a", "revert")
        self.assert_files(deps, DONE_INIT)

    def test_failed_backup_and_help_arguments(self):
        for existing in (True, False):
            if not existing:
                self.done.unlink()
            with self.subTest(existing), patch(
                "topydo.lib.ChangeSet.ChangeSet.__init__",
                side_effect=OSError("Cannot create backup"),
            ):
                self.assert_cli_fails("archive")
        self.done.write_text(DONE_INIT, encoding="utf-8")
        for args, msgs in (
            (["help", "archive"], ("Synopsis: archive", "-d <FILE>", "-a")),
            (["archive", "help"], ("Synopsis: archive", "revert")),
            (["archive", "1"], ("Synopsis: archive",)),
        ):
            with self.subTest(args):
                self.assert_cli_fails(*args, msg=msgs)
        self.assertFalse(Path(".todo.bak").exists())

    def test_invalid_destinations_and_corrupt_backup(self):
        dests = ["./todo.txt", "missing/done.txt", ".", ".todo.bak"]
        if os.name == 'nt':
            ext_bak = "\\\\?\\" + str(Path(".todo.bak").resolve())
            dests.extend([
                ".todo.bak.", "bad:name.txt", "nul.txt", ext_bak, "\\\\.\\NUL",
            ])
            ext_todo = "\\\\?\\" + str(self.todo.resolve())
            self.assert_cli_fails("-t", ext_todo, "-d", ".todo.bak", "archive")
        for dest in dests:
            with self.subTest(dest=dest):
                self.assert_cli_fails("-d", dest, "archive")

        Path("test.conf").write_text(
            "[topydo]\nbackup_count = 1\n", encoding="utf-8"
        )
        payloads = (
            b"Unrelated data",
            zlib.compress(b"{"),
            zlib.compress(b'{"index": [123]}'),
            zlib.compress(b'{"index": null}'),
        )
        for existing in (True, False):
            if not existing and self.done.exists():
                self.done.unlink()
            for raw in payloads:
                Path(".todo.bak").write_bytes(raw)
                with self.subTest(existing=existing, raw=raw):
                    self.assert_cli_fails("archive")

    def test_manual_undo_defers_archive_and_backup_until_todo_written(self):
        cases = (
            ("eacces", ["-a", "revert"], ["-a", "revert"], "[topydo]\n"),
            ("write", ["-a", "revert"], ["-a", "revert", "1"], "[topydo]\n"),
            ("close", ["-a", "revert", "1"], ["-a", "revert", "1"],
             "[topydo]\narchive_filename =\n"),
        )
        for kind, fail_cmd, retry_cmd, conf in cases:
            with self.subTest(kind=kind):
                self.reset_files(p_conf=conf)
                self.run_cli("-a", "archive")
                bak_before = Path(".todo.bak").read_bytes()
                with _patch_todo_write(kind):
                    self.assert_cli_raises(OSError, *fail_cmd)
                self.assertEqual(
                    self.done.read_text(encoding="utf-8"), DONE_ARCHIVED
                )
                self.assertEqual(Path(".todo.bak").read_bytes(), bak_before)
                self.run_cli_quiet(*retry_cmd)
                self.assert_files(TODO_INIT, DONE_INIT)

    def test_deleted_todo_and_chain_recovery_do_not_erase_backup(self):
        self.run_cli("-a", "archive")
        bak_before = Path(".todo.bak").read_bytes()
        self.todo.unlink()
        with _patch_todo_write("eacces"):
            self.assert_cli_raises(OSError, "-a", "revert", "1")
        self.assertEqual(self.done.read_text(encoding="utf-8"), DONE_ARCHIVED)
        self.assertEqual(Path(".todo.bak").read_bytes(), bak_before)
        self.run_cli_quiet("-a", "revert", "1")
        self.assert_files(TODO_INIT, DONE_INIT)

        with _patch_todo_write("write"):
            self.assert_cli_raises(OSError, "-a", "archive", silent=False)
        self.assertEqual(self.todo.stat().st_size, 0)
        with _patch_todo_write("write"):
            self.assert_cli_raises(OSError, "-a", "revert", "1")
        self.run_cli_quiet("-a", "revert", "1")
        self.assert_files(TODO_INIT, DONE_INIT)

    def test_undo_done_and_backup_delete_failures_remain_retryable(self):
        self.run_cli("-a", "archive")
        orig_write = archive_mod._write_bytes
        calls = [0]

        def fail_once(p_handle, p_data):
            calls[0] += 1
            if calls[0] == 1:
                p_handle.seek(0)
                p_handle.write(b"PARTI")
                p_handle.flush()
                raise OSError(errno.ENOSPC, "Disk full")
            return orig_write(p_handle, p_data)

        with patch.object(archive_mod, "_write_bytes", side_effect=fail_once):
            self.assert_cli_raises(OSError, "-a", "revert")
        self.assert_files(TODO_INIT, DONE_ARCHIVED)
        self.run_cli_quiet("-a", "revert", "1")
        self.assert_files(TODO_INIT, DONE_INIT)

        for partial in (False, True):
            with self.subTest(partial=partial):
                self.reset_files()
                self.run_cli_quiet("-a", "add", "Prior")
                self.run_cli("-a", "archive")
                with _patch_backup_write(b"x\x9cBAD" if partial else None):
                    self.assert_cli_raises(OSError, "-a", "revert")
                self.assertEqual(
                    self.done.read_text(encoding="utf-8"), DONE_ARCHIVED
                )
                self.run_cli_quiet("-a", "revert", "1")
                self.run_cli_quiet("-a", "revert")
                self.assert_files(TODO_INIT, DONE_INIT)

        self.run_cli("-a", "archive")
        config("test.conf")
        snap = self.snapshot()
        todolist = TodoList(TODO_ACTIVE.splitlines())
        out_msgs, err_msgs = [], []
        with _patch_backup_write(b"x\x9cBAD"):
            res = RevertCommand(
                [], todolist, out_msgs.append, err_msgs.append
            ).execute()
        self.assertIs(res, False)
        self.assertEqual(out_msgs, [])
        self.assertTrue(err_msgs)
        self.assertEqual(todolist.print_todos(), TODO_ACTIVE.strip())
        self.assertEqual(self.snapshot(), snap)

    def test_redo_corrupt_backup_and_archive_todo_write_failures(self):
        self.run_cli_quiet("-a", "add", "Prior")
        self.run_cli_quiet("-a", "archive")
        self.run_cli_quiet("-a", "revert")
        before = self.snapshot()
        with _patch_backup_write(b"x\x9cCORRUPT"):
            self.assert_cli_fails("-a", "archive")
        self.assertEqual(self.snapshot(), before)
        self.run_cli("-a", "archive")
        self.run_cli_quiet("-a", "revert")
        self.run_cli_quiet("-a", "revert")
        self.assert_files(TODO_INIT, DONE_INIT)

        for bc, existing in ((5, True), (0, True), (0, False)):
            with self.subTest(backup_count=bc, existing=existing):
                self.reset_files(
                    p_done=DONE_INIT if existing else None,
                    p_conf=f"[topydo]\nbackup_count = {bc}\n",
                )
                snap = self.snapshot()
                with _patch_todo_write("eacces"):
                    self.assert_cli_raises(
                        OSError, "-a", "archive", silent=False
                    )
                self.assertEqual(self.snapshot(), snap)
                self.run_cli("-a", "archive")
                expected_done = (
                    DONE_ARCHIVED if existing else "x 2020-01-02 Done\n"
                )
                self.assert_files(TODO_ACTIVE, expected_done)

        self.reset_files(
            p_conf="[topydo]\nbackup_count = 0\n", p_unlink=()
        )
        with _patch_todo_write("write"):
            self.assert_cli_raises(OSError, "-a", "archive", silent=False)
        self.assertEqual(self.done.read_text(encoding="utf-8"), DONE_ARCHIVED)

    def test_interactive_revert_retry_and_partial_transaction_abort(self):
        from topydo.ui.CLIApplicationBase import CLIApplicationBase

        class _App(CLIApplicationBase):
            def __init__(self):
                super().__init__()
                self.do_archive = False
                self.todofile = TodoFile("todo.txt")
                self.todolist = TodoList(self.todofile.read())

        config("test.conf")
        app = _App()
        self.assertTrue(app._execute(ArchiveCommand, []))
        app._post_execute()

        with patch("sys.stdout", StringIO()) as out, \
                _patch_todo_write("eacces"), self.assertRaises(OSError):
            self.assertTrue(app._execute(RevertCommand, []))
            app._post_execute()
        self.assertEqual(out.getvalue(), "")
        self.assertFalse(app.todolist.dirty)
        self.assertFalse(app.todolist.archive_handled)
        self.assertEqual(app.todolist.print_todos(), TODO_ACTIVE.strip())
        with patch("sys.stdout"):
            self.assertTrue(app._execute(RevertCommand, []))
            app._post_execute()
        self.assert_files(TODO_INIT, DONE_INIT)

        self.run_cli_quiet("-a", "add", "Extra")
        self.run_cli_quiet("-a", "archive")
        app = _App()
        app.todolist.add("x 2020-01-03 Done2")
        self.assertTrue(app._execute(ArchiveCommand, []))
        app._post_execute()
        snap = self.snapshot()
        out_msgs, err_msgs = [], []
        app._backup(RevertCommand)
        cmd1 = RevertCommand(
            ["1"], app.todolist, out_msgs.append, err_msgs.append
        )
        self.assertIsNot(cmd1.execute(), False)
        cmd2 = RevertCommand(
            ["2"], app.todolist, out_msgs.append, err_msgs.append
        )
        self.assertIs(cmd2.execute(), False)
        self.assertEqual(out_msgs, [])
        self.assertIn("Revert the manual archive first.", err_msgs)
        self.assertFalse(app.todolist.dirty)
        self.assertFalse(app.todolist.archive_handled)
        self.assertEqual(self.snapshot(), snap)

    def test_dependency_extra_whitespace_archive_undo_and_partial_recovery(
        self,
    ):
        layouts = (
            "x Parent  id:1\nChild p:1\n",
            "x Parent id:1\np:1 Child\n",
            "x Parent id:1\nChild  p:1\n",
            "x Parent\tid:1\nChild p:1\n",
        )
        for text in layouts:
            with self.subTest(text=text):
                self.reset_files(p_todo=text)
                self.run_cli_quiet("-a", "archive")
                self.run_cli_quiet("-a", "revert")
                self.assert_files(text, DONE_INIT)

        partial_deps = "Open task\nx Parent  id:1\nChild p:1\n"
        self.reset_files(p_todo=partial_deps)

        def partial_write(p_self, _data):
            Path(p_self.path).write_bytes(b"Op")
            raise OSError(errno.ENOSPC, "partial")

        with patch.object(TodoFile, "write", partial_write):
            self.assert_cli_raises(OSError, "-a", "archive", silent=False)
        self.run_cli_quiet("-a", "revert", "1")
        self.assert_files(partial_deps, DONE_INIT)

        self.run_cli("-a", "archive")
        with self.done.open("ab") as stream:
            stream.write(b"x External\n")
        self.assert_cli_fails("-a", "revert", msg="Archive has changed")
        self.assert_cli_fails("-a", "revert", "1", msg="Archive has changed")

    def test_malformed_backup_records_and_normal_undo_parity(self):
        Path(".todo.bak").write_bytes(zlib.compress(b'{"other": null}'))
        self.assert_cli_fails("-a", "archive", msg="Invalid backup file.")

        self.todo.write_text("Open\n", encoding="utf-8")
        Path(".todo.bak").write_bytes(zlib.compress(b'{"other": null}'))
        self.run_cli_quiet("-a", "add", "Later")
        self.run_cli_quiet("-a", "revert")
        self.assert_files("Open\n", DONE_INIT)

        bad_snap = zlib.compress(
            b'{"index": [["1000", "abc"]], '
            b'"1000": [["Open\\n"], [123], "archive"]}'
        )
        Path(".todo.bak").write_bytes(bad_snap)
        self.assert_cli_fails("-a", "revert", "1", msg="no archive snapshot")

    def test_unreadable_vs_absent_and_windows_exclusive_lock(self):
        self.assertIs(
            archive_mod._read_state("missing.txt"), archive_mod._ABSENT
        )
        with patch("builtins.open", side_effect=PermissionError("locked")):
            self.assertIs(
                archive_mod._read_state("todo.txt"), archive_mod._UNREADABLE
            )
        self.assertFalse(
            archive_mod._todo_unchanged(
                "todo.txt", archive_mod._UNREADABLE, None, PermissionError()
            )
        )

        # Partial write + unreadable must NEVER discard backup or done.txt.
        def partial_then_locked(p_self, _data):
            Path(p_self.path).write_bytes(b"Op")
            raise PermissionError(errno.EACCES, "locked", p_self.path)

        with patch.object(TodoFile, "write", partial_then_locked), \
                patch.object(
                    archive_mod, "_read_state",
                    return_value=archive_mod._UNREADABLE,
                ):
            self.assert_cli_raises(
                PermissionError, "-a", "archive", silent=False
            )
        self.assertEqual(self.done.read_text(encoding="utf-8"), DONE_ARCHIVED)
        self.run_cli_quiet("-a", "revert", "1")
        self.assert_files(TODO_INIT, DONE_INIT)

        if os.name != 'nt':
            return
        from ctypes import wintypes as w
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        create = kernel.CreateFileW
        create.restype = w.HANDLE
        create.argtypes = [
            w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE,
        ]
        close = kernel.CloseHandle
        close.argtypes = [w.HANDLE]
        orig_write = TodoFile.write

        for share in (0, 1):
            with self.subTest(share=share):
                self.reset_files()
                handle = [None]

                def lock_write(p_self, p_data, p_share=share, p_h=handle):
                    p_h[0] = create(
                        p_self.path, 0x80000000, p_share, None, 3, 0, None
                    )
                    if p_h[0] == ctypes.c_void_p(-1).value:
                        raise ctypes.WinError(ctypes.get_last_error())
                    orig_write(p_self, p_data)

                try:
                    with patch.object(TodoFile, "write", lock_write):
                        self.assert_cli_raises(
                            PermissionError, "-a", "archive", silent=False
                        )
                finally:
                    if handle[0] is not None:
                        close(handle[0])
                self.assert_files(TODO_INIT, DONE_INIT)
                self.assertFalse(Path(".todo.bak").exists())
                self.run_cli("-a", "archive")
                self.assert_files(TODO_ACTIVE, DONE_ARCHIVED)
                self.run_cli_quiet("-a", "revert")
                self.assert_files(TODO_INIT, DONE_INIT)

    def test_manual_archive_destination_binding_and_equivalent_paths(self):
        todo_text = "open task\nx Daily review\n"
        done_text = "x Daily review\n"
        custom = Path("custom.done.txt")
        Path("test.conf").write_text(
            "[topydo]\narchive_filename =\n", encoding="utf-8"
        )

        def seed_custom():
            self.reset_files(
                todo_text, done_text, p_unlink=(".todo.bak", "custom.done.txt")
            )
            self.run_cli("-a", "-d", "custom.done.txt", "archive")

        # Exact wrong-path equal-content case (both plain and numbered revert).
        for rev in (["revert"], ["revert", "1"]):
            with self.subTest(recovery=rev):
                seed_custom()
                for bad in (["revert"], ["revert", "1"]):
                    self.assert_cli_fails(
                        "-a", *bad, msg="Archive has changed"
                    )
                self.run_cli_quiet("-a", "-d", "custom.done.txt", *rev)
                self.assert_files(todo_text, done_text)
                self.assertEqual(custom.read_bytes(), b"")

        # Reverse wrong-path equal-content case: default archive, custom -d.
        self.reset_files(todo_text, None)
        custom.write_text(done_text, encoding="utf-8")
        self.run_cli("-a", "archive")
        for rev in (["revert"], ["revert", "1"]):
            self.assert_cli_fails(
                "-a", "-d", "custom.done.txt", *rev, msg="Archive has changed"
            )
        self.run_cli_quiet("-a", "revert")
        self.assert_files(todo_text, done_text, done_path=custom)
        self.assertEqual(self.done.read_bytes(), b"")

        # Equivalent paths (relative, .., absolute, hardlink, Windows forms).
        Path("sub").mkdir()
        abs_c = str(custom.resolve())
        fwd_c = abs_c.replace("\\", "/")
        equivs = ["./custom.done.txt", "sub/../custom.done.txt", abs_c, fwd_c]
        if os.name == 'nt':
            equivs.extend([
                "CUSTOM.DONE.TXT",
                "\\\\?\\" + abs_c,
                "\\\\.\\" + abs_c,
                "//?/" + fwd_c,
            ])
        for alt in equivs:
            with self.subTest(equiv=alt):
                seed_custom()
                self.run_cli_quiet("-a", "-d", alt, "revert")
                self.assert_files(todo_text, done_text)
                self.assertEqual(custom.read_bytes(), b"")

        # Hardlink equivalent path and missing-destination fail-closed guard.
        seed_custom()
        os.link(custom, "hl.done.txt")
        self.run_cli_quiet("-a", "-d", "hl.done.txt", "revert")
        self.assert_files(todo_text, done_text)
        self.assertEqual(custom.read_bytes(), b"")

        no_dest = zlib.compress(
            b'{"index": [["1000", "abc"]], '
            b'"1000": [["open task\\nx Daily review\\n"], ["\\n"], "archive"]}'
        )
        Path(".todo.bak").write_bytes(no_dest)
        self.assert_cli_fails("-a", "revert", "1", msg="no archive snapshot")

    def test_manual_archive_unicode_line_separators(self):
        Path("test.conf").write_text(
            "[topydo]\narchive_filename =\n", encoding="utf-8"
        )
        custom = Path("custom.done.txt")
        cases = (
            ("open", "Review{0}memo\nx ok\n", "x old\n",
             "Review{0}memo\n", "x old\nx ok\n"),
            ("done", "Review\nx ok{0}details\n", "x old\n",
             "Review\n", "x old\nx ok{0}details\n"),
            ("prev", "Review\nx ok\n", "x prev{0}notes\n",
             "Review\n", "x prev{0}notes\nx ok\n"),
        )
        for sep in ("\u2028", "\u2029"):
            for name, todo_t, done_t, mid_t, mid_d in cases:
                for rev in (["revert"], ["revert", "1"]):
                    with self.subTest(sep=repr(sep), case=name, rev=rev):
                        t0, d0 = todo_t.format(sep), done_t.format(sep)
                        self.reset_files(p_todo=t0, p_done=None)
                        custom.write_text(d0, encoding="utf-8")
                        self.run_cli("-a", "-d", "custom.done.txt", "archive")
                        self.assert_files(
                            mid_t.format(sep), mid_d.format(sep),
                            done_path=custom,
                        )
                        self.run_cli_quiet("-a", "-d", "custom.done.txt", *rev)
                        self.assert_files(t0, d0, done_path=custom)


if __name__ == '__main__':
    unittest.main()
