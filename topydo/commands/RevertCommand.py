# Topydo - A todo.txt client written in Python.
# Copyright (C) 2014 - 2017 Bram Schoenmakers <bram@topydo.org>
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

import os

import arrow

from topydo.lib import TodoFile, TodoList
from topydo.lib.ChangeSet import ChangeSet, get_backup_path
from topydo.lib.Command import Command, InvalidCommandArgument
from topydo.lib.Config import config


def _entry_label(p_entry):
    if isinstance(p_entry, (list, tuple)) and len(p_entry) >= 3:
        return p_entry[2]
    return None


def _is_manual_archive(p_label):
    return isinstance(p_label, str) and p_label.strip() == 'archive'


def _restore_list(p_list, p_orig, p_todo=None, p_todo_state=None, p_exc=None):
    if p_todo is not None:
        from topydo.commands.ArchiveCommand import _todo_unchanged
        prev_todo, prev_stat = p_todo_state
        if not _todo_unchanged(p_todo, prev_todo, prev_stat, p_exc):
            return
    p_list.replace(p_orig[0])
    p_list.dirty = p_orig[1]
    p_list.archive_handled = False


def _abort_hooks(p_todolist):
    hooks = getattr(p_todolist, '_archive_hooks', None)
    if hooks:
        for _, _, on_abort in hooks:
            if on_abort:
                on_abort()
        hooks.clear()


def _commit_manual_revert(p_timestamp, p_label, p_out, p_backup=None):
    """
    Rewrite the bound archive and delete the backup entry after todo.txt is
    persisted, restoring both files on backup failure before printing output.
    """
    from topydo.commands.ArchiveCommand import _restore_bytes, undo_archive
    bak_path = get_backup_path()
    if p_backup is None and not os.path.lexists(bak_path):
        raise FileNotFoundError("Backup file not found.")
    backup = ChangeSet() if p_backup is None else p_backup
    try:
        if p_backup is None:
            backup.read_backup(p_timestamp=p_timestamp)
        backup.json_file.seek(0)
        prev_bak = backup.json_file.read()
        arch_path, prev_done, _ = undo_archive(backup)
        try:
            backup.delete(p_timestamp)
            backup.json_file.flush()
        except BaseException:
            if _restore_bytes(bak_path, prev_bak, backup.json_file):
                _restore_bytes(arch_path, prev_done)
            raise
    finally:
        if p_backup is None:
            backup.close()
    if p_out is not None:
        p_out("Reverted to state before: " + p_label)


class RevertCommand(Command):
    def __init__(self, p_args, p_todolist,  # pragma: no branch
                 p_out=lambda a: None,
                 p_err=lambda a: None,
                 p_prompt=lambda a: None):
        super().__init__(p_args, p_todolist, p_out, p_err, p_prompt)

        self._backup = None
        self._archive_file = None
        self._archive = None

    def execute(self):
        if not super().execute():
            return False

        self._backup = ChangeSet()
        result = None
        if len(self.args) > 1:
            self.error(self.usage())
        else:
            try:
                arg = self.argument(0)
                result = self._handle_args(arg)
            except InvalidCommandArgument:
                try:
                    result = self._revert_last()
                except (ValueError, KeyError):
                    self.error('No backup was found for the current state of '
                               + config().todotxt())

        self._backup.close()
        if result is False:
            _abort_hooks(self.todolist)
        return result

    def _defer_manual_revert(self, p_timestamp, p_todo_state, p_hooks):
        todo, label = config().todotxt(), self._backup.label
        orig = (list(self.todolist.todos()), self.todolist.dirty)
        self.todolist.archive_handled = True
        self._backup.apply(self.todolist, None)
        p_hooks.append((
            lambda: _commit_manual_revert(p_timestamp, label, self.out),
            lambda exc: _restore_list(
                self.todolist, orig, todo, p_todo_state, exc
            ),
            lambda: _restore_list(self.todolist, orig),
        ))

    def _revert_manual_archive(self, p_timestamp):
        """
        Validate the bound archive read-only and defer archive/backup writes
        until _post_execute() saves todo.txt. Rejects todolist=None so archived
        items cannot be removed without restoring todo.txt.
        """
        from topydo.commands.ArchiveCommand import _valid_record, undo_archive
        if self.todolist is None:
            self.error("Cannot revert manual archive without a todo list.")
            return False
        if not _valid_record(self._backup.backup_dict.get(p_timestamp)):
            self.error("Backup has no archive snapshot.")
            return False
        self._backup.read_backup(self.todolist, p_timestamp)
        label = self._backup.label
        hooks = getattr(self.todolist, '_archive_hooks', None)
        try:
            if hooks is not None:
                _, _, todo_state = undo_archive(self._backup, p_apply=False)
            else:
                _commit_manual_revert(p_timestamp, label, None, self._backup)
        except (OSError, ValueError) as exc:
            self.error(str(exc))
            return False
        if hooks is not None:
            self._defer_manual_revert(p_timestamp, todo_state, hooks)
            return
        self.todolist.archive_handled = True
        self._backup.apply(self.todolist, None)
        self.out("Reverted to state before: " + label)

    def _revert(self, p_timestamp=None):
        self._backup.read_backup(self.todolist, p_timestamp)
        if config().archive():
            self._archive_file = TodoFile.TodoFile(config().archive())
            self._archive = TodoList.TodoList(self._archive_file.read())

        self._backup.apply(self.todolist, self._archive)

        if self._archive:
            self._archive_file.write(self._archive.print_todos())

        self.out("Reverted to state before: " + self._backup.label)

    def _check_archive_order(self, p_backups, p_position):
        idx = p_position if p_position >= 0 else len(p_backups) + p_position
        target_manual = _is_manual_archive(_entry_label(p_backups[idx][1]))
        if p_position < 0 and target_manual:
            self.error('Specified index is out range')
            return False
        newer = [_entry_label(c) for _, c in p_backups[:idx]]
        if any(_is_manual_archive(lbl) for lbl in newer):
            self.error('Revert the manual archive first.')
            return False
        if target_manual and any(lbl is not None for lbl in newer):
            self.error(
                'Revert newer changes before reverting the manual archive.'
            )
            return False
        return True

    def _revert_last(self):
        self._backup.read_backup(self.todolist)
        backups = list(self._backup)
        position = [ts for ts, _ in backups].index(self._backup.timestamp)
        if not self._check_archive_order(backups, position):
            return False
        if _is_manual_archive(self._backup.label):
            return self._revert_manual_archive(self._backup.timestamp)
        self._revert(self._backup.timestamp)
        self._backup.delete()

    def _revert_to_specific(self, p_position):
        backups = list(self._backup)
        position = int(p_position) - 1  # numbering in UI starts with 1
        try:
            timestamp, entry = backups[position]
            if not self._check_archive_order(backups, position):
                return False
            if _is_manual_archive(_entry_label(entry)):
                return self._revert_manual_archive(timestamp)
            self._revert(timestamp)
            for timestamp, _ in backups[:position + 1]:
                self._backup.read_backup(p_timestamp=timestamp)
                self._backup.delete()
        except IndexError:
            self.error('Specified index is out range')

    def _handle_args(self, p_arg):
        try:
            if p_arg == 'ls':
                self._handle_ls()
            elif p_arg.isdigit():
                return self._revert_to_specific(p_arg)
            else:
                raise InvalidCommandArgument
        except InvalidCommandArgument:
            self.error(self.usage())

    def _handle_ls(self):
        num = 1
        for timestamp, change in self._backup:
            label = change[2]
            time = arrow.get(float(timestamp)).format('YYYY-MM-DD HH:mm:ss')

            self.out('{0: >3}| {1} | {2}'.format(str(num), time, label))
            num += 1

    def usage(self):
        return """Synopsis:
  revert [ls]
  revert [NUMBER]"""

    def help(self):
        return """\
Reverts last commands.

* ls       : Lists all backups ordered and numbered chronologically (starting
             with 1 for the latest backup).
* [NUMBER] : revert to specific point in history specified by NUMBER.

Output example for `revert ls`:
1 | 1970-01-01 00:00:02 | add Baz
2 | 1970-01-01 00:00:01 | add Bar
3 | 1970-01-01 00:00:00 | add Foo

In such example executing `revert 2` will revert the todo and archive files to
the state before execution of `add Bar`.

* `revert` without any further arguments will revert to the latest backup
  available, provided that this backup matches the current state of the todo
  file.
  Topydo will refuse to revert, if any changes to todo file were made by
  external application after the latest backup. To force a `revert` action use
  it with a NUMBER.
* To undo a manual `archive`, revert newer changes first. If you chose an
  archive with `-d`, use the same path here. Revert checks that the archive
  still contains the expected tasks before removing them.\
"""
