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

from argparse import ArgumentParser, Namespace
from collections.abc import Callable
from enum import Enum
from functools import wraps
from typing import get_type_hints

__all__ = ["AutosubmitOptions", "cli_function"]

"""Argument parsing utilities."""


class AutosubmitOptions(Namespace):
    """Common options for Autosubmit commands."""

    update_version: bool
    """Whether to update the experiment version on disk or database."""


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


def _add_common_arguments(
    parser: ArgumentParser,
    *,
    expid_mode: ExpidMode,
) -> None:
    """Add common Autosubmit CLI arguments to the parser."""
    if expid_mode is ExpidMode.REQUIRED:
        parser.add_argument(
            "expid",
            type=str,
            help="Experiment identifier",
        )
    elif expid_mode is ExpidMode.OPTIONAL:
        # TODO: is optional required at all?
        parser.add_argument(
            "expid",
            type=str,
            required=False,
            help="Experiment identifier",
        )

    parser.add_argument(
        "-v",
        "--update_version",
        action="store_true",
        default=False,
        help="Update experiment version",
    )

    # TODO: add --debug here or --verbose later...


def cli_function(
    *,
    options_type: type[AutosubmitOptions],
    args_parser: Callable[[], ArgumentParser],
    validator: Callable | None = None,
) -> Callable:
    """Decorator for Autosubmit CLI functions.

    :param options_type: The type of the options for the sub-command.
    :param args_parser: A list of arguments for the sub-command.
    :param validator: A validation function for the sub-command.
    """
    if not options_type:
        raise ValueError("options_type must be provided")
    if not args_parser:
        raise ValueError("args_parser must be provided")

    def decorator(func):
        """Apply the decorator."""

        @wraps(func)
        def _cli_function(*args, **kwargs):
            """Run the decorator.

            If ``expid`` is ``True``, the sub-command requires an experiment ID, and
            we check that the argparse arguments do not contain one yet and add the
            experiment ID to the arguments.

            The function also adds other arguments common to all sub-commands.

            If a validator function is provided, we call it to validate the arguments.
            The validator function may fail the sub-command with an appropriate error message.

            The ``args_parser`` is used to call the function.
            """
            parser = args_parser()
            expid_mode = get_expid_mode(options_type)

            _add_common_arguments(
                parser,
                expid_mode=expid_mode,
            )

            opts = parser.parse_args(namespace=options_type())

            if validator is not None:
                validator(opts)

            return func(opts, *args, **kwargs)

        return _cli_function

    return decorator
