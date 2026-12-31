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

"""
This module deals with todo.txt files.
"""

import os
import shutil
import tempfile


class TodoFile(object):
    """
    This class represents a todo.txt file, which can be read from or written
    to.
    """

    def __init__(self, p_path):
        self.path = os.path.abspath(p_path)

    def read(self):
        """ Reads the todo.txt file and returns a list of todo items. """
        todos = []
        try:
            with open(self.path, 'r', encoding="utf-8") as todofile:
                todos = todofile.readlines()
        except IOError:
            pass

        return todos

    def write(self, p_todos):
        """
        Writes all the todo items to the todo.txt file.

        p_todos can be a list of todo items, or a string that is just written
        to the file.
        """

        # Follow symlinks and keep the temporary file on the same filesystem.
        target = os.path.realpath(self.path)
        if os.path.exists(target) and not os.access(target, os.W_OK):
            raise PermissionError(target)

        output = tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', dir=os.path.dirname(target), delete=False)
        try:
            with output:
                if isinstance(p_todos, list):
                    for todo in p_todos:
                        output.write(str(todo))
                else:
                    output.write(p_todos)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())

            if os.path.exists(target):
                shutil.copymode(target, output.name)
            os.replace(output.name, target)
        finally:
            if os.path.exists(output.name):
                os.unlink(output.name)
