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

from argparse import ArgumentParser
from sys import exit

from autosubmit.experiment.experiment_common import clean
from autosubmit.scripts._args import AutosubmitOptions, cli_function

"""autosubmit clean [OPTIONS] ARGS

Cleans an autosubmit experiment, reducing disk space usage.

It removes the project directory and outdated plots or stats.

When it deletes plots or stats, it keeps the two newest files
(i.e. two newest statistics files, and two newest plot files).

Examples:
    # blabla
    $ autosubmit clean a000
"""


class CleanOptions(AutosubmitOptions):
    """Options for the clean command."""

    expid: str
    project: bool
    plot: bool
    stats: bool


def parse_args() -> ArgumentParser:
    parser = ArgumentParser("clean", description="clean specified experiment")
    parser.add_argument("-pr", "--project", action="store_true", help="clean project")
    parser.add_argument(
        "-p", "--plot", action="store_true", help="clean plot, only 2 last will remain"
    )
    parser.add_argument(
        "-s", "--stats", action="store_true", help="clean stats, only last will remain"
    )
    return parser


@cli_function(options_type=CleanOptions, args_parser=parse_args)
def main(opts: CleanOptions):
    try:
        clean(opts.expid, opts.project, opts.plot, opts.stats)
    except KeyboardInterrupt:
        exit(1)
