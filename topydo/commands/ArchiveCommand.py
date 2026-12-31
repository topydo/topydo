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

import io
import os
import stat
from contextlib import ExitStack, suppress
from pathlib import PureWindowsPath

from topydo.lib.ChangeSet import ChangeSet, get_backup_path
from topydo.lib.Command import Command
from topydo.lib.Config import config
from topydo.lib.TodoList import TodoList
from topydo.lib.TodoListBase import TodoListBase

_ABSENT = object()
_UNREADABLE = object()


def _canonical_path(p_path):
    path = os.path.realpath(p_path)
    if os.name == 'nt' and path.upper().startswith('\\\\?\\UNC\\'):
        path = '\\\\' + path[8:]
    elif os.name == 'nt' and path.startswith(('\\\\?\\', '\\\\.\\')):
        path = path[4:]
    return os.path.normcase(path)


def _check_archive_name(p_path):
    if p_path.endswith(('/', os.sep)):
        raise ValueError("Invalid archive filename.")
    if os.name != 'nt':
        return
    tail = os.path.splitdrive(p_path)[1]
    parts = [p for p in tail.replace('/', '\\').split('\\') if p]
    is_res = getattr(
        os.path, 'isreserved', lambda s: PureWindowsPath(s).is_reserved()
    )
    if not parts or ':' in tail or any(
        p not in ('.', '..') and (p.endswith(('.', ' ')) or is_res(p))
        for p in parts
    ):
        raise ValueError("Invalid archive filename.")


def _same_path(p_left, p_right):
    if _canonical_path(p_left) == _canonical_path(p_right):
        return True
    with suppress(OSError):
        return (
            os.path.exists(p_left)
            and os.path.exists(p_right)
            and os.path.samefile(p_left, p_right)
        )
    return False


def _validate_paths(p_require_archive=False, p_require_todo=True):
    todo, archive = config().todotxt(), config().archive() or 'done.txt'
    backup = get_backup_path()
    use_bak = config().backup_count() > 0 or p_require_archive
    _check_archive_name(archive)
    if p_require_archive and not os.path.lexists(archive):
        raise FileNotFoundError(
            "Archive has changed. Check the archive path with -d."
        )
    for path in (archive, todo):
        parent = os.path.dirname(path)
        if not os.path.lexists(path) and parent and not os.path.isdir(parent):
            raise FileNotFoundError("Directory does not exist: " + parent)
    checked = [todo, archive] + ([backup] if use_bak else [])
    if not all(os.path.isfile(p) for p in checked if os.path.lexists(p)):
        raise ValueError("Todo, archive and backup must be regular files.")
    pairs = [(todo, archive), (archive, backup)] + (
        [(todo, backup)] if use_bak else []
    )
    if any(_same_path(a, b) for a, b in pairs):
        raise ValueError("Todo, archive and backup must be separate.")
    if p_require_todo or os.path.lexists(todo):
        with open(todo, 'r+b') as fh:
            return archive, (fh.read(), _stat_sig(fh.fileno()))
    return archive, (_ABSENT, None)


def _check_open_file(p_handle, p_other=None):
    if not stat.S_ISREG(os.fstat(p_handle.fileno()).st_mode):
        raise ValueError("Todo, archive and backup must be regular files.")
    if p_other and os.path.sameopenfile(p_handle.fileno(), p_other.fileno()):
        raise ValueError("Todo, archive and backup must be separate.")


def _valid_record(p_rec):
    if not isinstance(p_rec, (list, tuple)) or len(p_rec) not in (3, 4):
        return False
    base = (
        isinstance(p_rec[0], list) and isinstance(p_rec[1], list)
        and all(isinstance(x, str) for x in p_rec[0] + p_rec[1])
        and isinstance(p_rec[2], str)
    )
    return base and (
        len(p_rec) == 3 or (isinstance(p_rec[3], str) and bool(p_rec[3]))
    )


def _valid_backup_dict(p_data):
    if not isinstance(p_data, dict):
        return False
    idx = p_data.get('index', [])
    if not isinstance(idx, list) or any(
        not isinstance(i, (list, tuple)) or len(i) != 2
        or not (isinstance(i[0], str) and isinstance(i[1], str))
        for i in idx
    ):
        return False
    return all(_valid_record(v) for k, v in p_data.items() if k != 'index')


def _logical_lines(p_todolist):
    """Split using universal newlines to keep U+2028/U+2029/U+0085 intact."""
    return io.StringIO(
        p_todolist.print_todos() + '\n', newline=None
    ).readlines()


class _ArchiveChangeSet(ChangeSet):
    """
    Add the resolved archive path to the usual three backup fields.

    Two archives can contain identical tasks. Undo needs the destination
    of this move to tell which copy to remove. Ordinary backups keep their
    existing format.
    """

    def __init__(self, p_todolist, p_prior, p_dest):
        super().__init__(p_todolist, p_prior, p_label=['archive'])
        self._dest = p_dest

    def _write(self):
        entry = self.backup_dict.get(self.timestamp)
        if isinstance(entry, tuple) and len(entry) == 3:
            self.backup_dict[self.timestamp] = (
                _logical_lines(self.todolist),
                _logical_lines(self.archive),
                entry[2],
                self._dest,
            )
        super()._write()


def _open_backup(p_todolist, p_prior, p_archive, p_new_bak):
    bak_path = get_backup_path()
    nonempty = not p_new_bak and os.path.getsize(bak_path) > 0
    dest = _canonical_path(p_archive.name)
    backup = _ArchiveChangeSet(p_todolist, p_prior, dest)
    try:
        _check_open_file(backup.json_file, p_archive)
        if os.path.samefile(config().todotxt(), bak_path):
            raise ValueError("Todo, archive and backup must be separate.")
        data = backup.backup_dict
        if (nonempty and not data) or not _valid_backup_dict(data):
            raise ValueError("Invalid backup file.")
        prev_bak = _ABSENT
        if not p_new_bak:
            backup.json_file.seek(0)
            prev_bak = backup.json_file.read()
    except BaseException:
        backup.close()
        raise
    return backup, prev_bak


def _write_bytes(p_handle, p_data):
    p_handle.seek(0)
    p_handle.write(p_data)
    p_handle.truncate(len(p_data))
    p_handle.flush()


def _read_state(p_path):
    try:
        with open(p_path, 'rb') as handle:
            return handle.read()
    except FileNotFoundError:
        return _ABSENT
    except OSError:
        return _UNREADABLE


def _stat_sig(p_path):
    with suppress(OSError):
        st = os.stat(p_path)
        return st.st_size, st.st_mtime_ns
    return None


def _todo_unchanged(p_todo, p_prev_todo, p_prev_stat, p_exc):
    """
    Only allow rollback when todo.txt is proven unchanged so a partial write
    never discards the backup or archive.
    """
    if p_prev_todo is _UNREADABLE:
        return False
    current = _read_state(p_todo)
    if current is not _UNREADABLE:
        return current == p_prev_todo
    if (
        isinstance(p_exc, PermissionError)
        and isinstance(p_exc.filename, (str, bytes))
        and p_prev_stat is not None
    ):
        with suppress(OSError):
            return (
                _canonical_path(os.fsdecode(p_exc.filename))
                == _canonical_path(p_todo)
                and _stat_sig(p_todo) == p_prev_stat
            )
    return False


def _restore_bytes(p_path, p_prev_bytes, p_handle=None):
    if p_prev_bytes is _ABSENT:
        _unlink(p_path)
        return True
    if p_prev_bytes is _UNREADABLE:
        return False
    try:
        if p_handle is not None and not p_handle.closed:
            p_handle.seek(0)
            if p_handle.read() != p_prev_bytes:
                _write_bytes(p_handle, p_prev_bytes)
            return True
        if _read_state(p_path) != p_prev_bytes:
            with open(p_path, 'r+b') as handle:
                _write_bytes(handle, p_prev_bytes)
        return True
    except OSError:
        return False


def _format_todos(p_todolist):
    return (p_todolist.print_todos() + '\n').replace('\n', os.linesep)


def _unlink(p_path):
    with suppress(OSError):
        os.remove(p_path)


def _reparse(p_cls, p_todolist):
    if not p_todolist.todos():
        return p_cls([])
    text = p_todolist.print_todos() + '\n'
    return p_cls(io.StringIO(text, newline=None).readlines())


def _stage_archive(p_todolist, p_previous_bytes):
    """Run the usual in-memory move on copies before changing either file."""
    raw = b'' if p_previous_bytes is _ABSENT else p_previous_bytes
    lines = io.StringIO(raw.decode('utf-8'), newline=None)
    previous = lines.readlines()
    prior, updated = TodoListBase(previous), TodoListBase(previous)
    active = TodoList([t.source() for t in p_todolist.todos()])
    ArchiveCommand(active, updated).execute()
    active = _reparse(TodoList, active)
    updated = _reparse(TodoListBase, updated)
    if config().keep_sorted():
        from topydo.commands.SortCommand import SortCommand
        SortCommand([], active).execute()
    return active, prior, updated


def _write_and_backup(
    p_archive, p_prev, p_updated, p_active, p_backup, p_prev_bak
):
    """Write archive before backup and restore prior bytes on error."""
    try:
        _write_bytes(p_archive, _format_todos(p_updated).encode('utf-8'))
        if p_backup:
            p_backup.save(p_active)
    except BaseException:
        if p_prev_bak is not _ABSENT:
            _restore_bytes(get_backup_path(), p_prev_bak, p_backup.json_file)
        if p_prev is not _ABSENT:
            _restore_bytes(p_archive.name, p_prev, p_archive)
        raise


def _expected_archive_states(p_backup):
    entry = p_backup.backup_dict.get(p_backup.timestamp)
    valid = _valid_record(entry)
    raw = entry[1] if valid else None
    dest = entry[3] if valid and len(entry) == 4 else None
    if not raw or not dest:
        raise ValueError("Backup has no archive snapshot.")

    def moved(p_lines):
        todo = TodoList([t.source() for t in p_backup.todolist.todos()])
        arch = TodoListBase(p_lines)
        ArchiveCommand(todo, arch).execute()
        return _reparse(TodoListBase, arch).print_todos()

    if raw == ['\n']:
        states = [(moved([]), '')]
        if not config().auto_delete_whitespace():
            states.append((moved(['\n']), os.linesep))
        return dest, states
    prior = TodoListBase(raw)
    return dest, [(moved(raw), _format_todos(prior) if prior.todos() else '')]


def undo_archive(p_backup, p_apply=True):
    """
    Verify the recorded archive path and expected content, then restore the
    archive when p_apply is True. Callers pass p_apply=False before writing
    todo.txt so a failed todo write leaves the archive and backup intact.
    """
    dest, states = _expected_archive_states(p_backup)
    path, todo_state = _validate_paths(True, False)
    if not _same_path(dest, path):
        raise OSError(
            "Archive has changed. Check the archive path with -d."
        )
    with open(path, 'r+b') as archive:
        _check_open_file(archive, p_backup.json_file)
        prev = archive.read()
        lines = io.StringIO(prev.decode('utf-8'), newline=None)
        current = TodoListBase(lines.readlines()).print_todos()
        match = next((r for e, r in states if current == e), None)
        if match is None:
            raise OSError(
                "Archive has changed. Check the archive path with -d."
            )
        if p_apply:
            try:
                _write_bytes(archive, match.encode('utf-8'))
            except BaseException:
                _restore_bytes(path, prev, archive)
                raise
        return path, prev, todo_state


def _rollback_archive(p_list, p_orig, p_todo, p_todo_state, p_saved, p_exc):
    prev_todo, prev_stat = p_todo_state
    if not _todo_unchanged(p_todo, prev_todo, prev_stat, p_exc):
        return
    path, prev_done, bak_path, prev_bak, use_bak = p_saved
    if use_bak:
        _restore_bytes(bak_path, prev_bak)
    _restore_bytes(path, prev_done)
    p_list.replace(p_orig[0])
    p_list.dirty = p_orig[1]


class ArchiveCommand(Command):
    def __init__(self, p_todolist, p_archive_list, *args):
        """
        Constructor.

        p_todolist where all completed items will be moved from.
        p_archive_list is the list where the items go to. This can be a
        TodoListBase class which does no dependency checking, so a better
        choice for huge done.txt files.

        When invoked as a subcommand, p_todolist receives the argument list,
        p_archive_list receives the active TodoList, and *args forwards the
        optional Command callbacks (p_out, p_err, p_prompt).
        """
        if hasattr(p_todolist, 'todos'):
            super().__init__([], p_todolist)
            self.archive = p_archive_list
        else:
            super().__init__(p_todolist, p_archive_list, *args)
            self.archive = None

    def execute(self):
        if not super().execute():
            return False
        if self.args:
            self.error(self.usage())
            return False
        completed = [t for t in self.todolist.todos() if t.is_completed()]
        if self.archive is not None:
            for todo in completed:
                self.archive.add_todo(todo)
                self.todolist.delete(todo)
        elif completed:
            try:
                self._archive_file()
            except (OSError, ValueError) as exc:
                self.error(str(exc))
                return False

    def _finish_archive(self, p_active, p_todo_state, p_saved):
        orig = (list(self.todolist.todos()), self.todolist.dirty)
        self.todolist.replace(p_active.todos())
        self.todolist.archive_handled = True
        hooks = getattr(self.todolist, '_archive_hooks', None)
        if hooks is None:
            return
        todo = config().todotxt()
        hooks.append((
            None,
            lambda exc: _rollback_archive(
                self.todolist, orig, todo, p_todo_state, p_saved, exc
            ),
            None,
        ))

    def _archive_file(self):
        """
        Save completed tasks and the optional backup before the CLI writes
        todo.txt. If that final write fails, _finish_archive's rollback hook
        can restore the old files while the original tasks are still safe.
        """
        (path, todo_state), bak_path = _validate_paths(), get_backup_path()
        new_arch = not os.path.lexists(path)
        new_bak = config().backup_count() > 0 and not os.path.lexists(bak_path)
        with ExitStack() as cleanup, ExitStack() as files:
            mode = 'x+b' if new_arch else 'r+b'
            arch = files.enter_context(open(path, mode))
            if new_arch:
                cleanup.callback(_unlink, path)
            _check_open_file(arch)
            prev = _ABSENT if new_arch else arch.read()
            active, prior, updated = _stage_archive(self.todolist, prev)
            if new_bak:
                cleanup.callback(_unlink, bak_path)
            backup, prev_bak = (
                _open_backup(self.todolist, prior, arch, new_bak)
                if config().backup_count() else (None, _ABSENT)
            )
            if backup:
                files.callback(backup.close)
            _write_and_backup(arch, prev, updated, active, backup, prev_bak)
            cleanup.pop_all()
        saved = (path, prev, bak_path, prev_bak, backup is not None)
        self._finish_archive(active, todo_state, saved)

    def usage(self):
        return "Synopsis: archive"

    def help(self):
        return """\
Move completed tasks to the archive, even if you disabled automatic
archiving with -a or an empty archive_filename. If no archive is set,
topydo uses done.txt in the current directory. Use -d <FILE> before
the command to choose a different file.

    topydo -a -d other.txt archive
    topydo -a -d other.txt revert

To undo the move, enable backups before archiving and run revert with
the same archive path. Undo any newer changes first. If you move the
archive or edit its tasks, revert may refuse to undo the move.\
"""
