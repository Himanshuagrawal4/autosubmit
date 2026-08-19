import argparse
import copy
import datetime
import os
import pwd
import shutil
import signal
import warnings
from collections.abc import Generator
from configparser import ConfigParser
from contextlib import suppress
from importlib.resources import files as read_files
from pathlib import Path

from ruamel.yaml import YAML

import autosubmit.statistics.utils as StatisticsUtils
from autosubmit.config.basicconfig import BasicConfig
from autosubmit.config.configcommon import AutosubmitConfig
from autosubmit.config.utils import copy_as_config
from autosubmit.config.yamlparser import YAMLParserFactory
from autosubmit.database.db_common import (
    get_experiment_description,
    get_experiment_expids,
    update_experiment_description_version,
)
from autosubmit.experiment.detail_updater import ExperimentDetails
from autosubmit.git.autosubmit_git import (
    is_git_repo,
)
from autosubmit.helpers.utils import get_rc_path
from autosubmit.job.job_common import Status
from autosubmit.job.job_grouping import JobGrouping
from autosubmit.job.job_list import JobList
from autosubmit.job.job_utils import SubJob, SubJobManager
from autosubmit.log.log import AutosubmitCritical, AutosubmitError, Log
from autosubmit.platforms.paramiko_platform import ParamikoPlatform
from autosubmit.platforms.paramiko_submitter import ParamikoSubmitter
from autosubmit.utils import (
    as_conf_default_values,
)


class Autosubmit:

    @staticmethod
    def parse_args():
        try:
            # Expid
            subparser = subparsers.add_parser(
                'expid', description="Creates a new experiment")
            group_experiment_types = subparser.add_mutually_exclusive_group()
            group_experiment_types.add_argument('-op', '--operational', action='store_true',
                                                help='creates a new experiment with operational experiment id')
            group_experiment_types.add_argument('-ev', '--evaluation', action='store_true',
                                                help='creates a new experiment with evaluation experiment id')
            group_experiment_types.add_argument('-t', '--testcase', action='store_true',
                                                help='creates a new experiment with testcase experiment id')
            group = subparser.add_mutually_exclusive_group()
            group.add_argument('-dm', '--dummy', action='store_true',
                               help='creates a new experiment with default values, usually for testing')
            group.add_argument('-min', '--minimal_configuration', action='store_true',
                               help='creates a new experiment with minimal configuration, usually combined with -repo')
            group.add_argument('-fs', '--filter_status', type=str,
                               choices=('Any', 'READY', 'COMPLETED',
                                        'WAITING', 'SUSPENDED', 'FAILED', 'UNKNOWN'),
                               help='Select the original status to filter the list of jobs')
            subparser.add_argument(
                '-y', '--copy', help='makes a copy of the specified experiment')
            subparser.add_argument('-repo', '--git_repo', type=str, default="", required=False,
                                   help='sets a git repository for the experiment')
            subparser.add_argument('-b', '--git_branch', type=str, default="", required=False,
                                   help='sets a git branch for the experiment')
            subparser.add_argument('-conf', '--git_as_conf', type=str, default="", required=False,
                                   help='sets the git path to as_conf')
            subparser.add_argument('-local', '--use_local_minimal', required=False, action="store_true",
                                   help='uses local minimal file instead of git')

            subparser.add_argument('-H', '--HPC', required=False, default="local",
                                   help='specifies the HPC to use for the experiment')
            subparser.add_argument('-d', '--description', type=str, required=True,
                                   help='sets a description for the experiment to store in the database.')

            # Delete
            subparser = subparsers.add_parser(
                'delete', description="delete specified experiment")
            subparser.add_argument('expid', help='experiment identifiers separated by commas',
                                   nargs='?')
            subparser.add_argument(
                '-f', '--force', action='store_true', help='deletes experiment without confirmation')
            subparser.add_argument('-v', '--update_version', action='store_true',
                                   default=False, help='Update experiment version')

            # Stats
            subparser = subparsers.add_parser(
                'stats', description="plots statistics for specified experiment")
            subparser.add_argument('expid', help='experiment identifier')
            subparser.add_argument('-ft', '--filter_type', type=str, help='Select the job type to filter '
                                                                          'the list of jobs')
            subparser.add_argument('-fp', '--filter_period', type=int,
                                   help='Select the period to filter jobs from current time to the past in'
                                        'number of hours back (must be greater than 0)')
            subparser.add_argument('-o', '--output', choices=('pdf', 'png', 'ps', 'svg'), default='pdf',
                                   help='type of output for generated plot')
            subparser.add_argument('--section_summary', action='store_true', default=False,
                                   help='Includes section summary in the plot')
            subparser.add_argument('--jobs_summary', action='store_true', default=False,
                                   help='Includes jobs summary in the plot')
            subparser.add_argument('--hide', action='store_true', default=False,
                                   help='hides plot window')
            subparser.add_argument('-v', '--update_version', action='store_true',
                                   default=False, help='Update experiment version')
            # Recovery
            subparser = subparsers.add_parser('recovery', description="recover specified experiment")
            subparser.add_argument('expid', type=str, help='experiment identifier')
            plot_group = subparser.add_mutually_exclusive_group(required=False)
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
            subparser.set_defaults(noplot=True)
            subparser.add_argument(
                "--all",
                action="store_true",
                default=False,
                help="Get completed files to synchronize pkl",
            )
            subparser.add_argument(
                "-fl",
                "--list",
                type=str,
                help='Supply the list of job names to be recovered. Default = "Any". '
                     'LIST = "b037_20101101_fc3_21_sim b037_20111101_fc4_26_sim"',
            )
            subparser.add_argument(
                "-fc",
                "--filter_chunks",
                type=str,
                help='Supply the list of chunks to be recovered. Default = "Any". '
                     'LIST = "[ 19601101 [ fc0 [1 2 3 4] fc1 [1] ] 19651101 [ fc0 [16-30] ] ]"',
            )
            subparser.add_argument(
                "-fs",
                "--filter_status",
                type=str,
                choices=('Any', 'READY', 'COMPLETED', 'WAITING', 'SUSPENDED', 'FAILED', 'UNKNOWN'),
                help='Select the status (one or more) of jobs to be recovered. Default = "Any". '
                     "Valid values = ['Any', 'READY', 'COMPLETED', 'WAITING', 'SUSPENDED', 'FAILED', 'UNKNOWN']",
            )
            subparser.add_argument(
                "-ft",
                "--filter_type",
                type=str,
                help='Select the job type and split to be recovered. Default split = "Any". '
                     'LIST = "LOCALJOB [5-10] SIM"',
            )
            subparser.add_argument(
                '-s', '--save', action="store_true", default=False, help='Save changes to disk')
            subparser.add_argument(
                '--hide', action='store_true', default=False, help='hides plot window')
            subparser.add_argument(
                '-group_by', choices=('date', 'member', 'chunk', 'split', 'automatic'), default=None,
                help='Groups the jobs automatically or by date, member, chunk or split'
            )
            subparser.add_argument(
                '-expand', type=str,
                help='Supply the list of dates/members/chunks to filter the list of jobs. Default = "Any". '
                     'LIST = "[ 19601101 [ fc0 [1 2 3 4] fc1 [1] ] 19651101 [ fc0 [16-30] ] ]"')
            subparser.add_argument('-expand_status', type=str, help='Select the statuses to be expanded')
            subparser.add_argument(
                '-nl', '--no_recover_logs', action='store_true', default=False,
                help='Disable logs recovery (deprecated)'
            )
            subparser.add_argument(
                '-d', '--detail', action='store_true', default=False, help='Show Job List view in terminal')
            subparser.add_argument(
                '-f', '--force', action='store_true', default=False, help='Cancel active jobs ')
            subparser.add_argument(
                '-v', '--update_version', action='store_true', default=False, help='Update experiment version')
            subparser.add_argument('-off', '--offline', action='store_true',
                                   default=False, help='Offline recovery')

            # Migrate
            subparser = subparsers.add_parser(
                'migrate', description="Migrate experiments from current user to another")
            subparser.add_argument('expid', help='experiment identifier')
            group = subparser.add_mutually_exclusive_group(required=True)
            group.add_argument('-o', '--offer', action="store_true",
                               default=False, help='Offer experiment')
            group.add_argument('-p', '--pickup', action="store_true",
                               default=False, help='Pick-up released experiment')
            subparser.add_argument('-r', '--onlyremote', action="store_true",
                                   default=False, help='Only moves remote files')
            subparser.add_argument('-v', '--update_version', action='store_true',
                                   default=False, help='Update experiment version')
            # Inspect
            subparser = subparsers.add_parser(
                'inspect', description="Generate all .cmd files")
            subparser.add_argument('expid', help='experiment identifier')
            subparser.add_argument(
                '-f', '--force', action="store_true", help='Overwrite all cmd')
            subparser.add_argument('-cw', '--check_wrapper', action='store_true',
                                   default=False, help='Generate possible wrapper in the current workflow')
            subparser.add_argument('-v', '--update_version', action='store_true',
                                   default=False, help='Update experiment version')
            subparser.add_argument(
                '-q', '--quick', action="store_true", help='Only checks one job per each section')

            subparser.add_argument('-fl', '--list', type=str,
                               help='Supply the list of job names to be filtered. Default = "Any". '
                                    'LIST = "b037_20101101_fc3_21_sim b037_20111101_fc4_26_sim"')
            subparser.add_argument('-fc', '--filter_chunks', type=str,
                               help='Supply the list of chunks to filter the list of jobs. Default = "Any". '
                                    'LIST = "[ 19601101 [ fc0 [1 2 3 4] fc1 [1] ] 19651101 [ fc0 [16-30] ] ]"')
            subparser.add_argument('-fs', '--filter_status', type=str,
                               choices=('Any', 'READY', 'COMPLETED',
                                        'WAITING', 'SUSPENDED', 'FAILED', 'UNKNOWN'),
                               help='Select the original status to filter the list of jobs')
            subparser.add_argument('-ft', '--filter_type', type=str,
                               help='Select the job type to filter the list of jobs')

            # Describe
            subparser = subparsers.add_parser(
                'describe', description="Show details for specified experiment")
            subparser.add_argument('expid',
                                   help='experiment identifier, can be a list of expid separated by comma or spaces',
                                   default="*", nargs="?")
            subparser.add_argument('-u', '--user', help='username, default is current user or listed expid',
                                   default=""),
            subparser.add_argument('-v', '--update_version', action='store_true',
                                   default=False, help='Update experiment version')

            # Report
            subparser = subparsers.add_parser(
                'report', description="Show metrics.. ")

            # Configure
            subparser = subparsers.add_parser(
                "configure",
                description="configure database and path for autosubmit. It "
                            "can be done at machine, user or local level.",
            )
            subparser.add_argument(
                '--advanced', action="store_true", help="Open advanced configuration of autosubmit")
            subparser.add_argument(
                "--database-backend",
                choices=("sqlite", "postgres"),
                default="sqlite",
                help="Select the database backend to use. Default is sqlite.",
            )
            subparser.add_argument(
                "--database-conn-url", default=None,
                help="Database connection URL string. Required for postgres backend."
            )
            subparser.add_argument(
                "-db",
                "--databasepath",
                default=None,
                help="path to SQLite database. Defaults to $HOME/autosubmit if not supplied. "
                     "Required for SQLite backend.",
            )
            subparser.add_argument(
                '-dbf', '--databasefilename', default=None, help='database filename')
            subparser.add_argument('-lr', '--localrootpath', default=None, help='path to store experiments. Defaults to $HOME/autosubmit if not supplied')
            subparser.add_argument('-pc', '--platformsconfpath', default=None, help='path to platforms.yml file to '
                                                                                    'use by default. Optional')
            subparser.add_argument('-jc', '--jobsconfpath', default=None, help='path to jobs.yml file to use by '
                                                                               'default. Optional')
            subparser.add_argument(
                '-sm', '--smtphostname', default=None, help='SMTP server hostname. Optional')
            subparser.add_argument(
                '-mf', '--mailfrom', default=None, help='Notifications sender address. Optional')
            group = subparser.add_mutually_exclusive_group()
            group.add_argument('--all', action="store_true",
                               help='configure for all users')
            group.add_argument('--local', action="store_true", help='configure only for using Autosubmit from this '
                                                                    'path')

            # Test Case
            subparser = subparsers.add_parser(
                'testcase', description='create test case experiment')
            group = subparser.add_mutually_exclusive_group()
            group.add_argument(
                '-y', '--copy', help='makes a copy of the specified experiment')
            group.add_argument('-min', '--minimal_configuration', action='store_true',
                               help='creates a new experiment with minimal configuration, usually combined with -repo')
            subparser.add_argument(
                '-d', '--description', required=True, help='description of the test case')
            subparser.add_argument('-c', '--chunks', help='chunks to run')
            subparser.add_argument('-m', '--member', help='member to run')
            subparser.add_argument('-s', '--stardate', help='stardate to run')
            subparser.add_argument(
                '-H', '--HPC', required=True, help='HPC to run experiment on it')

            subparser.add_argument('-repo', '--git_repo', type=str, default="", required=False,
                                   help='sets a git repository for the experiment')
            subparser.add_argument('-b', '--git_branch', type=str, default="", required=False,
                                   help='sets a git branch for the experiment')
            subparser.add_argument('-conf', '--git_as_conf', type=str, default="", required=False,
                                   help='sets the git path to as_conf')
            subparser.add_argument('-local', '--use_local_minimal', required=False, action="store_true",
                                   help='uses local minimal file instead of git')
            # Test
            subparser = subparsers.add_parser(
                'test', description='test experiment')
            subparser.add_argument('expid', help='experiment identifier')
            subparser.add_argument(
                '-c', '--chunks', required=True, help='chunks to run')
            subparser.add_argument('-m', '--member', help='member to run')
            subparser.add_argument('-s', '--stardate', help='stardate to run')
            subparser.add_argument(
                '-H', '--HPC', help='HPC to run experiment on it')
            subparser.add_argument(
                '-b', '--branch', help='branch of git to run (or revision from subversion)')
            subparser.add_argument('-v', '--update_version', action='store_true',
                                   default=False, help='Update experiment version')
            # Refresh
            subparser = subparsers.add_parser(
                'refresh', description='refresh project directory for an experiment')
            subparser.add_argument('expid', help='experiment identifier')
            subparser.add_argument('-mc', '--model_conf', default=False, action='store_true',
                                   help='overwrite model conf file')
            subparser.add_argument('-jc', '--jobs_conf', default=False, action='store_true',
                                   help='overwrite jobs conf file')
            subparser.add_argument('-v', '--update_version', action='store_true',
                                   default=False, help='Update experiment version')
            # Update Version
            subparser = subparsers.add_parser(
                'updateversion', description='refresh experiment version')
            subparser.add_argument('expid', help='experiment identifier')
            subparser.add_argument('-v', '--update_version', action='store_true',
                                   default=False, help='Update experiment version')
            # Provenance
            subparser = subparsers.add_parser(
                'provenance', description='Produce provenance for autosubmit')
            subparser.add_argument('expid', help='experiment identifier')
            subparser.add_argument('--rocrate', action='store_true', default=False,
                                   help='Produce an RO-Crate file')
            # Archive
            subparser = subparsers.add_parser(
                'archive', description='archives an experiment')
            subparser.add_argument('expid', help='experiment identifier')
            subparser.add_argument('-nclean', '--noclean', default=False, action='store_true',
                                   help='Avoid Cleaning of experiment folder')
            subparser.add_argument('-uc', '--uncompress', default=False, action='store_true',
                                   help='Only does a container without compress')
            subparser.add_argument('-v', '--update_version', action='store_true',
                                   default=False, help='Update experiment version')
            subparser.add_argument('--rocrate', action='store_true', default=False,
                                   help='Produce an RO-Crate file')
            # Unarchive
            subparser = subparsers.add_parser(
                'unarchive', description='unarchive an experiment')

    @staticmethod
    def run_command(args: argparse.Namespace):
        expid = "None"

        if hasattr(args, 'expid'):
            expid = args.expid
        if args.command != "configure" and args.command != "install":
            Autosubmit._init_logs(args, args.logconsole, args.logfile, expid)
        elif args.command == 'expid':
            return Autosubmit.expid(args.description, args.HPC, args.copy, args.dummy, args.minimal_configuration,
                                    args.git_repo, args.git_branch, args.git_as_conf, args.operational, args.testcase,
                                    args.evaluation, args.use_local_minimal) != ''
        elif args.command == 'delete':
            return delete_experiment(args.expid, args.force)
        elif args.command == 'stats':
            return Autosubmit.statistics(args.expid, args.filter_type, args.filter_period, args.output,
                                         args.section_summary, args.jobs_summary, args.hide)
        elif args.command == 'recovery':
            if args.no_recover_logs:
                warnings.warn('no_recover_logs is deprecated and will be removed in a future major release!')
            return Autosubmit.recovery(
                args.expid,
                args.noplot,
                args.save,
                args.all,
                args.hide,
                args.group_by,
                args.expand,
                args.expand_status,
                args.detail,
                args.force,
                args.offline,
                args.list,
                args.filter_chunks,
                args.filter_status,
                args.filter_type,
            )
        elif args.command == 'inspect':
            return Autosubmit.inspect(args.expid, args.list, args.filter_chunks, args.filter_status,
                                      args.filter_type, args.force, args.check_wrapper, args.quick)
        elif args.command == 'describe':
            return Autosubmit.describe(args.expid, args.user)
        elif args.command == 'migrate':
            raise AutosubmitCritical('The command migrate was removed and will be added again in a future release')
        elif args.command == 'configure':
            return Autosubmit.configure(
                args.advanced,
                args.databasepath,
                args.databasefilename,
                args.localrootpath,
                args.platformsconfpath,
                args.jobsconfpath,
                args.smtphostname,
                args.mailfrom,
                args.all,
                args.local,
                args.database_backend,
                args.database_conn_url,
            )
        elif args.command == 'testcase':
            if args.chunks:
                warnings.warn('chunks is deprecated and will be removed in a future major release!')
            if args.member:
                warnings.warn('member is deprecated and will be removed in a future major release!')
            if args.stardate:
                warnings.warn('stardate is deprecated and will be removed in a future major release!')
            return Autosubmit.testcase(args.description, args.HPC, args.copy, args.minimal_configuration, args.git_repo,
                                       args.git_branch, args.git_as_conf, args.use_local_minimal)
        elif args.command == 'refresh':
            return Autosubmit.refresh(args.expid, args.model_conf, args.jobs_conf)
        elif args.command == 'updateversion':
            return Autosubmit.update_version(args.expid)
        elif args.command == 'provenance':
            return Autosubmit.provenance(args.expid, rocrate=args.rocrate)
        elif args.command == 'archive':
            return Autosubmit.archive(args.expid, noclean=args.noclean, uncompress=args.uncompress,
                                      rocrate=args.rocrate)

    @staticmethod
    def generate_as_config(
            exp_id: str,
            dummy: bool = False,
            minimal_configuration: bool = False,
            local: bool = False,
            parameters: dict[str, dict | list | str] | None = None
    ) -> None:
        """Retrieve the configuration from autosubmit.config package.

        :param exp_id: Experiment ID
        :param dummy: Whether the experiment is a dummy one or not.
        :param minimal_configuration: Whether the experiment is configured with minimal configuration or not.
        :param local: Whether the experiment project type is local or not.
        :param parameters: Optional list of parameters to be used when processing the configuration files.
        :return: None
        """

        def _add_comments_to_yaml(yaml_data, parameters, keys=None):
            """A recursive generator that visits every leaf node and yields the flatten parameter. """
            if keys is None:
                keys = []
            if isinstance(yaml_data, dict):
                for key, value in yaml_data.items():
                    if isinstance(value, dict):
                        _add_comments_to_yaml(value, parameters, [*keys, key])
                    else:
                        parameter_key = '.'.join([*keys, key]).upper()
                        if parameter_key in parameters:
                            comment = parameters[parameter_key]
                            yaml_data.yaml_set_comment_before_after_key(key, before=comment, indent=yaml_data.lc.col)

        def _recurse_into_parameters(parameters: dict[str, dict | list | str], keys=None) -> Generator:
            """Recurse into the ``PARAMETERS`` dictionary, and emits a dictionary.

            The key in the dictionary is the flattened parameter key/ID, and the value
            is the parameter documentation.

            :param parameters: Global parameters dictionary.
            :param keys: For recursion, the accumulated keys.
            :return: A dictionary with the
            """
            if keys is None:
                keys = []
            if isinstance(parameters, dict):
                for key, value in parameters.items():
                    if isinstance(value, dict):
                        yield from _recurse_into_parameters(value, [*keys, key])
                    else:
                        key = key.upper()
                        # The parameters have some keys that contain ``${PARENT}.key`` as that is
                        # how they are displayed in the Sphinx docs. So we need to detect it and
                        # handle it. p.s. We also know the max-length of the parameters dict is 2!
                        # See the ``autosubmit.helpers.parameters`` module for more.
                        if not key.startswith(f'{keys[0]}.'):
                            yield '.'.join([*keys, key]).upper(), value
                        else:
                            yield key, value

        template_files = [file.name for file in (read_files('autosubmit.config') / 'files').iterdir() if file.is_file()]
        if parameters is None:
            parameters = {}
        parameter_comments: dict = dict(_recurse_into_parameters(parameters))

        for as_conf_file in template_files:
            origin = str(read_files('autosubmit.config') / f'files/{as_conf_file}')
            target = None
            if dummy:
                # Create a ``dummy.yml`` file.
                if as_conf_file.endswith('dummy.yml'):
                    file_name = f'{as_conf_file.split("-")[0]}_{exp_id}.yml'
                    target = Path(BasicConfig.LOCAL_ROOT_DIR, exp_id, 'conf', file_name)
            elif minimal_configuration:
                # Create a ``minimal.yml`` file.
                #
                # Here we have two minimal configuration files that we can copy, the local or the git files.
                # The function knows whether it is a local through the ``local`` argument, and that defines
                # which files we will copy (``local-minimal.yml`` if ``local``, ``git-minimal.yml`` otherwise.)
                if (local and as_conf_file.endswith("local-minimal.yml")) or (
                        not local and as_conf_file.endswith('git-minimal.yml')):
                    target = Path(BasicConfig.LOCAL_ROOT_DIR, exp_id, 'conf/minimal.yml')
            elif not as_conf_file.endswith('dummy.yml') and not as_conf_file.endswith('minimal.yml'):
                # Create any other file that is not ``dummy.yml`` nor ``minimal.yml``.
                file_name = f'{Path(as_conf_file).stem}_{exp_id}.yml'
                target = Path(BasicConfig.LOCAL_ROOT_DIR, exp_id, 'conf', file_name)

            # Here we annotate the copied configuration with comments from the Python source code.
            # This means the YAML configuration files contain the exact same comments from our
            # Python code, which is also displayed in our Sphinx documentation (be careful with what
            # you write!)
            #
            # The previous code was simply doing a shutil(origin, target). This does not modify
            # much that logic, except we add comments before writing the copy...
            if origin and target:
                with open(origin, 'r') as input, open(target, 'w+') as output:
                    yaml = YAML(typ='rt')
                    yaml_data = yaml.load(input)
                    _add_comments_to_yaml(yaml_data, parameter_comments)
                    yaml.dump(yaml_data, output)

    @staticmethod
    def expid(
        description,
        hpc="",
        copy_id="",
        dummy=False,
        minimal_configuration=False,
        git_repo="",
        git_branch="",
        git_as_conf="",
        operational=False,
        testcase=False,
        evaluation=False,
        use_local_minimal=False,
    ) -> str:
        """Create a new experiment.

        :param description: Description of the experiment.
        :param hpc: Name of the target platform where the experiment will run.
        :param copy_id: Identifier of an existing experiment to copy.
        :param dummy: If ``True``, create a dummy experiment.
        :param minimal_configuration: If ``True``, create the experiment using a minimal configuration.
        :param git_repo: URL of the Git repository to clone.
        :param git_branch: Git branch to clone.
        :param git_as_conf: Path to the Autosubmit configuration file in the Git repository.
        :param operational: If ``True``, create an operational experiment.
        :param testcase: If ``True``, create a test case experiment.
        :param evaluation: If ``True``, create an evaluation experiment.
        :param use_local_minimal: If ``True``, use the local minimal configuration instead of the Git one.
        :return: Identifier of the newly created experiment.
        """
        root_folder = Path(BasicConfig.LOCAL_ROOT_DIR)
        if description is None:
            raise AutosubmitCritical("You must provide an experiment description (-d)", 7011)
        if hpc is None and not minimal_configuration:
            raise AutosubmitCritical("You must provide an HPC (-H)", 7011)
        autosubmit_version = Autosubmit.autosubmit_version
        # Register the experiment in the database
        # Copy another experiment from the database
        if copy_id:
            copy_id_folder = root_folder / copy_id
            if not copy_id_folder.exists():
                raise AutosubmitCritical(f"Experiment does not exist: {copy_id}", 7011)
            if minimal_configuration:
                conf_dir = Path(copy_id_folder) / "conf"
                if not Path(conf_dir / 'minimal.yml').is_file() and not Path(conf_dir / 'minimal.yaml').is_file():
                    raise AutosubmitCritical("Cannot copy an experiment that does not have a minimal.yml file", 7011)
            exp_id = copy_experiment(
                copy_id,
                description,
                autosubmit_version,
                testcase,
                operational,
                evaluation,
            )
        else:
            # Create a new experiment from scratch
            exp_id = new_experiment(description, autosubmit_version, testcase, operational, evaluation)

        if exp_id == '':
            raise AutosubmitCritical("Autosubmit failed to create an expid", 7011)

        # Create the experiment structure
        Log.info("Generating folder structure...")

        exp_folder = root_folder / Path(exp_id)
        try:
            Log.info(f"Experiment folder: {exp_folder}")
            create_required_folders(exp_id, exp_folder)
        except OSError as e:
            with suppress(Exception):
                delete_experiment(exp_id, True)
            raise AutosubmitCritical(f"Error creating the experiment structure: {str(e)}", 7011)
        # Create the experiment configuration
        Log.info("Generating configuration files...")
        try:
            if copy_id != '' and copy_id is not None:
                # Copy the configuration from selected experiment
                copy_as_config(exp_id, copy_id)
            else:
                # Create a new configuration
                Autosubmit.generate_as_config(exp_id, dummy, minimal_configuration, use_local_minimal)
        except Exception as e:
            with suppress(Exception):
                delete_experiment(exp_id, True)
            raise AutosubmitCritical(f"Error creating the experiment configuration: {str(e)}", 7011)
        # Change template values by default values specified from the commandline
        try:
            if use_local_minimal and is_git_repo(git_repo):
                git_repo = ""
                git_branch = ""
            as_conf_default_values(Autosubmit.autosubmit_version, exp_id, hpc, minimal_configuration, git_repo,
                           git_branch, git_as_conf)
        except Exception as e:
            with suppress(Exception):
                delete_experiment(exp_id, True)
            raise AutosubmitCritical(f"Error setting the default values: {str(e)}", 7011)

        # Try to update the experiment details
        try:
            ExperimentDetails(exp_id).save_update_details()
        except Exception as e:
            Log.warning(f"Could not update experiment details for {exp_id}. Omitting this step.")
            Log.debug(f"Error calling save_update_details: {str(e)}")

        Log.result(f"Experiment {exp_id} created")
        return exp_id

    @staticmethod
    def inspect(expid: str, lst: str, filter_chunks: str, filter_status: str, filter_section: str, force=False,
                check_wrapper=False, quick=False) -> bool:
        """Generates cmd files experiment.

        :param expid: Identifier of experiment to be run
        :param lst: Optional list of job names to filter for inspect.
        :param filter_chunks: Optional list of chunk identifiers to filter for inspect.
        :param filter_status: Optional list of job statuses to filter for inspect.
        :param filter_section: Optional list of job sections to filter for inspect.
        :param force: If true, forces the generation of all cmd files.
        :param check_wrapper: If true, checks the wrapper.
        :param quick: If true, performs a quick inspect.
        :return: True if run to the end, False otherwise
        :raises AutosubmitCritical: If there is a critical error during the inspection process.
        """

        try:
            Log.info(f"Inspecting experiment {expid}")
            exp_path = Path(BasicConfig.LOCAL_ROOT_DIR) / expid
            tmp_path = exp_path / BasicConfig.LOCAL_TMP_DIR
            if (tmp_path / 'autosubmit.lock').exists():
                locked = True
            else:
                locked = False
            Log.info("Starting inspect command")
            os.system('clear')
            signal.signal(signal.SIGINT, signal_handler)
            as_conf = AutosubmitConfig(expid, BasicConfig, YAMLParserFactory())
            as_conf.check_conf_files(True)
            as_conf.get_project_type()
            safetysleeptime = as_conf.get_safetysleeptime()
            Log.debug(f"The Experiment name is: {expid}")
            Log.debug(f"Sleep: {safetysleeptime}")

            job_list = Autosubmit.load_job_list(
                expid, as_conf, full_load=True)
            job_list.clear_wrappers_db(preview=True)

            job_list.packages_dict = {}
            job_list.job_package_map = {}

            Log.debug(f"Length of the jobs list: {len(job_list)}")

            # variables to be updated on the fly
            safetysleeptime = as_conf.get_safetysleeptime()
            Log.debug(f"Sleep: {safetysleeptime}")
            # Generate
            Log.info("Starting to generate cmd scripts")
            jobs = []
            jobs_cw = []

            if not isinstance(job_list, type([])):
                if check_wrapper and (not locked or (force and locked)):
                    job_list.clear_wrappers_db(preview=True)
                    Log.info("Generating all cmd script adapted for wrappers")
                    jobs = job_list.get_uncompleted()
                    if force:
                        jobs_cw = job_list.get_completed()
                else:
                    if locked:
                        Log.warning("There is a .lock file and not -f, generating only all unsubmitted cmd scripts")
                        jobs = job_list.get_unsubmitted()
                    elif force:
                        Log.info("Overwriting all cmd scripts")
                        jobs = job_list.get_job_list()
                    else:
                        Log.info("Generating cmd scripts only for selected jobs")
                        jobs = job_list.get_job_list()
                        if filter_section or filter_chunks or filter_status or lst:
                            Autosubmit._validate_job_filters(
                                as_conf,
                                job_list,
                                lst,
                                filter_chunks,
                                filter_status,
                                filter_section,
                            )

                            selected_job_names = apply_job_filters(
                                job_list=job_list,
                                base_job_names={job.name for job in jobs},
                                filter_section=filter_section,
                                filter_chunk=filter_chunks,
                                filter_status=filter_status,
                                filter_list=lst,
                                filter_sections_splits_fn=Autosubmit._filter_sections_splits,
                                filter_chunks_fn=Autosubmit._filter_jobs_by_chunks_splits,
                                status_from_str_fn=Autosubmit._get_status,
                            )

                            jobs = [job for job in jobs if job.name in selected_job_names]
                        else:
                            jobs = job_list.get_job_list()
            if quick:
                wrapped_sections = []
                if check_wrapper:
                    job_list.clear_wrappers_db(preview=True)
                    for wrapper_data in as_conf.experiment_data.get("WRAPPERS", {}).values():
                        if isinstance(wrapper_data, dict):
                            jobs_in_wrapper = wrapper_data.get("JOBS_IN_WRAPPER", [])
                            wrapped_sections.extend(jobs_in_wrapper)
                            wrapped_sections = list(set(wrapped_sections))
                jobs_aux = []
                sections_added = set()
                for job in jobs:
                    if job.section not in sections_added or job.section in wrapped_sections:
                        sections_added.add(job.section)
                        jobs_aux.append(job)
                jobs = jobs_aux
                del jobs_aux
                sections_added = set()
                jobs_aux = []
                for job in jobs_cw:
                    if job.section not in sections_added or job.section in wrapped_sections:
                        sections_added.add(job.section)
                        jobs_aux.append(job)
                    jobs_cw = jobs_aux
                del jobs_aux
            file_paths = ""

            if isinstance(jobs, type([])):
                for job in jobs:
                    file_paths += f"{str(tmp_path / (job.name + '.cmd'))} | {job.file}\n"
                    job.status = Status.WAITING

                Autosubmit.generate_scripts_andor_wrappers(
                    as_conf, job_list, only_wrappers=False, jobs=jobs)
            if len(jobs_cw) > 0:
                for job in jobs_cw:
                    file_paths += f"{str(tmp_path / (job.name + '.cmd'))}\n"
                    job.status = Status.WAITING
                Autosubmit.generate_scripts_andor_wrappers(
                    as_conf, job_list, False)
            Log.info("No more scripts to generate, you can proceed to check them manually")
            Log.result(file_paths)

        except AutosubmitCritical:
            raise
        except AutosubmitError:
            raise
        except BaseException:
            raise
        return 1

    @staticmethod
    def statistics(expid: str, filter_type: str, filter_period: int, file_format: str, section_summary: bool,
                   jobs_summary: bool, hide: bool) -> bool:
        """Plots statistics graph for a given experiment.
        Plot is created in experiment's plot folder with name <expid>_<date>_<time>.<file_format>

        :param expid: Identifier of the experiment to plot.
        :param filter_type: section of the jobs to plot
        :param filter_period: period to plot
        :param file_format: plot's file format. It can be pdf, png, ps or svg
        :param section_summary: shows summary statistics
        :param jobs_summary: shows jobs statistics
        :param hide: hides plot window
        """
        from .monitor.monitor import Monitor

        try:
            Log.info("Loading jobs...")
            as_conf = AutosubmitConfig(expid, BasicConfig, YAMLParserFactory())
            as_conf.check_conf_files(False)

            os.path.join(BasicConfig.LOCAL_ROOT_DIR, expid, 'db')
            job_list = Autosubmit.load_job_list(expid, as_conf, new=False)
            for job in job_list.get_job_list():
                job.update_parameters(as_conf, set_attributes=True)
            Log.debug("Job list restored from db")
            jobs = StatisticsUtils.filter_by_section(job_list.get_job_list(), filter_type)
            jobs, period_ini, period_fi = StatisticsUtils.filter_by_time_period(jobs, filter_period)
            # Package information
            queue_time_fixes = {}
            if job_list.packages_dict:
                current_table_structure = job_list.graph_dict
                subjobs = []
                for job in job_list.get_job_list():
                    # find associated_wrapper
                    job_info = JobList.retrieve_times(job.status, job.name, job._tmp_path, make_exception=True,
                                                      job_times=None, seconds=True, job_data_collection=None)
                    time_total = (job_info.queue_time + job_info.run_time) if job_info else 0
                    subjobs.append(
                        SubJob(job.name,
                               job_list.job_package_map.get(job.id, None),
                               job_info.queue_time if job_info else 0,
                               job_info.run_time if job_info else 0,
                               time_total,
                               job_info.status if job_info else Status.UNKNOWN)
                    )
                queue_time_fixes = SubJobManager(subjobs, job_list.job_package_map, job_list.packages_dict,
                                                 current_table_structure).get_collection_of_fixes_applied()

            if len(jobs) > 0:
                try:
                    Log.info("Plotting stats...")
                    monitor_exp = Monitor(edge_info=job_list.graph_dict_by_job_name)
                    # noinspection PyTypeChecker
                    report_created = monitor_exp.generate_output_stats(expid, jobs, file_format, hide, section_summary,
                                                                       jobs_summary, period_ini, period_fi,
                                                                       queue_time_fixes)
                    report_message = "Statistics plot ready" if report_created else "No statistics plot produced."
                    Log.result(report_message)
                except Exception as e:
                    raise AutosubmitCritical(
                        "Stats couldn't be shown", 7061, str(e))
            else:
                Log.info(f"There are no {filter_type} jobs in the period from {period_ini} to {period_fi}...")
        except BaseException as e:
            raise AutosubmitCritical("Stats couldn't be generated. Check trace for more details", 7061, str(e))
        return True

    @staticmethod
    def online_recovery(as_conf: AutosubmitConfig, platforms: list[ParamikoPlatform], job_list: JobList,
                        offline: bool = False) -> list[str]:
        """Return a list of completed job names recovered from the given platforms.

        Test each platform connection and collect completed job names. If a platform
        is not reachable and ``offline`` is True, recover completed jobs from the
        experiment history for that platform. On unrecoverable connection errors
        raise ``AutosubmitCritical``.

        :param as_conf: Autosubmit configuration object.
        :param platforms: Sequence of Platform objects to query.
        :param job_list: JobList used to recover completed jobs when offline.
        :param offline: If True, proceed with offline recovery when a platform is not reachable.
        :return: List of completed job names (may be empty).
        :raises AutosubmitCritical: If a platform is unreachable and offline is False,
                                    or if fetching completed job names fails.
        """
        completed_jobnames = set()
        for p in platforms:
            message = p.test_connection(as_conf)
            if not p.connected:
                if offline:
                    Log.warning(
                        f"Platform {p.name} is not reachable, proceeding with offline recovery for this platform")
                    completed_jobnames.update(job_list.recover_all_completed_jobs_from_exp_history(p))
                else:
                    raise AutosubmitCritical(f"Couldn't connect to platform {p.name} during recovery: {message}", 7050)
            else:
                # Fetch completed jobs from platform
                completed_jobnames.update(p.get_completed_job_names())

        return list(completed_jobnames)

    @staticmethod
    def recovery(
            expid: str,
            noplot: bool,
            save: bool,
            all_jobs: bool,
            hide: bool,
            group_by: str | None = None,
            expand: list[str] | None = None,
            expand_status: list[str] | None = None,
            detail: bool = False,
            force: bool = False,
            offline: bool = False,
            filter_list: str | None = None,
            filter_chunks: str | None = None,
            filter_status: str | None = None,
            filter_section: str | None = None,

    ) -> bool:
        """Recover job statuses for an experiment and update the job list.

        Return True when the recovery completed successfully.

        :param expid: Experiment identifier.
        :param noplot: If True, do not generate a plot.
        :param save: If True, persist changes to the job list.
        :param all_jobs: If True, recover all jobs; otherwise only active jobs.
        :param hide: If True, hide GUI/windows when generating plots.
        :param group_by: Optional grouping key for display.
        :param expand: Optional list of job names/sections to expand in the view.
        :param expand_status: Optional list of statuses to expand in the view.
        :param detail: If True, produce a more detailed (and more expensive) textual representation.
        :param force: If True, cancel active jobs before recovery.
        :param offline: If True, avoid connecting to remote platforms and use offline recovery.
        :param filter_list: Optional list of job names to filter for recovery.
        :param filter_chunks: Optional list of chunk identifiers to filter for recovery.
        :param filter_status: Optional list of job statuses to filter for recovery.
        :param filter_section: Optional list of job sections to filter for recovery.
        :return: True if recovery ran successfully, False otherwise.
        :raises AutosubmitCritical: On configuration/IO failures.
        """
        if not save:
            Log.warning("Changes will be NOT saved to the jobList. Use -s option to save")

        as_conf = AutosubmitConfig(expid, BasicConfig, YAMLParserFactory())
        as_conf.check_conf_files(True)
        Log.info(f'Recovering experiment {expid}')
        job_list = Autosubmit.load_job_list(expid, as_conf, new=False, monitor=True)
        as_conf.check_conf_files(False)

        # Getting output type provided by the user in config, 'pdf' as default
        hpcarch = as_conf.get_platform()

        submitter = ParamikoSubmitter(as_conf)
        # TODO: Rebase check if this still works
        # Changed to check the platforms in used by iterating the configuration instead of the whole job_list
        platforms_to_test: set[ParamikoPlatform] = set()
        for section, section_data in as_conf.jobs_data.items():
            if "PLATFORM" in section_data and section_data["PLATFORM"] in submitter.platforms:
                platforms_to_test.add(submitter.platforms[section_data["PLATFORM"]])

        if hpcarch in submitter.platforms:
            platforms_to_test.add(submitter.platforms[hpcarch])

        completed_jobnames = Autosubmit.online_recovery(as_conf, platforms_to_test, job_list, offline)
        current_active_jobs = job_list.get_in_queue()
        if current_active_jobs and not (force and save):
            raise AutosubmitCritical(f"Experiment can't be recovered due being {len(current_active_jobs)} "
                                     f"active jobs in your experiment, If you want to recover the experiment,"
                                     f" please use the flag -f and all active jobs will be cancelled. "
                                     f"Be warned that -f and --offline won't cancel jobs if the connection can't be established",
                                     7053)
        elif current_active_jobs and force and save and not offline:
            all_connected = True
            for p in platforms_to_test:
                if not p.connected:
                    all_connected = False
                    Log.warning(f"Platform {p.name} is not reachable")
            if not all_connected:
                raise AutosubmitCritical(
                    "You can use --offline and -f to avoid cancelling jobs",
                    7050)
        # TODO: https://github.com/BSC-ES/autosubmit/issues/1251 don't need force flag
        if save:
            offline_jobs = []
            for job in current_active_jobs:
                if not job.id:
                    Log.warning(f"Skipping cancellation of job with invalid ID: {job.id}")
                    continue

                if offline or not job.platform.connected or job.platform_name not in submitter.platforms:
                    offline_jobs.append(job.name)
                else:
                    job.platform_name = as_conf.jobs_data.get(job.section, {}).get("PLATFORM", hpcarch).upper()
                    # noinspection PyTypeChecker
                    job.platform = submitter.platforms[job.platform_name]
                    try:
                        job.platform.send_command(f"{job.platform.cancel_cmd} {job.id}", ignore_log=True)
                    except AutosubmitError as e:
                        # Not sure if this is the best way to check for invalid job id error for non-slurm
                        if "invalid job id" in e.message.lower():
                            Log.warning(
                                f"Job {job.name} could not be cancelled because it was not found on the platform")
                        else:
                            Log.warning(f"Job {job.name} could not be cancelled: {e.message}")
            if offline_jobs:
                Log.warning(f"Jobs {''.join(offline_jobs)} could not be cancelled due to offline mode.")

        output_type = as_conf.get_output_type()

        if all_jobs:
            jobs_to_recover = job_list.get_job_list()
        else:
            jobs_to_recover = job_list.get_active()

        selected_job_names = {job.name for job in jobs_to_recover}

        # filters will be applied to all_jobs or only active_jobs, depending on the all_jobs flag
        if filter_section or filter_chunks or filter_status or filter_list:
            # Validate filters. Raises AutosubmitCritical if any filter is invalid, with a message specifying the issue.
            Autosubmit._validate_job_filters(
                as_conf,
                job_list,
                filter_list,
                filter_chunks,
                filter_status,
                filter_section,
            )

            # Starts the filtering process
            Log.info("Filtering jobs...")

            selected_job_names = apply_job_filters(
                job_list=job_list,
                base_job_names=selected_job_names,
                filter_section=filter_section,
                filter_chunk=filter_chunks,
                filter_status=filter_status,
                filter_list=filter_list,
                filter_sections_splits_fn=Autosubmit._filter_sections_splits,
                filter_chunks_fn=Autosubmit._filter_jobs_by_chunks_splits,
                status_from_str_fn=Autosubmit._get_status,
            )

        jobs_to_recover = [
            job for job in jobs_to_recover if job.name in selected_job_names
        ]

        Log.info(f"The selected number of jobs to recover is {len(jobs_to_recover)}")

        try:
            for job in jobs_to_recover:
                if job.name in completed_jobnames:
                    job.status = Status.COMPLETED
                    Log.info(f"CHANGED job '{job.name}' status to COMPLETED")

                elif job.status != Status.SUSPENDED:
                    job.status = Status.WAITING
                    job.fail_count = 0
                    job.updated_log = 0
                    job.updated_stats = 0
                    job.log_recovery_call_count = 0
                    job.wrapper_type = None
                    Log.info(f"CHANGED job '{job.name}' status to WAITING")

            job_list.check_completed_jobs_after_recovery()

            Log.info("Updating the jobs list")
            job_list.update_list(as_conf)

            if save:
                job_list.recover_last_data()
                job_list.save_jobs(reset_log_counters=True)
                job_list.save_edges()
            else:
                Log.warning('Changes NOT saved to the jobList. Use -s option to save')

            Log.result("Recovery finalized")

        except Exception as e:
            raise AutosubmitCritical("Couldn't restore the experiment workflow", 7040, str(e))

        # The expand/group was not covered before, in this PR it was just moved from be mandatory to optional
        # Added TRY EXCEPT for plotting and detail to avoid recovery failure (as the jobs were recovered)
        try:
            if not noplot:
                from .monitor.monitor import Monitor
                status = []
                if group_by:
                    if expand_status:
                        if isinstance(expand_status, str):
                            for s in expand_status.split():
                                status.append(Autosubmit._get_status(s.upper()))
                        elif isinstance(expand_status, list):
                            for s in expand_status:
                                status.append(Autosubmit._get_status(s.upper()))
                        else:
                            Log.warning(
                                "Grouping status has an invalid format, it should be a string or a list of strings")
                job_grouping = JobGrouping(group_by, copy.deepcopy(job_list.get_job_list()), job_list,
                                           expand_list=expand,
                                           expanded_status=status)
                groups_dict = job_grouping.group_jobs()
                Log.info("\nPlotting the jobs list...")
                monitor_exp = Monitor(edge_info=job_list.graph_dict_by_job_name)
                monitor_exp.generate_output(
                    expid,
                    job_list.get_job_list(),
                    os.path.join(BasicConfig.LOCAL_ROOT_DIR, expid, "tmp", f"LOG_{expid}"),
                    output_format=output_type,
                    packages=list(job_list.job_package_map.values()),
                    show=hide,
                    groups=groups_dict,
                    job_list_object=job_list,
                )
        except Exception as e:
            Log.warning("An error has occurred while plotting the jobs list after recovery. "
                        f"Check if you have X11 redirection and an img viewer correctly set. Trace: {str(e)}")
        try:
            if detail:
                Autosubmit.detail(job_list)
        except Exception as e:
            Log.warning(
                f"An error has occurred while generating the detailed view of the jobs after recovery. Trace: {str(e)}")

        return True

    @staticmethod
    def describe(input_experiment_list="*", get_from_user=""):
        """Show details for the specified experiment.

        :param input_experiment_list: experiments identifier:
        :param get_from_user: user to get the experiments from
        :return: tuple with user, created time, model, branch, and HPC
        """
        if get_from_user == "*" or get_from_user == "":
            get_from_user = pwd.getpwuid(os.getuid())[0]

        user = created = model = branch = hpc = ""
        not_described_experiments = []
        experiments_ids_not_in_db = []

        if ',' in input_experiment_list:
            requested = [e.strip().lower() for e in input_experiment_list.split(',') if e.strip()]
        elif '*' in input_experiment_list:
            requested = None  # all experiments
        else:
            requested = [e.strip().lower() for e in input_experiment_list.split(' ') if e.strip()]

        if requested is None:
            experiments_ids = sorted(get_experiment_expids())
        else:
            found = get_experiment_expids(expids=requested)
            experiments_ids = []
            for e in requested:
                (experiments_ids if e in found else experiments_ids_not_in_db).append(e)

        if experiments_ids_not_in_db:
            Log.warning(f"Experiments not found in the database, skipping: {experiments_ids_not_in_db}")

        for experiment_id in experiments_ids:
            exp_path = Path(BasicConfig.LOCAL_ROOT_DIR).joinpath(experiment_id)
            if exp_path.is_dir():
                with suppress(OSError, KeyError, TypeError):
                    folder_owner = pwd.getpwuid(exp_path.stat().st_uid).pw_name
                    if folder_owner != get_from_user:
                        continue
            try:
                try:
                    # Preferred source of truth: the on-disk config files.
                    as_conf = AutosubmitConfig(experiment_id, BasicConfig, YAMLParserFactory())
                    as_conf.check_conf_files(False, no_log=True)

                    uid = int(Path(as_conf.conf_folder_yaml).stat().st_uid)
                    try:
                        user = pwd.getpwuid(uid).pw_name
                    except (KeyError, TypeError, OverflowError):
                        Log.warning("The user does not exist anymore in the system, using id instead")
                        user = str(uid)

                    created = datetime.datetime.fromtimestamp(
                        Path(as_conf.conf_folder_yaml).stat().st_mtime)

                    if as_conf.get_svn_project_url():
                        model = branch = as_conf.get_svn_project_url()
                    else:
                        model = as_conf.get_git_project_origin()
                        branch = as_conf.get_git_project_branch()
                    if model == "":
                        model = "Not Found"
                    if branch == "":
                        branch = "Not Found"

                    submitter = ParamikoSubmitter(as_conf=as_conf)
                    if not submitter.platforms:
                        return False
                    hpc = as_conf.get_platform()

                    description = get_experiment_description(experiment_id)
                    description = description[0][0] if description else ""
                except Exception as e:
                    Log.warning(f"Experiment files are not available: {str(e)}")
                    # Files are not available (e.g. archived): fall back to the
                    # last snapshot stored in the database.
                    snapshot = ExperimentDetails(experiment_id, init_reload=False).get_details()
                    if not snapshot:
                        raise
                    user = snapshot["user"]
                    created = snapshot["created"]
                    model = snapshot["model"]
                    branch = snapshot["branch"]
                    hpc = snapshot["hpc"]
                    description = get_experiment_description(experiment_id)
                    description = description[0][0] if description else ""
                    Log.info(f"Experiment '{experiment_id}' files not found; "
                            f"it may have been archived. Showing the last "
                            f"stored snapshot.")
                Log.result(f"Describing {experiment_id}")
                Log.result(f"Owner: {user}")
                Log.result(f"Location: {exp_path}")
                Log.result(f"Created: {created}")
                Log.result(f"Model: {model}")
                Log.result(f"Branch: {branch}")
                Log.result(f"HPC: {hpc}")
                Log.result(f"Description: {description}")
            except Exception as e:
                Log.warning(f'Failed to describe experiment {experiment_id}: {str(e)}')
                not_described_experiments.append(experiment_id)
        if len(not_described_experiments) > 0:
            Log.printlog(f"Could not describe the following experiments:\n{not_described_experiments}", Log.WARNING)
        if len(experiments_ids) == 1:
            # for backward compatibility or GUI
            return user, created, model, branch, hpc
        elif len(experiments_ids) == 0:
            Log.result(f"No experiments found for expid={input_experiment_list} and user {get_from_user}")
        return False

    @staticmethod
    def configure(
            advanced,
            database_path,
            database_filename,
            local_root_path,
            platforms_conf_path,
            jobs_conf_path,
            smtp_hostname,
            mail_from,
            machine: bool,
            local: bool,
            database_backend: str = "sqlite",
            database_conn_url: str = "",
    ):
        """Configure several paths for autosubmit: database, local root and others. Can be configured at system,
        user or local levels. Local level configuration precedes user level and user level precedes system
        configuration.

        :param advanced:
        :param database_path: path to autosubmit database
        :param database_filename: database filename
        :param local_root_path: path to autosubmit's experiments' directory
        :param platforms_conf_path: path to platforms conf file to be used as model for new experiments
        :param jobs_conf_path: path to jobs conf file to be used as model for new experiments
        :param machine: True if this configuration has to be stored for all the machine users
        :param local: True if this configuration has to be stored in the local path
        :param mail_from:
        :param smtp_hostname:
        :param database_backend: The system database backend. Defaults to sqlite.
        :param database_conn_url: The database connection URL.
        """
        try:
            home_path = Path.home()
            autosubmitapi_url = "http://192.168.11.91:8081" + " # Replace me?"
            # Setting default values
            if not advanced and database_path is None and local_root_path is None:
                database_path = home_path / 'autosubmit'
                local_root_path = home_path / 'autosubmit'
                global_logs_path = home_path / 'autosubmit/logs'
                structures_path = home_path / 'autosubmit/metadata/structures'
                historicdb_path = home_path / 'autosubmit/metadata/data'
                historiclog_path = home_path / 'autosubmit/metadata/logs'
                database_filename = "autosubmit.db"

            if database_backend == "sqlite":
                while database_path is None:
                    database_path = input("Introduce Database path: ")
                    if database_path.find("~/") < 0:
                        database_path = None
                        Log.error("Not a valid path. You must include '~/' at the beginning.")
                database_path = Path(database_path).expanduser().resolve()
                # if not os.path.exists(database_path):
                # Log.error("Database path does not exist.")
                # return False
                while database_filename is None:
                    database_filename = input("Introduce Database name: ")

            while local_root_path is None:
                local_root_path = input("Introduce path to experiments: ")
                if local_root_path.find("~/") < 0:
                    local_root_path = None
                    Log.error("Not a valid path. You must include '~/' at the beginning.")
            local_root_path = Path(local_root_path).expanduser().resolve()

            global_logs_path = local_root_path / 'logs'
            structures_path = local_root_path / 'metadata/structures'
            historicdb_path = local_root_path / 'metadata/data'
            historiclog_path = local_root_path / 'metadata/logs'

            if platforms_conf_path is not None and len(str(platforms_conf_path)) > 0:
                platforms_conf_path = Path(platforms_conf_path).expanduser().resolve()
                if not platforms_conf_path.exists():
                    Log.error("platforms.yml path does not exist.")
                    return False
            if jobs_conf_path is not None and len(str(jobs_conf_path)) > 0:
                jobs_conf_path = Path(jobs_conf_path).expanduser().resolve()
                if not os.path.exists(jobs_conf_path):
                    Log.error("jobs.yml path does not exist.")
                    return False

            rc_path: Path = get_rc_path(machine, local)

            with open(rc_path, 'w') as config_file:
                Log.info("Writing configuration file...")
                try:
                    parser = ConfigParser()
                    parser.add_section('database')
                    parser.set('database', 'backend', database_backend)
                    if database_backend == "postgres":
                        if database_conn_url is None:
                            raise AutosubmitCritical(
                                "You must provide a connection URL for the PostgreSQL database. "
                                "Try adding --database-conn-url=[YOUR_URL] to your configure command.", 7014)
                        parser.set('database', 'connection_url', str(database_conn_url))
                    else:
                        parser.set('database', 'path', str(database_path))
                        if database_filename is not None and len(str(database_filename)) > 0:
                            parser.set('database', 'filename', str(database_filename))
                    parser.add_section('local')
                    parser.set('local', 'path', str(local_root_path))
                    if (jobs_conf_path is not None and len(str(jobs_conf_path)) > 0) or (
                            platforms_conf_path is not None and len(str(platforms_conf_path)) > 0):
                        parser.add_section('conf')
                        if jobs_conf_path is not None:
                            parser.set('conf', 'jobs', str(jobs_conf_path))
                        if platforms_conf_path is not None:
                            parser.set('conf', 'platforms', str(platforms_conf_path))
                    if smtp_hostname is not None or mail_from is not None:
                        parser.add_section('mail')
                        parser.set('mail', 'smtp_server', smtp_hostname)
                        parser.set('mail', 'mail_from', mail_from)
                    parser.add_section("globallogs")
                    parser.set("globallogs", "path", str(global_logs_path))
                    parser.add_section("structures")
                    parser.set("structures", "path", str(structures_path))
                    parser.add_section("historicdb")
                    parser.set("historicdb", "path", str(historicdb_path))
                    parser.add_section("historiclog")
                    parser.set("historiclog", "path", str(historiclog_path))
                    parser.add_section("autosubmitapi")
                    parser.set("autosubmitapi", "url", autosubmitapi_url)
                    parser.write(config_file)
                    Log.result(f"Configuration file written successfully: \n\t{rc_path}")

                    paths_info = [
                        f"Local root path: {local_root_path}",
                        f"Database path: {database_path}",
                        f"Global logs path: {global_logs_path}",
                        f"Structures path: {structures_path}",
                        f"Historic DB path: {historicdb_path}",
                        f"Historic logs path: {historiclog_path}",
                    ]
                    sep = '\n\t- '
                    Log.result(sep.join(['Directories added to the configuration file:'] + paths_info))

                except (OSError) as e:
                    raise AutosubmitCritical(f"Can not write config file: {e.message}", 7012)
                except (OSError) as e:
                    raise AutosubmitCritical(f"Can not write config file: {e}", 7012)
        except (AutosubmitCritical, AutosubmitError):
            raise
        except BaseException as e:
            raise AutosubmitCritical(str(e), 7014)
        return True

    @staticmethod
    def refresh(expid: str, model_conf: bool, jobs_conf: bool):
        """Refresh project folder for given experiment

        :param model_conf:
        :param jobs_conf:
        :param expid: experiment identifier
        """
        try:
            as_conf = AutosubmitConfig(expid, BasicConfig, YAMLParserFactory())
            as_conf.reload(force_load=True)
            # as_conf.check_conf_files(False)
        except (AutosubmitError, AutosubmitCritical):
            raise
        except BaseException as e:
            raise AutosubmitCritical("Error while reading the configuration files", 7064, str(e))
        try:
            # FIXME: as_conf is not validated, so it never enters the if statement below.
            # Should be deleted.
            if "Expdef" in as_conf.wrong_config:
                as_conf.show_messages()
            project_type = as_conf.get_project_type()
            if Autosubmit._copy_code(as_conf, expid, project_type, True):
                Log.result("Project folder updated")
            Autosubmit._create_project_associated_conf(
                as_conf, model_conf, jobs_conf)
        except (AutosubmitError, AutosubmitCritical):
            raise
        except BaseException as e:
            raise AutosubmitCritical("  Download failed", 7064, str(e))
        return True

    @staticmethod
    def update_version(expid: str) -> bool:
        """Refresh experiment version with the current autosubmit version.

        :param expid: experiment identifier
        :return: True if successful, False otherwise
        """
        as_conf = AutosubmitConfig(expid, BasicConfig, YAMLParserFactory())
        as_conf.reload(force_load=True)
        as_conf.check_expdef_conf()

        Log.info(f"Changing {expid} experiment version from {as_conf.get_version()} to {Autosubmit.autosubmit_version}")
        as_conf.set_version(Autosubmit.autosubmit_version)
        update_experiment_description_version(expid, version=Autosubmit.autosubmit_version)

        return True

    @staticmethod
    def _create_project_associated_conf(as_conf: AutosubmitConfig, force_model_conf: bool,
                                        force_jobs_conf: bool) -> None:
        project_destiny = as_conf.get_file_project_conf()
        jobs_destiny = as_conf.get_file_jobs_conf()

        if as_conf.get_project_type() != 'none':
            if as_conf.get_file_project_conf():
                copy = True
                if os.path.exists(os.path.join(as_conf.get_project_dir(), as_conf.get_file_project_conf())):
                    if os.path.exists(project_destiny):
                        if force_model_conf:
                            os.rename(project_destiny, str(project_destiny) + "_backup")
                        else:
                            copy = False
                    if copy:
                        shutil.copyfile(os.path.join(as_conf.get_project_dir(), as_conf.get_file_project_conf()),
                                        project_destiny)

            if as_conf.get_file_jobs_conf():
                copy = True
                if os.path.exists(os.path.join(as_conf.get_project_dir(), as_conf.get_file_jobs_conf())):
                    if os.path.exists(jobs_destiny):
                        if force_jobs_conf:
                            os.rename(jobs_destiny, str(jobs_destiny) + "_backup")
                        else:
                            copy = False
                    if copy:
                        shutil.copyfile(os.path.join(as_conf.get_project_dir(), as_conf.get_file_jobs_conf()),
                                        jobs_destiny)

    @staticmethod
    def testcase(description, hpc=None, copy_id=None, minimal_configuration=False, git_repo=None, git_branch=None,
                 git_as_conf=None, use_local_minimal=False):
        """Method to conduct a test for a given experiment. It creates a new experiment for a given experiment with a
        given number of chunks with a random start date and a random member to be run on a random HPC.
        :param description: description of the experiment
        :param hpc: HPC to be used by the test. If None, a random HPC will be chosen
        :param copy_id: copy id to be used by the test. If None, a random copy id will be chosen
        :param minimal_configuration: if True, the experiment will be run with a minimal configuration
        :param git_repo: git repository to be used by the test. If None, a random git repository will be chosen
        :param git_branch: git branch to be used by the test. If None, a random git branch will be chosen
        :param git_as_conf: git autosubmit configuration to be used by the test.
        If None, a random git autosubmit configuration will be chosen.
        :param use_local_minimal: if True, the experiment will be run with a local minimal configuration
        :return: Whether the test case ID was generated successfully or not.
        """
        test_case_id = Autosubmit.expid(description, hpc, copy_id, False, minimal_configuration, git_repo,
                                        git_branch, git_as_conf, use_local_minimal=use_local_minimal, testcase=True)
        return test_case_id.strip() != ''
