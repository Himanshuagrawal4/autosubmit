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

"""create

Creates the workflow graph of an experiment.

When executed the first time, it will try to refresh the experiment,
copying the project files (see "autosubmit refresh --help").

Examples:
    # Create the workflow graph of an experiment
    $ autosubmit create a000

    # Create the workflow ...
TODO: finish examples
"""

from argparse import ArgumentParser
from sys import exit

from autosubmit.experiment.experiment_common import (
    experiment_exists,
    is_valid_experiment_id,
)
from autosubmit.log.log import Log
from autosubmit.scripts._args import (
    AutosubmitOptions,
    cli_function,
    create_argparse_parser,
)
from autosubmit.workflow import create


class CreateOptions(AutosubmitOptions):
    """Options for the create command."""

    expid: str
    noplot: bool
    hide: bool
    output: str
    group_by: str
    expand: list | None
    expand_status: str
    check_wrapper: bool
    detail: bool
    profile: bool
    force: bool


def args_parser() -> ArgumentParser:
    parser = create_argparse_parser(__doc__)

    plot_group = parser.add_mutually_exclusive_group(required=False)
    plot_group.add_argument(
        "-np",
        "--noplot",
        action="store_true",
        dest="noplot",
        help="omit plot (default)",
    )
    plot_group.add_argument(
        "-plt",
        "--plot",
        action="store_false",
        dest="noplot",
        help="generate plot",
    )
    parser.set_defaults(noplot=True)
    parser.add_argument(
        "--hide", action="store_true", default=False, help="hides plot window"
    )
    parser.add_argument(
        "-d",
        "--detail",
        action="store_true",
        default=False,
        help="Show Job List view in terminal",
    )
    parser.add_argument(
        "-o",
        "--output",
        choices=("pdf", "png", "ps", "svg", "txt"),
        help="chooses type of output for generated plot",
    )  # Default -o value comes from .conf
    parser.add_argument(
        "-group_by",
        choices=("date", "member", "chunk", "split", "automatic"),
        default=None,
        help="Groups the jobs automatically or by date, member, chunk or split",
    )
    parser.add_argument(
        "-expand",
        type=str,
        help='Supply the list of dates/members/chunks to filter the list of jobs. Default = "Any". '
        'LIST = "[ 19601101 [ fc0 [1 2 3 4] fc1 [1] ] 19651101 [ fc0 [16-30] ] ]"',
    )
    parser.add_argument(
        "-expand_status", type=str, help="Select the statuses to be expanded"
    )
    parser.add_argument(
        "-cw",
        "--check_wrapper",
        action="store_true",
        default=False,
        help="Generate possible wrapper in the current workflow",
    )
    parser.add_argument(
        "-p",
        "--profile",
        action="store_true",
        default=False,
        required=False,
        help="Prints performance parameters of the execution of this command.",
    )
    # TODO: move force too to cli_function?
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        default=False,
        help="force regenerate job_list",
    )
    return parser


def validator(opts: CreateOptions) -> None:
    """Validate the command-line options."""
    expid = opts.expid

    if not is_valid_experiment_id(expid):
        Log.error(f"Invalid experiment id: {expid}")
        exit(1)

    if not experiment_exists(expid):
        Log.error(f"Experiment {expid} does not exist")
        exit(1)

    # TODO: add check_ownership, move this validator to somewhere like .validators?


@cli_function(args_parser=args_parser, options_type=CreateOptions, validator=validator)
def main(opts: CreateOptions) -> int | bool | None:
    return create(
        opts.expid,
        opts.noplot,
        opts.hide,
        opts.output,
        opts.group_by,
        opts.expand,
        opts.expand_status,
        opts.check_wrapper,
        opts.detail,
        opts.profile,
        opts.force,
    )
