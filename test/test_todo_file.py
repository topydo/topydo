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

import errno
import os
import tempfile
import unittest

from topydo.lib.TodoFile import TodoFile

from .facilities import load_file
from .topydo_testcase import TopydoTest


class TodoFileTest(TopydoTest):
    def test_failed_write_keeps_previous_tasks(self):
        class FailedTask:
            def __str__(self):
                raise OSError(errno.ENOSPC, 'No space left on device')

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, 'todo.txt')
            tasks = TodoFile(path)
            tasks.write('original')
            with self.assertRaises(OSError):
                tasks.write(['partial', FailedTask()])

            self.assertEqual(tasks.read(), ['original\n'])
            self.assertEqual(os.listdir(directory), ['todo.txt'])
            tasks.write(['new\n', 'tasks'])
            self.assertEqual(tasks.read(), ['new\n', 'tasks\n'])

    def test_empty_file(self):
        todofile = load_file('test/data/TodoFileTest1.txt')

        self.assertEqual(len(todofile), 0)

    def test_utf_8(self):
        todofile = load_file('test/data/utf-8.txt')

        self.assertEqual(todofile[0].source(),
                         u'(C) \u25ba UTF-8 test \u25c4')

if __name__ == '__main__':
    unittest.main()
