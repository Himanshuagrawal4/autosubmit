# Copyright 2015-2026 Earth Sciences Department, BSC-CNS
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

"""Argument parsing utilities."""

import locale
import traceback
from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from contextlib import suppress
from enum import Enum
from pathlib import Path
from re import split
from sys import exit
from typing import Any, TypeVar, cast, get_type_hints

from portalocker.exceptions import BaseLockException

from autosubmit.config.configcommon import AutosubmitConfig
from autosubmit.log.log import AutosubmitCritical, AutosubmitError, Log

__all__ = [
    "AutosubmitOptions",
    "ExpidMode",
    "ExpidOptions",
    "OptionsT",
    "add_common_arguments",
    "create_argparse_parser",
    "exit_from_error",
    "get_expid_mode",
    "normalise_return_value",
    "pre_initialise_command",
]


class AutosubmitOptions(Namespace):
    """Common options for Autosubmit commands."""

    update_version: bool
    """Whether to update the experiment version on disk or database."""
    profile: bool
    """Whether to profile the command execution."""
    # These are not passed via the command line.
    accepts_multiple_expids = False
    """Whether or not the sub-command accepts multiple expids. Default is no."""


OptionsT = TypeVar("OptionsT", bound=AutosubmitOptions)
"""Generic type for options objects."""


class ExpidOptions(AutosubmitOptions):
    """Options that contain an experiment identifier."""

    expid: str
    """The experiment identifier."""


class ExpidMode(str, Enum):
    """String enum type for expid modes in Autosubmit sub-commands."""

    NONE = "no-expid"
    """The expid-less option."""
    OPTIONAL = "optional-expid"
    """The sub-command takes an expid argument, but it is optional."""
    REQUIRED = "requires-expid"
    """The sub-command requires an expid argument."""


def get_expid_mode(
    options_type: type[AutosubmitOptions],
) -> ExpidMode:
    """Get the expid mode for a given options type.

    Uses the ``expid`` attribute of the type hints to determine the expid mode.

    If the attribute is not present returns ``ExpidMode.NONE``.

    If it is present but may be ``str | None``, then returns ``ExpidMode.OPTIONAL``.

    Otherwise, it must be ``str``, and returns ``ExpidMode.REQUIRED``.

    If the developer accidentally specified ``expid`` with the wrong type, .e.g, ``expid: int``,
    then this function fails with ``TypeError``.

    :param options_type: The type of the options for the sub-command.
    :return: The expid mode.
    :raises TypeError: If the ``expid`` attribute is not a ``str`` or ``str | None``.
    """
    hints = get_type_hints(options_type)

    if "expid" not in hints:
        return ExpidMode.NONE

    annotation = hints["expid"]

    if annotation is str:
        return ExpidMode.REQUIRED

    if annotation == str | None:
        return ExpidMode.OPTIONAL

    raise TypeError(f"{options_type.__name__}.expid must be str or str | None")


def add_common_arguments(
    parser: ArgumentParser,
    *,
    expid_mode: ExpidMode,
) -> None:
    """Add common Autosubmit CLI arguments to the parser.

    :param parser: The argparse parser to add arguments to.
    :param expid_mode: The expid mode.
    """
    if expid_mode is ExpidMode.REQUIRED:
        parser.add_argument("expid", type=str, help="Experiment identifier")
    elif expid_mode is ExpidMode.OPTIONAL:
        # TODO: is optional required at all?
        parser.add_argument("expid", type=str, nargs="?", help="Experiment identifier")

    # Update the Autosubmit version of the experiment when running the command requested.
    parser.add_argument(
        "-v",
        "--update_version",
        action="store_true",
        default=False,
        help="Update experiment version",
    )
    # Run the command requested with a profiler.
    parser.add_argument(
        "--profile",
        action="store_true",
        default=False,
        required=False,
        help="Prints performance parameters of the execution of this command",
    )

    # TODO: add --debug here or --verbose later...


def create_argparse_parser(docs: str | None, *, add_help=True) -> ArgumentParser:
    """Create an ArgumentParser from the docstring.

    Reads the first line as the title (do not add a blank space as the first line).

    Everything else is treated as the body.

    The body before ``Examples:`` is used as the description.
    The examples are used as the epilog.

    :param docs: The docstring of the function.
    :param add_help: Whether to add the help argument.
    :raises ValueError: If the docstring is missing.
    """
    if not docs:
        raise ValueError("Missing docstring")

    lines = docs.splitlines()
    title = lines[0].strip()
    body = "\n".join(lines[1:]).strip()

    marker = "Examples:"
    if marker in body:
        description, examples = body.split(marker, 1)
        epilog = f"\n{marker}\n{examples}"
    else:
        description = body
        epilog = None

    return ArgumentParser(
        prog=title,
        description=description,
        epilog=epilog,
        formatter_class=RawDescriptionHelpFormatter,
        add_help=add_help,
    )


def _delete_lock_file(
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
        _delete_lock_file()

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


def normalise_return_value(return_value: Any) -> int:
    """Convert a sub-command return value to a process exit code.

    ``None`` and ``True`` indicate success.

    ``False`` indicates failure.

    An integer is used directly as the process exit code.

    :param return_value: The value that was returned by the sub-command.
    :return: A process exit code.
    """
    if return_value is None:
        return 0

    # Check bool before int because bool is a subclass of int.
    if type(return_value) is bool:
        if return_value:
            return 0

        # TODO: Make sure we have it elsewhere?! Log.error("The command failed")
        return 1

    if type(return_value) is int:
        return return_value

    raise TypeError(
        f"CLI command must return None, bool, or int; got {type(return_value).__name__}"
    )


def _set_locale() -> None:
    """Set a UTF-8 locale for consistent terminal and file output.

    Tries common UTF-8 locales and falls back to the ``C`` locale if none
    are available.
    """
    for locale_name in ("C.UTF-8", "C.utf8", "en_GB", "es_ES"):
        with suppress(locale.Error):
            locale.setlocale(locale.LC_ALL, locale_name)
            break
    else:
        Log.info("UTF-8 locale not found, using 'C' as fallback.")
        locale.setlocale(locale.LC_ALL, "C")


def pre_initialise_command(command: str, opts: AutosubmitOptions) -> None:
    """Autosubmit sub-command pre-initialisation.

    It is assumed this code is running after the validators. This is important
    as assumptions include that the user running the command is an owner, that
    the experiment IDs are valid, etc.

    This function will:

    * initialise logging;
    * if an experiment has an expid, then pre-loads the Autosubmit configuration,
      and uses it to set the last command used in the ``as_misc.yml`` file.
    * the sub-commands ``expid`` and ``upgrade`` check if the YAML data loaded is
      empty. If so, this function crashes warning the users to run ``autosubmit upgrade``.

    :param command: The Autosubmit sub-command name.
    :param opts: Autosubmit options.
    """

    if hasattr(opts, "expid"):
        expids = split(r"[,\s]+", opts.expid.strip())
        if not expids:
            # Shouldn't happen but being defensive won't hurt here...
            raise ValueError("Error parsing expids from the command-line arguments!")

        for expid in expids:
            as_conf = AutosubmitConfig(expid)
            as_conf.reload(force_load=True)

            if (
                command not in ["expid", "upgrade"]
                and len(as_conf.experiment_data) == 0
            ):
                Log.error(
                    f"Experiment {expid} contains no YAML data.\nUpgrade it to run with Autosubmit 4"
                    f'with the command: "autosubmit upgrade {expid}"'
                )
                exit(1)

            if

            # Set the last command used. This is important as some sub-commands like ``run``, or
            # ``recovery`` check it and may fail if the last command (state) is not what is expected.
            as_conf.set_last_as_command(command)

    _set_locale()
