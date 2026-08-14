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

"""Code to manage Autosubmit jobs."""

import copy
import json
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from portalocker import Lock

from autosubmit.config.basicconfig import BasicConfig
from autosubmit.config.configcommon import AutosubmitConfig
from autosubmit.config.yamlparser import YAMLParserFactory
from autosubmit.history.experiment_history import ExperimentHistory
from autosubmit.job.filters import (
    apply_job_filters,
    filter_jobs_by_chunks_splits,
    filter_sections_splits,
)
from autosubmit.job.job import get_job_status
from autosubmit.job.job_common import Status, separate_section_entries
from autosubmit.job.job_grouping import JobGrouping
from autosubmit.job.job_list import load_job_list
from autosubmit.log.log import AutosubmitCritical, Log
from autosubmit.platforms.manage import restore_platforms
from autosubmit.platforms.paramiko_submitter import ParamikoSubmitter
from autosubmit.utils import create_json

if TYPE_CHECKING:
    from autosubmit.job.job import Job
    from autosubmit.job.job_list import JobList
    from autosubmit.platforms.paramiko_platform import ParamikoPlatform

__all__ = ["change_status", "set_status"]


def _validate_section(as_conf: AutosubmitConfig, filter_section: str) -> None:
    """Validate the ``-ft`` section filter.

    Each entry must be an exact section name, optionally followed by a split
    selector in brackets. The filter is comma-separated and supports ``ANY``
    as a wildcard.

    :param as_conf: Autosubmit configuration object
    :param filter_section: string with the sections separated by comma
    :return None if the filter is valid
    :raises AutosubmitCritical: if the filter is invalid, with a message describing the errors found
    """
    section_validation_message = "\n## Section Validation Message ##"
    section_entries = separate_section_entries(filter_section)

    if not section_entries:
        section_validation_message += "\n\tEmpty input. No changes performed."
    else:
        valid_sections = {str(section).upper() for section in as_conf.jobs_data}
        section_validation_message = _validate_section_split_formula(
            ", ".join(section_entries), section_validation_message, valid_sections
        )

    if section_validation_message != "\n## Section Validation Message ##":
        raise AutosubmitCritical(
            "Error in the supplied input for -ft.",
            7011,
            section_validation_message,
        )

def _validate_list(as_conf, job_list, filter_list):
    """
    Validate the ``-fl`` job filter.

    Each entry must be an exact job name. The filter is space-separated and supports ``ANY`` as a wildcard.

    :param as_conf: Autosubmit configuration object
    :param job_list: JobList object containing the jobs to validate against
    :param filter_list: string with the jobs separated by space
    :return None if the filter is valid
    :raises AutosubmitCritical: if the filter is invalid, with a message describing the errors found
    """
    job_validation_error = False
    job_error = False
    job_not_foundList = []
    job_validation_message = "\n## Job Validation Message ##"
    jobs = []
    countStart = filter_list.count('[')
    countEnd = filter_list.count(']')
    if countStart > 1 or countEnd > 1:
        job_validation_error = True
        job_validation_message += "\n\tList of jobs has a format error. Perhaps you were trying to use -fc instead."

    if job_validation_error is False:
        for job in job_list.get_job_list():
            jobs.append(job.name)
        if len(str(filter_list).strip()) > 0:
            if len(filter_list.split()) > 0:
                for sentJob in filter_list.split():
                    # Provided job does not exist, or it is not the keyword 'Any'
                    if sentJob not in jobs and (sentJob.upper() != "ANY"):
                        job_error = True
                        job_not_foundList.append(sentJob)
        else:
            job_validation_error = True
            job_validation_message += "\n\tEmpty input. No changes performed."

    if job_validation_error is True or job_error is True:
        if job_error is True:
            job_validation_message += "\n\tSpecified job(s) : [" + str(
                job_not_foundList) + "] not found in the experiment " + \
                                      str(as_conf.expid) + ". \n\tProcess stopped. Review the format of the provided input. Comparison is case sensitive." + \
                                      "\n\tRemember that this option expects job names separated by a blank space as input."
        raise AutosubmitCritical(
            "Error in the supplied input for -fl.", 7011, job_validation_message)

def _validate_status(job_list, filter_status):
    """
    Validate the ``-fs`` status filter.

    Each entry must be an exact status name. The filter is space-separated and supports ``ANY`` as a wildcard.

    :param job_list: JobList object containing the jobs to validate against
    :param filter_status: string with the statuses separated by space
    :return None if the filter is valid
    :raises AutosubmitCritical: if the filter is invalid, with a message describing the errors found
    """
    status_validation_error = False
    status_validation_message = "\n## Status Validation Message ##"
    # Trying to identify chunk formula
    countStart = filter_status.count('[')
    countEnd = filter_status.count(']')
    if countStart > 1 or countEnd > 1:
        status_validation_error = True
        status_validation_message += "\n\tList of status provided has a format error. Perhaps you were trying to use -fc instead."
    # If everything is fine until this point
    if status_validation_error is False:
        status_filter = filter_status.split()
        status_reference = Status()
        status_list = []
        for job in job_list.get_job_list():
            reference = status_reference.VALUE_TO_KEY[job.status]
            if reference not in status_list:
                status_list.append(reference)
        for status in status_filter:
            if status.upper() == "ANY":
                continue
            if status not in status_list:
                status_validation_error = True
                status_validation_message += "\n\t There are no jobs with status " + \
                                             status + " in this experiment."
    if status_validation_error is True:
        raise AutosubmitCritical("Error in the supplied input for -fs.", 7011, status_validation_message)

def _validate_chunk_formula(chunk_formula: str, validation_message: str) -> str:
    """Validate chunk formula syntax.

    [ 19900101 [ fc0 [ Any ] fc1 [1 2] ] 19950101 [ fc0 [1-10] ] ]

    :param chunk_formula: Chunk formula string.
    :type chunk_formula: str
    :param validation_message: Message to append validation errors to.
    :type validation_message: str
    :return: Updated validation message with any errors found.
    :rtype: str
    """

    if not chunk_formula:
        validation_message += "\n\tMissing chunk formula before the first comma."
        if "[" not in chunk_formula or "]" not in chunk_formula:
            validation_message += "\n\tMissing chunk formula brackets."
        return validation_message

    brackets_left = chunk_formula.count('[')
    brackets_right = chunk_formula.count(']')
    if brackets_left != brackets_right:
        validation_message += "\n\tUnbalanced brackets in chunk formula."

    try:
        json_data = json.loads(create_json(chunk_formula))
    except Exception as e:
        validation_message += "\n\tMust follow chunk formula structure: [ DATE [ MEMBER [ CHUNKS ] ... ] ... ]"
        validation_message += f"\n\tJSON Error: {str(e)}"
        return validation_message

    dates = 'sds'
    members = 'ms'
    chunks = 'cs'
    date = 'sd'
    member = 'm'

    sections = []
    json_validation_message = ""
    for date_entry in json_data[dates]:
        try:
            date_str = date_entry[date]
        except KeyError:
            json_validation_message += "\n\tMissing DATE in chunk formula."
            continue
        for member_entry in date_entry[members]:
            try:
                member_str = member_entry[member]
            except KeyError:
                json_validation_message += "\n\tMissing MEMBER in chunk formula."
                continue
            try:
                chunks_str = str(len(member_entry[chunks])) if "ANY" not in member_entry[chunks] else "ANY"
            except KeyError:
                json_validation_message += "\n\tMissing CHUNKS in chunk formula."
                continue
            section_str = f"{date_str} [ {member_str} [ {chunks_str} ] ]"
            sections.append(section_str)

    if json_validation_message:
        validation_message += "\n\tMust follow chunk formula structure: [ DATE [ MEMBER [ CHUNKS ] ... ] ... ]"
        validation_message += json_validation_message

    return validation_message

def _validate_section_split_formula(section_split_formula: str, validation_message: str,
                                    valid_sections: set[str] | None = None) -> str:
    """Validate section/split formula syntax.

    Expects to receive the second part of the -ftcs filter. ex: SIM [ Any ], SIM2 [1 2], SIM3.

    :param section_split_formula: section_split_formula string.
    :param validation_message: Message to append validation errors to.
    :param valid_sections: Set of valid section names.
    :return: Updated validation message with any errors found.
    """

    if not section_split_formula:
        return validation_message

    for section in [section.strip() for section in section_split_formula.split(",") if section.strip()]:
        section_name = section.strip().split("[")[0].strip().upper()
        if valid_sections is not None and section_name not in valid_sections and section_name != "ANY":
            validation_message += f"\n\tSpecified section not found: {section_name}."

        if '[' not in section and ']' not in section:
            if len(section.split()) > 1:
                validation_message += f"\n\tMalformed section/split entry: {section}. "
                continue
        else:
            brackets_left = section.count('[')
            brackets_right = section.count(']')
            if brackets_left != brackets_right:
                validation_message += "\n\tUnbalanced brackets in section/split formula."

            if brackets_left > 1:
                validation_message += f"\n\tToo many opening brackets '[' in section/split entry: {section}."
            if brackets_right > 1:
                validation_message += f"\n\tToo many closing brackets ']' in section/split entry: {section}."
            if brackets_left == 1 and brackets_right == 1:
                splits = section.split('[')[-1].split(']')[0].strip().upper()
                if any(char in splits for char in (":", "-")):
                    start_end = re.split(r'[:\-]', splits)
                    if len(start_end) < 2:
                        validation_message += f"\n\tIncomplete split range in section/split entry: {splits}."
                    elif not (start_end[0].strip().isdigit() and start_end[-1].strip().isdigit()):
                        validation_message += f"\n\tNon-integer split range in section/split entry: {splits}."
                elif not all(p.strip().isdigit() or p.strip().upper() == "ANY" for p in splits.split()):
                    validation_message += f"\n\tNon-integer split in section/split entry: {splits}."

    return validation_message

def _validate_chunk_section_split(filter_string: str, valid_sections: set[str] | None = None) -> None:
    """Validate a chunk/section/split filter string for commands using -fc/-ftc/-ftcs.

    Validate that the filter string contains a chunk formula and, optionally,
    a comma-separated list of section names. Section names are checked
    case-insensitively against the keys in ``as_conf.jobs_data``.
    Splits are also optional and must be included in the Section part of the formula.
    [ chunk_splits_formula, section1 [splits], section2 [splits], ... ]
    Example:
    [ 19900101 [ fc0 [ Any ] fc1 [1 2] ] 19950101 [ fc0 [1-10] ], SIM [ Any ], SIM2 [1 2] ]

    :param filter_string: Filter string with form '<chunk_split_formula>[,<SECTION>[<splits>],...]'.
    :param valid_sections: Set of valid section names for validation. If None, section names are not validated.
    :return: None if the filter string is valid.
    :raises AutosubmitCritical: If the input is malformed or references unknown sections.
    """

    validation_message = "## -fc // -ftc // -ftcs Validation Message ##"
    filter_string = filter_string.upper().strip()

    level = 0
    for i, ch in enumerate(filter_string):
        if ch == '[':
            level += 1
        elif ch == ']':
            level -= 1
            if level < 0:
                validation_message += f"\n\tUnexpected ']' at position {i}."
    if level != 0:
        validation_message += "\n\tUnbalanced brackets in filter string."

    filter_string_parts = filter_string.split(',')
    chunk_formula = filter_string_parts[0].strip()
    section_split_formula = ",".join(filter_string_parts[1:]) if len(filter_string_parts) > 1 else ''

    validation_message = _validate_chunk_formula(chunk_formula, validation_message)
    validation_message = _validate_section_split_formula(section_split_formula, validation_message,
                                                                    valid_sections=valid_sections)

    if validation_message != "## -fc // -ftc // -ftcs Validation Message ##":
        raise AutosubmitCritical("Error in the supplied input for -fc // -ftc // -ftcs.", 7011, validation_message)


def _validate_job_filters(
    as_conf: AutosubmitConfig,
    job_list: "JobList",
    filter_list: str | None,
    filter_chunk_section_split: str | None,
    filter_status: str | None,
    filter_section: str | None,
) -> None:
    """Validate filters provided to the setstatus and recovery command.

    Each non-empty filter is validated by its corresponding helper. Raises
    AutosubmitCritical (code 7014) if all filters are empty or whitespace-only.

    :param as_conf: Autosubmit configuration object.
    :param job_list: JobList object containing jobs to validate against.
    :param filter_list: Job name list filter (``-fl``).
    :param filter_chunk_section_split: Chunk/section/split filter (``-fc``, ``-ftc``, ``-ftcs``).
    :param filter_status: Status filter (``-fs``).
    :param filter_section: Section filter (``-ft``).
    :return: None if all provided filters are valid.
    :raises AutosubmitCritical: If no non-empty filter is provided or if any validator fails.
    """
    all_empty = True
    if filter_section:
        _validate_section(as_conf, filter_section)
        all_empty = False

    if filter_list:
        _validate_list(as_conf, job_list, filter_list)
        all_empty = False

    if filter_status:
        _validate_status(job_list, filter_status)
        all_empty = False

    if filter_chunk_section_split:
        valid_sections = {str(section).upper() for section in as_conf.jobs_data}
        _validate_chunk_section_split(
            filter_chunk_section_split, valid_sections=valid_sections
        )
        all_empty = False

    if all_empty:
        raise AutosubmitCritical(
            "At least one filter must be provided and must be not empty when using -fs, -ft, -fc, -ftc or -ftcs.",
            7014,
        )


def set_status(
    expid: str,
    noplot: bool,
    save: bool,
    final: str,
    filter_list: str,
    filter_chunks: str,
    filter_status: str,
    filter_section: str,
    filter_type_chunk: str,
    filter_type_chunk_split: str,
    hide: bool,
    group_by: str | None = None,
    expand: list | None = None,
    expand_status: str | None = None,
    check_wrapper=False,
    detail=False,
) -> bool:
    """Set status of jobs.

    :param expid: experiment id
    :param noplot: do not plot
    :param save: save
    :param final: final status
    :param filter_list: list of jobs
    :param filter_chunks: filter chunks
    :param filter_status: filter status
    :param filter_section: filter section
    :param filter_type_chunk: filter type chunk
    :param filter_type_chunk_split: filter chunk split
    :param hide: hide
    :param group_by: group by
    :param expand: Whether to expand during job grouping or not.
    :param expand_status: The status to use when expanding.
    :param check_wrapper: check wrapper
    :param detail: detail
    :return: ``True`` if executed successfully.
    :raises AutosubmitCritical: if any of the filters is malformed or if no filter is provided, with a message describing the errors found.
    """
    if filter_status:
        filter_status = filter_status.upper()
    # legacy filters
    if filter_type_chunk:
        Log.warning(
            "--filter_type_chunk is deprecated and will be removed in future versions. Use a combination of -ft and -fc."
        )
    if filter_type_chunk_split:
        Log.warning(
            "--filter_type_chunk_split is deprecated and will be removed in future versions. Use a combination of -ft and -fc."
        )
    # multiple overlapping filters selected
    provided_chunk_filters = [
        ("-fc/--filter_chunks", filter_chunks),
        ("-ftc/--filter_type_chunk", filter_type_chunk),
        ("-ftcs/--filter_type_chunk_split", filter_type_chunk_split),
    ]
    selected_chunk_filters = [name for name, value in provided_chunk_filters if value]
    if len(selected_chunk_filters) > 1:
        Log.warning(
            "Multiple chunk filters provided ({}). Using -fc first, then -ftc, and finally -ftcs."
            " Use only one of them to avoid ambiguity.".format(
                ", ".join(selected_chunk_filters)
            )
        )
    # keep retro-compatibility with legacy filters while prioritising -fc, then -ftc, and finally -ftcs
    filter_chunk_section_split = (
        filter_chunks or filter_type_chunk or filter_type_chunk_split
    )

    exp_path = Path(BasicConfig.LOCAL_ROOT_DIR) / expid
    tmp_path = exp_path / BasicConfig.LOCAL_TMP_DIR
    try:
        with Lock(Path(tmp_path, "autosubmit.lock"), timeout=1):
            Log.info(
                "Preparing .lock file to avoid multiple instances with same expid."
            )

            Log.debug(f"Exp ID: {expid}")
            Log.debug(f"Save: {save}")
            Log.debug(f"Final status: {final}")
            Log.debug(f"List of jobs to change: {filter_list}")
            Log.debug(f"Chunks to change: {filter_chunk_section_split}")
            Log.debug(f"Status of jobs to change: {filter_status}")
            Log.debug(f"Sections to change: {filter_section}")

            wrongExpid = 0
            as_conf = AutosubmitConfig(expid, BasicConfig, YAMLParserFactory())
            as_conf.check_conf_files(True)

            # Getting output type from configuration
            output_type = as_conf.get_output_type()
            # Getting db connections
            # To be added in a function that checks which platforms must be connected to
            job_list = load_job_list(expid, as_conf, monitor=True, new=False)
            submitter = ParamikoSubmitter(as_conf=as_conf)
            hpcarch = as_conf.get_platform()
            for job in job_list.get_job_list():
                job.platform_name = (
                    as_conf.jobs_data.get(job.section, {}).get("PLATFORM", "").upper()
                )
                if not job.platform_name:
                    job.platform_name = hpcarch
                # noinspection PyTypeChecker
                job.platform = submitter.platforms[job.platform_name]
            platforms_to_test = set()
            platforms = submitter.platforms
            for job in job_list.get_job_list():
                job.submitter = submitter
                if job.platform_name is None:
                    job.platform_name = hpcarch
                # noinspection PyTypeChecker
                job.platform = platforms[job.platform_name]
                # noinspection PyTypeChecker
                if job.status in [Status.QUEUING, Status.SUBMITTED, Status.RUNNING]:
                    platforms_to_test.add(platforms[job.platform_name])
            # establish the connection to all platforms
            definitive_platforms = []
            for platform in platforms_to_test:
                try:
                    restore_platforms([platform], as_conf=as_conf)
                    definitive_platforms.append(platform.name)
                except Exception:
                    pass
            ##### End of the ""function""
            # This will raise an autosubmit critical if any of the filters has issues in the format specified by the user
            _validate_job_filters(
                as_conf,
                job_list,
                filter_list,
                filter_chunk_section_split,
                filter_status,
                filter_section,
            )
            #### Starts the filtering process ####
            jobs_to_set_status = job_list.get_job_list()
            selected_job_names = {job.name for job in jobs_to_set_status}
            final_status = get_job_status(final)

            Log.info("Filtering jobs...")

            selected_job_names = apply_job_filters(
                job_list=job_list,
                base_job_names=selected_job_names,
                filter_section=filter_section,
                filter_chunk=filter_chunk_section_split,
                filter_status=filter_status,
                filter_list=filter_list,
                filter_sections_splits_fn=filter_sections_splits,
                filter_chunks_fn=filter_jobs_by_chunks_splits,
                status_from_str_fn=get_job_status,
            )

            # preserve job list ordering
            final_list = [
                job for job in jobs_to_set_status if job.name in selected_job_names
            ]
            # Time to change status
            Log.info(f"The selected number of jobs to change is: {len(final_list)}")
            performed_changes = change_status(
                final, final_status, final_list, save, definitive_platforms, platforms
            )

            if performed_changes:
                if detail:
                    current_length = len(job_list.get_job_list())
                    if current_length > 1000:
                        Log.warning(
                            "-d option: Experiment has too many jobs to be printed in the terminal. Maximum job quantity is 1000, your experiment has "
                            + str(current_length)
                            + " jobs."
                        )
                    else:
                        Log.info(
                            job_list.print_with_status(status_change=performed_changes)
                        )
            else:
                Log.warning("No changes were performed.")
            Log.info(f"Updating JobList for experiment {expid}...")
            job_list.update_list(as_conf, False, True)
            start = time.time()
            if save and wrongExpid == 0:
                job_list.recover_last_data(final_list)
                for job in final_list:
                    job.fail_count = 0
                    job.log_recovery_call_count = 0
                    job.wrapper_type = None
                    job.id = None
                job_list.save_jobs(reset_log_counters=True)
                end = time.time()
                Log.info(f"JobList saved in {end - start:.2f} seconds.")
                exp_history = ExperimentHistory(expid)
                exp_history.initialize_database()
                exp_history.process_status_changes(
                    job_list.get_job_list(),
                    chunk_unit=as_conf.get_chunk_size_unit(),
                    chunk_size=as_conf.get_chunk_size(),
                    current_config=as_conf.get_full_config_as_json(),
                )
                # TODO: No more database backup? https://github.com/BSC-ES/autosubmit/issues/3179
                # Autosubmit.database_backup(expid)
            else:
                Log.printlog(
                    "Changes NOT saved to the JobList!!!!:  use -s option to save", 3000
                )
            # Visualization stuff that should be in a function common to monitor , create, -cw flag, inspect and so on
            if not noplot:
                from autosubmit.monitor.monitor import Monitor

                groups_dict = {}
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
                Log.info("\nPlotting joblist...")
                monitor_exp = Monitor(edge_info=job_list.graph_dict_by_job_name)
                monitor_exp.generate_output(
                    expid,
                    job_list.get_job_list(),
                    str(Path(exp_path, "tmp", "LOG_" + expid)),
                    output_format=output_type,
                    packages=list(job_list.job_package_map.values()),
                    show=not hide,
                    groups=groups_dict,
                    job_list_object=job_list,
                )
            return True
    except Exception:
        raise


def change_status(
    final: str,
    final_status: int,
    final_list: list["Job"],
    save: bool,
    definitive_platforms: list[str],
    platforms: dict[str, "ParamikoPlatform"],
) -> dict[str, str]:
    """Apply a status change to all jobs in final_list and cancel active jobs on their platforms.

    Iterates over ``final_list``, skipping jobs already at ``final_status``.
    For jobs moving out of an active status, the platform connection is verified
    and a batch cancel command is queued. All queued cancels are dispatched
    once after the loop.

    :param final: Human-readable name of the target status.
    :param final_status: Numeric status value to assign.
    :param final_list: Jobs selected for the status change.
    :param save: Whether changes should be persisted.
    :param definitive_platforms: Names of platforms with a confirmed connection.
    :param platforms: Mapping of platform name to Platform instance.
    :return: Mapping of job name to ``"old_status -> new_status"`` strings.
    """
    performed_changes: dict[str, str] = {}
    batch_cancel_commands: dict[str, list[str]] = defaultdict(list)
    _active_statuses = {Status.QUEUING, Status.RUNNING, Status.SUBMITTED}

    for job in final_list:
        if job.status == final_status:
            continue

        if (
            save
            and job.status in _active_statuses
            and final_status not in _active_statuses
        ):
            if job.platform.name not in definitive_platforms:
                Log.error(
                    f"Cannot change status of job [{job.name}] because the connection to its "
                    f"platform [{job.platform.name}] could not be established. "
                    f"Please check the platform connection and try again.",
                    7013,
                )
                Log.error(
                    f"Job [{job.name}] status will remain as {Status.VALUE_TO_KEY[job.status]}."
                )
                continue
            batch_cancel_commands[job.platform.name].append(
                f"{job.platform.cancel_cmd} {job.id}; "
            )

        performed_changes[job.name] = f"{Status.VALUE_TO_KEY[job.status]} -> {final}"
        job.status = final_status
        Log.info(f"CHANGED: job: {job.name} status to: {final}")
        Log.status(f"CHANGED: job: {job.name} status to: {final}")

    if save and batch_cancel_commands:
        for platform_name, cancel_cmds in batch_cancel_commands.items():
            try:
                platforms[platform_name].send_command(
                    "".join(cancel_cmds), ignore_log=True
                )
            except Exception as e:
                Log.error(
                    f"Failed to send batch cancel command to platform {platform_name}: {e}"
                )

    return performed_changes
