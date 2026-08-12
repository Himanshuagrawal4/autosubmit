# Copyright 2015-2025 Earth Sciences Department, BSC-CNS
#
# This file is part of Autosubmit.
#
# Autosubmit is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Autosubmit is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Autosubmit.  If not, see <http://www.gnu.org/licenses/>.

"""Script for handling experiment monitoring."""

import argparse
import traceback
from contextlib import suppress
from pathlib import Path
from sys import argv, exit
from typing import cast

from portalocker.exceptions import BaseLockException

from autosubmit.autosubmit import Autosubmit
from autosubmit.helpers.version import get_version
from autosubmit.log.log import AutosubmitCritical, AutosubmitError, Log
from autosubmit.scripts._entry_points import execute_cmd, iter_commands
from autosubmit.scripts._terminal import print_contents


def iter_entry_points(entry_point_name):
    """Iterate over entry points."""
    from importlib.metadata import entry_points

    yield from (
        entry_point
        # for entry_point in entry_points()[entry_point_name]
        for entry_point in entry_points().select(group=entry_point_name)
    )


COMMANDS: dict = {
    entry_point.name: entry_point
    for entry_point in iter_entry_points("autosubmit.command")
}
"""Dictionary with the Autosubmit sub-command entry-points."""

HEADER = f"""   ##    ####
  #  #  #        Autosubmit Experiment and Workflow Manager {get_version()}
 ######  ####    Copyright (C) 2011-2026 Barcelona Supercomputing Center
 #    #      #   (BSC) & Contributors
 #    # #####"""
"""Command-line terminal header."""


def get_arg_parser() -> argparse.ArgumentParser:
    """Create the top-level argument parser.

    This parser intentionally only handles arguments belonging to
    ``autosubmit`` itself. Arguments belonging to a sub-command are
    forwarded untouched to that command.

    :return: The argument parser.
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "--help", "-h", action="store_true", default=False, dest="help_"
    )
    parser.add_argument(
        "--version", "-v", action="store_true", default=False, dest="version"
    )
    return parser


def delete_lock_file(
    base_path: str = Log.file_path, lock_file: str = "autosubmit.lock"
) -> None:
    """Delete the lock file if it exists. Suppresses permission errors raised.

    :param base_path: Base path to locate the lock file. Defaults to the experiment ``tmp`` directory.
    :param lock_file: The name of the lock file. Defaults to ``autosubmit.lock``.
    :return: None
    """
    with suppress(PermissionError):
        Path(base_path, lock_file).unlink(missing_ok=True)


def exit_from_error(e: BaseException) -> int:
    """Called by ``Autosubmit`` when an exception is raised during a command execution.

    Prints the exception in ``CRITICAL`` if it is an ``AutosubmitCritical`` or an
    ``AutosubmitError`` exception, including any trace attached to the exception.

    Exceptions raised by ``porta-locker` library print a message informing the user
    about the locked experiment. Other exceptions raised cause the lock to be deleted.

    After printing the exception, this function calls ``os._exit(1)``, which will
    forcefully exit the executable running.

    :param e: The exception being raised.
    """
    err_code = 1
    trace = traceback.format_exc()
    try:
        Log.critical(trace)
    except Exception:
        print(trace)

    is_portalocker_error = isinstance(e, BaseLockException)
    is_autosubmit_error = isinstance(e, (AutosubmitCritical, AutosubmitError))

    if isinstance(e, BaseLockException):
        Log.warning(
            "Another Autosubmit instance using the experiment\n. Stop other Autosubmit instances that are "
            "using the experiment or delete autosubmit.lock file located on the /tmp folder."
        )
    else:
        delete_lock_file()

    if is_autosubmit_error:
        as_error: AutosubmitError | AutosubmitCritical = cast(
            AutosubmitError | AutosubmitCritical, e
        )
        if as_error.trace:
            Log.critical(f"Trace: {str(as_error.trace)}")
        Log.critical(f"{as_error.message} [eCode={as_error.code}]")
        err_code = as_error.code

    if not is_portalocker_error and not is_autosubmit_error:
        msg = "Unexpected error: {0}.\n Please report it to Autosubmit Developers through Git: https://github.com/BSC-ES/autosubmit/issues"
        args = [str(e)]
        Log.critical(msg.format(*args))
        err_code = 7000

    Log.info(
        "More info at https://autosubmit.readthedocs.io/en/master/troubleshooting/error-codes.html"
    )
    return err_code


def cli_version() -> None:
    """Print the version of Autosubmit."""
    Log.info(Autosubmit.autosubmit_version)


def cli_help() -> None:
    """Print the ``autosubmit`` command help.

    Prints the list of Autosubmit sub-commands, found via the Python
    entry-point "autosubmit.command". See ``pyproject.toml``.
    """
    print()
    print(HEADER)
    print()
    print("Autosubmit is open-source software (GPL-3.0) maintained by the BSC-ES.")
    print()
    print("Available sub-commands:")
    print()

    commands = [(cmd, desc) for cmd, desc, _ in iter_commands(COMMANDS)]
    print_contents(commands, indent=0, char=".")
    print()


def _split_command(
    argv: list[str],
) -> tuple[str | None, list[str], list[str]]:
    """Split top-level arguments from the sub-command arguments.

    :param argv: The command-line arguments.
    :return: A tuple containing the sub-command name, top-level arguments, and sub-command arguments.
    """
    for index, arg in enumerate(argv):
        if arg in COMMANDS:
            return (
                arg,
                argv[:index],
                argv[index + 1 :],
            )

    return None, argv, []


def _autosubmit(argv: list[str]) -> int:
    """Run the autosubmit command.

    Return the exit code of the command.

    :param argv: The command-line arguments.
    """
    command, top_level_args, command_args = _split_command(argv)

    # Parse ONLY top-level options, for ``autosubmit``.
    opts = get_arg_parser().parse_args(top_level_args)

    if opts.version:
        cli_version()
        return 0

    if opts.help_:
        cli_help()
        return 0

    if command is None:
        cli_help()
        return 0

    entry_point = COMMANDS[command]
    # We are passing the rest of the command-line arguments to the sub-command! Good luck!
    return execute_cmd(entry_point, *command_args)


# noinspection PyProtectedMember
def main() -> None:
    """Main entry-point of the Autosubmit workflow manager.

    This function is called via a Python console script. This is the implementation of
    the ``autosubmit`` command. It will parse, validate, and interpret the provided
    arguments. Based on these arguments, it may fail with a useful message to users
    or call an Autosubmit sub-command.

    Exits via ``sys.exit`` with the exit code of the sub-command or another appropriate
    error code.
    """
    ret = _autosubmit(argv[1:])
    exit(ret)
