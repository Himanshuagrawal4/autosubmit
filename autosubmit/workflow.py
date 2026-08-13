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

"""Autosubmit workflows code."""

import copy
import os
import signal
from typing import TYPE_CHECKING

from portalocker import Lock

from autosubmit.config.basicconfig import BasicConfig
from autosubmit.config.configcommon import AutosubmitConfig
from autosubmit.config.yamlparser import YAMLParserFactory
from autosubmit.database import database_backup
from autosubmit.experiment.experiment_common import (
    check_ownership,
    copy_code,
    print_job_details,
)
from autosubmit.helpers.enums import ChunkUnit
from autosubmit.history.experiment_history import ExperimentHistory
from autosubmit.job.job import get_job_status
from autosubmit.job.job_grouping import JobGrouping
from autosubmit.job.job_list import JobList
from autosubmit.log.log import AutosubmitCritical, Log
from autosubmit.scheduler import generate_scripts_andor_wrappers

if TYPE_CHECKING:
    from autosubmit.profiler.profiler import Profiler


def _signal_handler_create(signal_received, frame):
    """Used to handle KeyboardInterrupt signals while the create method is being executed

    :param signal_received:
    :param frame:
    :return:
    """
    raise AutosubmitCritical(
        "Autosubmit has been closed in an unexpected way. Killed or control + c.", 7010
    )


def create(
    expid: str,
    noplot: bool,
    hide: bool,
    output="pdf",
    group_by: str | None = None,
    expand: list | None = [],
    expand_status: str | None = [],
    check_wrappers=False,
    detail=False,
    profile=False,
    force=False,
) -> int:
    """Creates job list for given experiment. Configuration files must be valid before executing this process.

    :param detail: Show Job List view in terminal
    :param check_wrappers: Generate possible wrapper in the current workflow
    :param expand_status: Select the statuses to be expanded
    :param expand: Supply the list of dates/members/chunks to filter the list of jobs.
    :param group_by: Groups the jobs automatically by date, member, chunk or split
    :param expid: Experiment identifier
    :param noplot: if True, method omits final plotting of the jobs list. Only needed on large experiments when
        plotting time can be much larger than creation time.
    :return: True if successful, False if not
    :param hide: hides plot window
    :param hide: hides plot window
    :param output: plot's file format. It can be pdf, png, ps or svg
    :param profile: Whether to use a profiler during the execution of the command or not.
    :param force: Whether to force the creation of a new job object or not.
    """
    # Start profiling if the flag has been used
    profiler: "Profiler | None" = None
    if profile:
        from autosubmit.profiler.profiler import Profiler

        profiler = Profiler(expid)
        profiler.start()

    # checking if there is a lock file to avoid multiple running on the same expid
    try:
        check_ownership(expid, raise_error=True)
        exp_path = os.path.join(BasicConfig.LOCAL_ROOT_DIR, expid)
        tmp_path = os.path.join(exp_path, BasicConfig.LOCAL_TMP_DIR)
        with Lock(os.path.join(tmp_path, "autosubmit.lock"), timeout=1) as fh:
            try:
                Log.info(
                    "Preparing .lock file to avoid multiple instances with same expid."
                )

                as_conf = AutosubmitConfig(expid, BasicConfig, YAMLParserFactory())
                # Get original configuration
                as_conf.reload(force_load=True, only_experiment_data=True)
                # Getting output type provided by the user in config, 'pdf' as default
                try:
                    if not copy_code(as_conf, expid, as_conf.get_project_type(), False):
                        return False
                except AutosubmitCritical:
                    raise
                except BaseException as e:
                    raise AutosubmitCritical(
                        "Error obtaining the project data, check the parameters related to PROJECT and GIT/SVN or LOCAL sections",
                        code=7014,
                        trace=str(e),
                    )
                # Update configuration with the new config in the dist ( if any )
                as_conf.check_conf_files(
                    running_time=False, force_load=True, no_log=False
                )
                if len(
                    as_conf.experiment_data.get("JOBS", {})
                ) == 0 and "CUSTOM_CONFIG" in as_conf.experiment_data.get(
                    "DEFAULT", {}
                ):
                    raise AutosubmitCritical(
                        f"Job list is empty\nCheck if there are YML files in {as_conf.experiment_data.get('DEFAULT', '').get('CUSTOM_CONFIG', '')}",
                        code=7015,
                    )
                output_type = as_conf.get_output_type()

                if not os.path.exists(os.path.join(exp_path, "db")):
                    raise AutosubmitCritical(
                        f"The db folder doesn't exists. Make sure that the 'db'"
                        f" folder exists in the following path: {exp_path}",
                        code=6013,
                    )
                if not os.path.exists(os.path.join(exp_path, "plot")):
                    raise AutosubmitCritical(
                        f"The plot folder doesn't exists. Make sure that the 'plot'"
                        f" folder exists in the following path: {exp_path}",
                        code=6013,
                    )

                # Load parameters
                Log.info("Loading parameters...")
                parameters = as_conf.load_parameters()

                date_list = as_conf.get_date_list()
                if len(date_list) != len(set(date_list)):
                    raise AutosubmitCritical("There are repeated start dates!", 7014)
                num_chunks = as_conf.get_num_chunks()
                chunk_ini = as_conf.get_chunk_ini()
                member_list = as_conf.get_member_list()
                # print("Run only members {0}".format(run_only_members))
                if len(member_list) != len(set(member_list)):
                    raise AutosubmitCritical("There are repeated member names!")
                rerun = as_conf.get_rerun()

                Log.info("\nCreating the jobs list...")
                job_list = JobList(expid, as_conf, YAMLParserFactory())
                date_format = ""
                if as_conf.get_chunk_size_unit() == ChunkUnit.HOUR:
                    date_format = "H"
                for date in date_list:
                    if date.hour > 1:
                        date_format = "H"
                    if date.minute > 1:
                        date_format = "M"

                job_list.generate(
                    as_conf,
                    date_list,
                    member_list,
                    num_chunks,
                    chunk_ini,
                    parameters,
                    date_format,
                    as_conf.get_retrials(),
                    as_conf.get_default_job_type(),
                    force=force,
                    full_load=True,
                )
                if str(rerun).lower() == "true":
                    job_list.rerun(as_conf.get_rerun_jobs(), as_conf)
                else:
                    job_list.remove_rerun_only_jobs()
                job_list.clear_generate()
                for job in job_list.get_job_list():
                    if not job.is_wrapper:
                        job.wrapper_type = None
                        job.packed = False
                as_conf.save()

                groups_dict = {}
                # Setting up job historical database header. Must create a new run.
                # Historical Database: Setup new run
                try:
                    exp_history = ExperimentHistory(expid)
                    exp_history.initialize_database()

                    # exp_history.create_new_experiment_run(as_conf.get_chunk_size_unit(), as_conf.get_chunk_size(), as_conf.get_full_config_as_json(), job_list.get_job_list())
                    run_dc = exp_history.process_status_changes(
                        job_list.get_job_list(),
                        chunk_unit=as_conf.get_chunk_size_unit(),
                        chunk_size=as_conf.get_chunk_size(),
                        current_config=as_conf.get_full_config_as_json(),
                        create=True,
                    )
                    job_list.run_id = run_dc.run_id if run_dc else None
                    database_backup(expid)
                except Exception:
                    Log.printlog(
                        "Historic database seems corrupted, AS will repair it and resume the run",
                        Log.INFO,
                    )
                    try:
                        raise NotImplementedError("Removed in 4.2.0 (joblist pull request)!")
                    except Exception:
                        Log.warning(
                            "Couldn't recover the Historical database, AS will continue without it, GUI may be affected"
                        )
                if detail:
                    output = "txt"
                if output == "txt":
                    noplot = False
                try:
                    Log.info("\nPlotting the jobs list...")
                    if (
                        len(as_conf.experiment_data.get("WRAPPERS", {})) > 0
                        and check_wrappers
                    ):
                        as_conf.check_conf_files(
                            running_time=True, force_load=True, no_log=False
                        )
                        generate_scripts_andor_wrappers(as_conf, job_list, True)
                        job_list.load_wrappers(preview=check_wrappers)
                except AutosubmitCritical as e:
                    Log.warning(f"Couldn't generate a preview of the wrappers due: {e}")

                if not noplot:
                    from .monitor.monitor import Monitor

                    if group_by:
                        status = []
                        if expand_status:
                            for s in expand_status.split():
                                status.append(get_job_status(s.upper()))

                        job_grouping = JobGrouping(
                            group_by,
                            copy.deepcopy(job_list.get_job_list()),
                            job_list,
                            expand_list=expand,
                            expanded_status=status,
                        )
                        groups_dict = job_grouping.group_jobs()
                    monitor_exp = Monitor(edge_info=job_list.graph_dict_by_job_name)
                    # if output is set, use output
                    monitor_exp.generate_output(
                        expid,
                        job_list.get_job_list(),
                        os.path.join(
                            BasicConfig.LOCAL_ROOT_DIR, expid, "tmp", f"LOG_{expid}"
                        ),
                        output if output is not None else output_type,
                        list(job_list.job_package_map.values()),
                        not hide,
                        groups=groups_dict,
                        job_list_object=job_list,
                    )
                Log.result("\nJob list created successfully")
                Log.warning("Remember to MODIFY the MODEL config files!")
                fh.flush()
                os.fsync(fh.fileno())
                if detail:
                    print_job_details(job_list)
                return 0
            # catching Exception
            except KeyboardInterrupt:
                # Setting signal handler to handle subsequent CTRL-C
                signal.signal(signal.SIGINT, _signal_handler_create)
                fh.flush()
                os.fsync(fh.fileno())
                raise AutosubmitCritical("Stopped by user input", 7010)
            except BaseException:
                raise
    finally:
        if profile:
            profiler.stop()
