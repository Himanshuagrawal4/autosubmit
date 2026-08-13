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

"""Validators and code used for validating sub-commands."""

from collections.abc import Callable
from sys import exit

from autosubmit.experiment.experiment_common import (
    check_ownership,
    experiment_exists,
    is_valid_experiment_id,
)
from autosubmit.log.log import AutosubmitCritical, Log
from autosubmit.scripts._args import ExpidOptions, OptionsT

__all__ = ["Validator", "validate_expid"]

Validator = Callable[[OptionsT], None]
"""Type for a validator function."""


def validate_expid(opts: ExpidOptions) -> None:
    """Validate the expid given to an Autosubmit sub-command.

    Expects the experiment identifier to:

    * Be valid (i.e. alphanumeric and at least 4 characters long);
    * Exist on disk and/or database;
    * Be owned by the current user.

    If any of these conditions are not met, an error message is printed and the
    program exits with non-zero status.

    :param opts: The object with options containing the experiment identifier.
    """
    expid = opts.expid

    if not is_valid_experiment_id(expid):
        Log.error(f"Invalid experiment id: {expid}")
        exit(1)

    if not experiment_exists(expid):
        Log.error(f"Experiment {expid} does not exist")
        exit(1)

    try:
        check_ownership(expid, raise_error=True)
    except AutosubmitCritical as e:
        Log.error(f"The experiment {expid} is owned by a different user: {e}")
