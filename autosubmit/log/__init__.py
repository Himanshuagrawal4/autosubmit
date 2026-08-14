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

"""Autosubmit logging and exceptions."""

import os
from contextlib import suppress
from pathlib import Path

from autosubmit.config.basicconfig import BasicConfig
from autosubmit.log.log import Log


def _setup_log_files(
        command: str,
        expids: list[str],
        expid: str,
        owner: bool,
        tmp_path: str,
        aslogs_path: str,
        exp_path: str,
        log_level: str,
        console_level: str = 'DEBUG'
) -> None:
    """
    Set up log files and permissions for the given command and experiment.

    :param command: Name of the command being executed.
    :param expids: List of experiment IDs.
    :param expid: Experiment ID.
    :param owner: Whether the current user is the owner.
    :param tmp_path: Path to the temporary directory.
    :param aslogs_path: Path to the autosubmit logs directory.
    :param exp_path: Path to the experiment directory.
    :param log_level: Log level for file output.
    """
    Log.set_console_level(console_level)
    Path(tmp_path).mkdir(mode=0o775, exist_ok=True)
    Path(aslogs_path).mkdir(mode=0o775, exist_ok=True)
    if command in ['stop', 'delete']:
        exp_id = "_".join(expids)
        Log.set_file(os.path.join(BasicConfig.GLOBAL_LOG_DIR,
                                  command + '_' + exp_id + '.log'), "out", log_level)
        Log.set_file(os.path.join(BasicConfig.GLOBAL_LOG_DIR,
                                  command + '_' + exp_id + '_err.log'), "err")
    else:
        if owner:
            os.chmod(tmp_path, 0o775)
            with suppress(PermissionError, FileNotFoundError, Exception):
                os.chmod(f'{exp_path}/status', 0o775)
            Log.set_file(os.path.join(aslogs_path, command + '.log'), "out", log_level)
            Log.set_file(os.path.join(aslogs_path, command + '_err.log'), "err")
            if command == "run":
                if os.path.exists(os.path.join(aslogs_path, 'jobs_active_status.log')):
                    os.remove(os.path.join(aslogs_path, 'jobs_active_status.log'))
                if os.path.exists(os.path.join(aslogs_path, 'jobs_failed_status.log')):
                    os.remove(os.path.join(aslogs_path, 'jobs_failed_status.log'))
                    Log.set_file(os.path.join(aslogs_path, 'jobs_active_status.log'), "status")
                    Log.set_file(os.path.join(aslogs_path, 'jobs_failed_status.log'), "status_failed")
        else:
            st = os.stat(tmp_path)
            oct_perm = str(oct(st.st_mode))[-3:]
            if int(oct_perm[1]) in [6, 7] or int(oct_perm[2]) in [6, 7]:
                Log.set_file(os.path.join(tmp_path, command + '.log'), "out", log_level)
                Log.set_file(os.path.join(tmp_path, command + '_err.log'), "err")
            else:
                Log.set_file(os.path.join(BasicConfig.GLOBAL_LOG_DIR,
                                          command + expid + '.log'), "out", log_level)
                Log.set_file(os.path.join(BasicConfig.GLOBAL_LOG_DIR,
                                          command + expid + '_err.log'), "err")
                Log.printlog(f"Permissions of {tmp_path} are {oct_perm}. The log is being written in the "
                             f"{BasicConfig.GLOBAL_LOG_DIR} path instead of {oct_perm}. "
                             f"Please tell to the owner to fix the permissions")
    Log.file_path = tmp_path


def init_logging(
    console_level="INFO", log_level="DEBUG", expid: str | None = None
) -> None:
    """Initialise Autosubmit logging.

    :param console_level: Logging console level.
    :param log_level: Logging level.
    :param expid: Experiment identifier.
    """
    Log.set_console_level(console_level)
