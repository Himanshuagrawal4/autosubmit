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

"""clean

Cleans an autosubmit experiment, reducing disk space usage.

It removes the project directory and outdated plots or stats.

When it deletes plots or stats, it keeps the two newest files
(i.e. two newest statistics files, and two newest plot files).

Examples:

    # Clean an experiment.
    $ autosubmit clean a000

    # Clean the Autosubmit project folder of an experiment
    $ autosubmit clean --project a000

    # Clean the plot and stat files of an experiment
    $ autosubmit clean --plot --stats a000
"""

from argparse import ArgumentParser
from sys import exit

from autosubmit.experiment.experiment_common import (
    clean,
    experiment_exists,
    is_valid_experiment_id,
)
from autosubmit.log.log import Log
from autosubmit.scripts._args import (
    AutosubmitOptions,
    cli_function,
    create_argparse_parser,
)


class CleanOptions(AutosubmitOptions):
    """Options for the clean command."""

    expid: str
    project: bool
    plot: bool
    stats: bool


def args_parser() -> ArgumentParser:
    parser = create_argparse_parser(__doc__)

    parser.add_argument("-pr", "--project", action="store_true", help="clean project")
    parser.add_argument(
        "-p", "--plot", action="store_true", help="clean plot, only 2 last will remain"
    )
    parser.add_argument(
        "-s", "--stats", action="store_true", help="clean stats, only last will remain"
    )
    return parser


def validator(opts: CleanOptions) -> None:
    """Validate the command-line options."""
    expid = opts.expid

    if not is_valid_experiment_id(expid):
        Log.error(f"Invalid experiment id: {expid}")
        exit(1)

    if not experiment_exists(expid):
        Log.error(f"Experiment {expid} does not exist")
        exit(1)

    # TODO: add check_ownership, move this validator to somewhere like .validators?


@cli_function(args_parser=args_parser, options_type=CleanOptions, validator=validator)
def main(opts: CleanOptions) -> int | bool | None:
    return clean(opts.expid, opts.project, opts.plot, opts.stats)
