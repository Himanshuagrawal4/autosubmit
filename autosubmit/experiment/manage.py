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

"""Code to manage Autosubmit experiments."""

import json
import os
import subprocess
import tarfile
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from re import sub
from shutil import rmtree
from time import localtime
from typing import TYPE_CHECKING

from autosubmit.config.basicconfig import BasicConfig
from autosubmit.config.configcommon import AutosubmitConfig
from autosubmit.database import db_common
from autosubmit.experiment.detail_updater import ExperimentDetails
from autosubmit.experiment.utils import (
    get_experiment_owner,
    next_experiment_id,
)
from autosubmit.git.autosubmit_git import clone_repository
from autosubmit.helpers.processes import process_id
from autosubmit.helpers.utils import user_yes_no_query
from autosubmit.job.job_list import load_job_list
from autosubmit.log.log import AutosubmitCritical, AutosubmitError, Log
from autosubmit.platforms.paramiko_submitter import ParamikoSubmitter

if TYPE_CHECKING:
    from rocrate.rocrate import ROCrate

__all__ = [
    "archive",
    "clean",
    "copy_code",
    "copy_experiment",
    "delete_experiment",
    "new_experiment",
    "provenance",
    "report",
    "rocrate",
    "unarchive",
]


def new_experiment(
    description, version, test=False, operational=False, evaluation=False
) -> str:
    """Stores a new experiment on the database and generates its identifier

    :param description: description of the experiment
    :param version: version of the experiment
    :param test: if True, the experiment is a test experiment
    :param operational: if True, the experiment is an operational experiment
    :param evaluation: if True, the experiment is an evaluation experiment
    :return: the experiment id for the new experiment
    """
    try:
        if test:
            last_exp_name = db_common.last_name_used(True)
        elif operational:
            last_exp_name = db_common.last_name_used(False, True)
        elif evaluation:
            last_exp_name = db_common.last_name_used(False, False, True)
        else:
            last_exp_name = db_common.last_name_used()
        if last_exp_name == "":
            return ""
        if last_exp_name == "empty":
            if test:
                # test identifier restricted also to 4 characters.
                new_name = "t000"
            elif operational:
                # operational identifier restricted also to 4 characters.
                new_name = "o000"
            elif evaluation:
                # evaluation identifier restricted also to 4 characters.
                new_name = "e000"
            else:
                new_name = "a000"
        else:
            new_name = last_exp_name
            if new_name == "":
                return ""
        while db_common.check_experiment_exists(new_name, False):
            new_name = next_experiment_id(new_name)
            if new_name == "":
                return ""
        if not db_common.save_experiment(new_name, description, version):
            return ""
        Log.info('The new experiment "{0}" has been registered.', new_name)
        return new_name
    except Exception as e:
        raise AutosubmitCritical(
            f"Error while generating a new experiment in the db: {e}", 7011
        ) from e


def delete_experiment(expids: str, force: bool) -> bool:
    """Delete an experiment from the database.

    Deletes the experiment's folder database entry and all the related metadata files.

    :param expids: List of experiment IDs to delete.
    :param force: Ask for confirmation if ``False``.
    :returns: ``True`` if successful, ``False`` otherwise.
    :raises AutosubmitCritical: If the experiment does not exist or if there are insufficient permissions.
    """
    # expid will come from argparse, which provides nix-style comma-separated values,
    # so here we parse the comma-separated values. ``.fromkeys`` keeps order and removes
    # duplicates.
    expid_list = expids.replace(",", " ").split(" ")
    expid_list = [expid.lower() for expid in filter(lambda x: x, expid_list)]

    failed: list[str] = []

    for expid in expid_list:
        try:
            _delete_experiment(expid, force)
        except Exception as e:
            Log.error(f"Failed to delete experiment {expid}: {str(e)}")
            failed.append(expid)

    if failed:
        Log.error(f"Deletion failed for experiments: {', '.join(failed)}")
        return False

    return True


def _delete_experiment(expid: str, force: bool) -> None:
    if process_id(expid) is not None:
        raise AutosubmitCritical(
            "Ensure no processes are running in the experiment directory", 7076
        )

    experiment_path = Path(f"{BasicConfig.LOCAL_ROOT_DIR}/{expid}")
    if not experiment_path.exists():
        raise AutosubmitCritical("Experiment does not exist", 7012)

    confirm_removal = force or user_yes_no_query(f"Do you want to delete {expid} ?")

    if not confirm_removal:
        Log.info(f"Experiment {expid} deletion cancelled by user")
        return

    Log.info(f"Deleting experiment {expid}")

    # Try to delete the experiment details
    try:
        ExperimentDetails(expid).delete_details()
    except Exception as e:
        Log.warning(f"Failed to delete DB details for experiment {expid}: {str(e)}")
        raise

    try:
        _delete_expid(expid, force)
        Log.info(f"Experiment {expid} has been deleted")
    except Exception as e:
        raise AutosubmitCritical(
            "Seems that something went wrong, please check the trace", 7012, str(e)
        )


def _delete_expid(expid_delete: str, force: bool = False) -> None:
    """Removes an experiment from the path and database.

    If the current user is eadmin and the -f flag has been sent, it deletes regardless of experiment owner.

    :param expid_delete: Identifier of the experiment to delete.
    :param force: If True, does not ask for confirmation.
    :returns: True if successfully deleted, False otherwise.
    :raises AutosubmitCritical: If the experiment does not exist or if there are insufficient permissions.
    """
    expid_delete = expid_delete.lower().strip()
    if not expid_delete:
        raise AutosubmitCritical(
            "Experiment identifier is required for deletion.", 7011
        )
    experiment_path = Path(f"{BasicConfig.LOCAL_ROOT_DIR}/{expid_delete}")
    structure_db_path = Path(
        f"{BasicConfig.STRUCTURES_DIR}/structure_{expid_delete}.db"
    )
    job_data_db_path = Path(f"{BasicConfig.JOBDATA_DIR}/job_data_{expid_delete}")
    experiment_path = experiment_path.resolve()
    structure_db_path = structure_db_path.resolve()
    job_data_db_path = job_data_db_path.resolve()
    if (
        Path(BasicConfig.LOCAL_ROOT_DIR) == experiment_path
        or Path(BasicConfig.STRUCTURES_DIR) == structure_db_path
        or Path(BasicConfig.JOBDATA_DIR) == job_data_db_path
    ):
        raise AutosubmitCritical(
            f"Invalid paths for experiment deletion: {expid_delete}. "
            "Paths must not be the root directories.",
            7011,
        )

    if not experiment_path.is_relative_to(BasicConfig.LOCAL_ROOT_DIR):
        raise AutosubmitCritical(
            f"Invalid paths for experiment deletion: {expid_delete}. "
            "Paths must be within the configured directories.",
            7011,
        )

    if not experiment_path.exists():
        Log.printlog("Experiment directory does not exist.", Log.WARNING)
        return

    _, _, is_owner, is_eadmin = get_experiment_owner(expid_delete)
    if not (is_owner or (force and is_eadmin)):
        if not is_eadmin:
            raise AutosubmitCritical(
                f"Detected Eadmin user however, -f flag is not found. {expid_delete} cannot be deleted!",
                7012,
            )
        else:
            raise AutosubmitCritical(
                f"Current user is not the owner of the experiment. {expid_delete} cannot be deleted!",
                7012,
            )

    message_parts = [
        f"The {expid_delete} experiment was removed from the local disk and from the database.",
        "Note that this action does not delete any data written by the experiment.",
        "Complete list of files/directories deleted:",
        "",
    ]
    message_parts.extend(f"{path}" for path in experiment_path.rglob("*"))
    message_parts.append(f"{structure_db_path}")
    message_parts.append(f"{job_data_db_path}.db")
    message_parts.append(f"{job_data_db_path}.sql")
    message = "\n".join(message_parts)

    error_message = _perform_deletion(
        experiment_path, structure_db_path, job_data_db_path, expid_delete
    )

    if not error_message:
        Log.printlog(message, Log.RESULT)
    else:
        Log.printlog(error_message, Log.ERROR)
        raise AutosubmitError(
            "Some experiment files weren't correctly deleted\n"
            "Please if the trace shows DATABASE IS LOCKED, report it to git\n"
            "If there are I/O issues, wait until they're solved and then use this command again.\n",
            6004,
            error_message,
        )


def _perform_deletion(
    experiment_path: Path,
    structure_db_path: Path,
    job_data_db_path: Path,
    expid_delete: str,
) -> str:
    """Perform the deletion of an experiment.

    Deletion includes its directory, structure database, and job data database.

    :param experiment_path: Path to the experiment directory.
    :param structure_db_path: Path to the structure database file.
    :param job_data_db_path: Path to the job data database file.
    :param expid_delete: Identifier of the experiment to delete.
    :return: An error message if any errors occurred during deletion, otherwise an empty string.
    """
    error_message = []

    is_sqlite = BasicConfig.DATABASE_BACKEND == "sqlite"

    Log.info(f"Deleting experiment from {BasicConfig.DATABASE_BACKEND} database...")
    try:
        db_common.delete_experiment(expid_delete)
        Log.result(f"Experiment {expid_delete} deleted from database")
    except Exception as e:
        error_message.append(f"Cannot delete experiment entry: {e}")

    Log.info("Removing experiment directory...")
    try:
        rmtree(experiment_path)
        Log.result(f"Experiment directory {experiment_path} deleted from disk")
    except Exception as e:
        error_message.append(f"Cannot delete directory: {e}")

    if is_sqlite:
        Log.info("Removing structure db...")

        structure_db_path.unlink(missing_ok=True)
        Log.info(f"Experiment {expid_delete} structure db deleted")

        Log.info("Removing job_data db...")
        db_path = job_data_db_path.with_suffix(".db")
        sql_path = job_data_db_path.with_suffix(".sql")
        db_path.unlink(missing_ok=True)
        sql_path.unlink(missing_ok=True)
        Log.info(f"Experiment {expid_delete} job_data db deleted")

    return "\n".join(error_message)


def copy_experiment(
    experiment_id, description, version, test=False, operational=False, evaluation=False
) -> str:
    """Creates a new experiment by copying an existing experiment

    :param version: experiment's associated autosubmit version
    :param experiment_id: identifier of experiment to copy
    :param description: experiment's description
    :param test: specifies if it is a test experiment
    :param operational: specifies if it is an operational experiment
    :param evaluation: specifies if it is an evaluation experiment
    :return: new experiment identifier
    """
    try:
        if not db_common.check_experiment_exists(experiment_id):
            return ""
        return new_experiment(description, version, test, operational, evaluation)
    except Exception as e:
        raise AutosubmitCritical(
            f"Error while copying the experiment {experiment_id} "
            f"as a new experiment in the db: {e}",
            7011,
        ) from e


def clean(expid: str, project: bool, plot: bool, stats: bool) -> bool:
    """Clean the experiment directory to save storage space.

    :param expid: The experiment ID.
    :param project: Whether to clean the experiment project folder or not.
    :param plot: Whether to delete plot files (keeping two newest) or not.
    :param stats: Whether to delete statistics files (keeping two newest) or not.
    :return: ``True`` is the command ran successfully and ``False`` otherwise.
    :raises: AutosubmitCritical if anything goes wrong cleaning the experiment folders.
    """
    from autosubmit.config.configcommon import AutosubmitConfig
    from autosubmit.config.yamlparser import YAMLParserFactory
    from autosubmit.git.autosubmit_git import clean_git
    from autosubmit.monitor.monitor import clean_plot, clean_stats

    Log.info(f"Cleaning experiment {expid}...")

    try:
        if project:
            autosubmit_config = AutosubmitConfig(
                expid, BasicConfig, YAMLParserFactory()
            )
            autosubmit_config.check_conf_files(False)

            project_type = autosubmit_config.get_project_type()
            if project_type == "git":
                Log.info("Cleaning GIT directory...")
                if not clean_git(autosubmit_config):
                    # TODO: We need to seriously improve our exception handling and logging - #1199
                    Log.error("Error cleaning GIT directory")
                    return False
                Log.result("Git project cleaned!\n")
            else:
                Log.info("No project to clean...\n")
        if plot:
            Log.info("Cleaning plots...")
            clean_plot(expid)
            Log.result("Plots cleaned!\n")
        if stats:
            Log.info("Cleaning stats directory...")
            clean_stats(expid)
            Log.result("Plots cleaned!\n")
    except Exception as e:
        raise AutosubmitCritical(
            "Couldn't clean this experiment, check if you have the correct permissions",
            7012,
            str(e),
        )

    Log.result("Experiment cleaned successfully!")
    return True


def copy_code(
    as_conf: AutosubmitConfig, expid: str, project_type: str, force: bool
) -> bool:
    """Method to copy code from experiment repository to project directory.

    :param as_conf: experiment configuration class
    :param expid: experiment identifier
    :param project_type: project type (git, svn, local)
    :param force: if True, overwrites current data
    :return: True if successful, False if not
    """
    project_destination = as_conf.get_project_destination()
    if not project_destination and project_type.lower() != "none":
        raise AutosubmitCritical(
            "Autosubmit couldn't identify the project destination.", 7014
        )

    if project_type == "git":
        return clone_repository(as_conf, force)
    elif project_type == "svn":
        svn_project_url = as_conf.get_svn_project_url()
        svn_project_revision = as_conf.get_svn_project_revision()
        local_proj_dir = os.path.join(
            BasicConfig.LOCAL_ROOT_DIR, expid, BasicConfig.LOCAL_PROJ_DIR
        )
        if os.path.exists(local_proj_dir):
            Log.info(f"Using project folder: {local_proj_dir}")
            if not force:
                Log.debug("The project folder exists. SKIPPING...")
                return True
            else:
                rmtree(local_proj_dir, ignore_errors=True)
        try:
            os.mkdir(local_proj_dir)
        except Exception as e:
            raise AutosubmitCritical(
                f"Project path:{local_proj_dir} can't be created. Revise that the path"
                f" is the correct one.",
                7014,
                str(e),
            )

        Log.debug(f"The project folder {local_proj_dir} has been created.")
        Log.info(
            f"Checking out revision {svn_project_revision + ' ' + svn_project_url} into {local_proj_dir}"
        )
        try:
            cmd = (
                f"cd {local_proj_dir}; svn --force-interactive checkout -r {svn_project_revision} "
                f"{svn_project_url} {project_destination}"
            )
            svn_user = as_conf.experiment_data.get("CUSTOM_CONFIG", "").get("USER")
            if svn_user is not None:
                cmd += f" --username {svn_user}"
            svn_password = as_conf.experiment_data.get("CUSTOM_CONFIG", "").get(
                "PASSWORD"
            )
            if svn_password is not None:
                cmd += f" --password {svn_password}"
            output = subprocess.check_output(cmd, shell=True)
        except subprocess.CalledProcessError:
            try:
                rmtree(local_proj_dir, ignore_errors=True)
            except Exception:
                pass
            raise AutosubmitCritical(
                f"Can not check out revision {svn_project_revision} {svn_project_url} "
                f"into {local_proj_dir}",
                7062,
            )
        Log.debug(f"{output}")
        Log.debug(f"The project folder {local_proj_dir} has been created.")
        Log.info(
            f"Checking out revision {svn_project_revision + ' ' + svn_project_url} into {local_proj_dir}"
        )
        try:
            output = subprocess.check_output(
                "cd "
                + local_proj_dir
                + "; svn --force-interactive checkout -r "
                + svn_project_revision
                + " "
                + svn_project_url
                + " "
                + project_destination,
                shell=True,
            )
        except subprocess.CalledProcessError:
            try:
                rmtree(local_proj_dir, ignore_errors=True)
            except Exception:
                pass
            raise AutosubmitCritical(
                f"Can not check out revision {svn_project_revision} {svn_project_url} "
                f"into {local_proj_dir}",
                7062,
            )
        Log.debug(f"{output}")
    elif project_type == "local":
        local_project: Path = as_conf.get_local_project_path()
        if not local_project:
            raise AutosubmitCritical(
                "Empty project path! Please change this parameter to a valid one.", 7014
            )
        # check if local_project_path is a valid path
        local_project_path: Path = Path(local_project)
        if not local_project_path.is_dir():
            msg = f"Local project path is not a valid path and/or it does not exist: {str(local_project_path)}"
            raise AutosubmitCritical(msg, 7014)

        local_proj_dir_path: Path = Path(
            BasicConfig.LOCAL_ROOT_DIR, expid, BasicConfig.LOCAL_PROJ_DIR
        )
        project_destination = local_proj_dir_path / project_destination

        # TODO: Move to a new package/file once we simplify ``autosubmit.py``.
        def copy_contents(from_: Path, to: Path):
            try:
                # TODO: Do it in pure-python?
                Log.info(f"Copying {str(from_)} into {str(to)}")
                cmd_output = subprocess.check_output(
                    f"cp -R {str(from_)}/* {str(to)}/", shell=True
                )
                Log.debug(str(cmd_output))
            except subprocess.CalledProcessError:
                with suppress(Exception):
                    Log.debug(f"Deleting {str(to.parent)}")
                    rmtree(to.parent)
                raise AutosubmitCritical(
                    f"Cannot copy {str(from_)} into {str(to.parent)}. Exiting...", 7063
                )

        if not local_proj_dir_path.exists():
            Path(local_proj_dir_path).mkdir(parents=True)
            Path(project_destination).mkdir(parents=True)
            Log.debug(f"The project folder {local_proj_dir_path} has been created.")
            copy_contents(Path(local_project_path), project_destination)
        else:
            Log.info(f"Using project folder: {str(local_proj_dir_path)}")

            # We use ``rsync`` if the directory already exists, syncing existing files.
            # If the file does not exist, we create the directory and issue an ``cp``
            # command to copy the files. Otherwise, we inform the user of no action.
            if not project_destination.exists():
                Path(project_destination).mkdir(parents=True)
                copy_contents(Path(local_project_path), project_destination)
            elif force:
                try:
                    cmd = f"rsync -ach --info=progress2 {str(local_project_path)}/* {str(project_destination)}"
                    subprocess.call([cmd], shell=True)
                except (OSError, subprocess.CalledProcessError):
                    raise AutosubmitCritical(
                        f"Cannot rsync {str(local_project_path)} into "
                        f"{str(project_destination.parent)}. Exiting...",
                        7063,
                    )
            else:
                # Previously we did not inform users when nothing was copied.
                Log.info(
                    "Local project destination already exists, will not sync project files."
                )

    return True


def archive(expid: str, noclean=True, uncompress=True, create_rocrate=False) -> bool:
    """Archives an experiment: call clean (if experiment is of version 3 or later), compress folder
    to tar.gz and moves to year's folder

    :param expid: experiment identifier
    :param noclean: flag telling it whether to clean the experiment or not.
    :param uncompress: flag telling it whether to decompress or not.
    :param create_rocrate: flag to enable RO-Crate
    :return: ``True`` if the experiment has been successfully archived. ``False`` otherwise.
    """
    exp_folder = Path(BasicConfig.LOCAL_ROOT_DIR).joinpath(expid)

    if not noclean:
        # Cleaning to reduce file size.
        version = db_common.get_autosubmit_version(expid)
        if (
            version is not None
            and version.startswith("3")
            and not clean(expid, True, True, True)
        ):
            raise AutosubmitCritical(
                "Can not archive project. Clean not successful", 7012
            )

    # Getting year of last completed. If not, year of expid folder
    year = None
    tmp_folder = exp_folder.joinpath(BasicConfig.LOCAL_TMP_DIR)
    if tmp_folder.is_dir():
        for filename in tmp_folder.iterdir():
            if filename.name.endswith("COMPLETED"):
                file_year = localtime(
                    tmp_folder.joinpath(filename).stat().st_mtime
                ).tm_year
                if year is None or year < file_year:
                    year = file_year

    if year is None:
        year = localtime(os.path.getmtime(exp_folder)).tm_year
    try:
        year_path = Path(BasicConfig.LOCAL_ROOT_DIR).joinpath(str(year))
        if not year_path.exists():
            year_path.mkdir(mode=0o775, parents=True)
    except Exception as e:
        raise AutosubmitCritical(
            f"Failed to create year-directory {str(year)} for experiment {expid}",
            7012,
            str(e),
        )
    Log.info(f"Archiving in year {str(year)}")

    if create_rocrate:
        rocrate(expid, year_path)
        Log.info("RO-Crate ZIP file created!")
    else:
        # Creating tar file
        Log.info("Creating tar file ... ")
        try:
            compress_type: str
            if not uncompress:
                compress_type = "w:gz"
                output_filepath = f"{expid}.tar.gz"
            else:
                compress_type = "w"
                output_filepath = f"{expid}.tar"
            year_path_file = year_path.joinpath(output_filepath)
            with tarfile.open(year_path_file, compress_type) as tar:
                tar.add(exp_folder, arcname="")
                tar.close()
                year_path_file.chmod(mode=0o775)
        except Exception as e:
            raise AutosubmitCritical("Can not write tar file", 7012, str(e))

        Log.info("Tar file created!")

    try:
        rmtree(exp_folder)
    except Exception as e:
        Log.warning(f"Can not fully remove experiments folder: {str(e)}")
        if os.stat(exp_folder):
            try:
                tmp_folder = os.path.join(BasicConfig.LOCAL_ROOT_DIR, "tmp")
                tmp_expid = os.path.join(tmp_folder, expid + "_to_delete")
                os.rename(exp_folder, tmp_expid)
                Log.warning(f"Experiment folder renamed to: {exp_folder}_to_delete")
            except Exception as e:
                unarchive(expid, uncompressed=False, create_rocrate=create_rocrate)
                raise AutosubmitCritical(
                    "Can not remove or rename experiments folder", 7012, str(e)
                )

    Log.result("Experiment archived successfully")
    return True


def unarchive(experiment_id: str, uncompressed=True, create_rocrate=False) -> bool:
    """Unarchives an experiment.

    Decompress folder from tar.gz and moves to experiment root folder.

    :param experiment_id: experiment identifier
    :param uncompressed: if True, the tar file is uncompressed
    :param create_rocrate: flag to enable RO-Crate
    :return: True if successful, False otherwise
    """
    exp_folder = Path(BasicConfig.LOCAL_ROOT_DIR, experiment_id)

    # Searching by year. We will store it on database
    year = datetime.today().year
    archive_path = Path()
    if create_rocrate:
        compress_type = None
        output_pathfile = f"{experiment_id}.zip"
    elif not uncompressed:
        compress_type = "r:gz"
        output_pathfile = f"{experiment_id}.tar.gz"
    else:
        compress_type = "r:"
        output_pathfile = f"{experiment_id}.tar"
    while year > 2000:
        archive_path = Path(BasicConfig.LOCAL_ROOT_DIR).joinpath(
            str(year), output_pathfile
        )
        if archive_path.exists():
            break
        year -= 1

    if year == 2000:
        Log.error(f"Experiment {experiment_id} is not archived")
        return False
    Log.info(f"Experiment located in {year} archive")

    # Creating tar file
    Log.info("Unpacking tar file ... ")
    exp_folder.mkdir(exist_ok=True, parents=True)
    try:
        if create_rocrate:
            import zipfile

            with zipfile.ZipFile(str(archive_path), "r") as zip_file:
                zip_file.extractall(exp_folder)
        else:
            with tarfile.open(archive_path, compress_type) as tar:
                tar.extractall(exp_folder)
                tar.close()
    except Exception as e:
        rmtree(exp_folder, ignore_errors=True)
        Log.printlog(f"Can not extract file: {str(e)}", 6012)
        return False

    Log.info("Unpacking finished")

    try:
        archive_path.unlink()
    except Exception as e:
        Log.printlog(f"Can not remove archived file folder: {str(e)}", 7012)
        Log.result(f"Experiment {experiment_id} unarchived successfully")
        return True

    Log.result(f"Experiment {experiment_id} unarchived successfully")
    return True


def rocrate(expid: str, path: Path) -> "ROCrate | None":
    """Produces an RO-Crate archive for an Autosubmit experiment.

    Skips other crate ZIP archive files in ``tmp/ASLOGS``. It ignores
    files that start with ``<EXPID>-crate`` and end with ``.zip``.

    :param expid: experiment ID
    :param path: path to save the RO-Crate in
    :return: ``True`` if successful, ``False`` otherwise
    """
    from textwrap import dedent

    from autosubmit.statistics.statistics import Statistics

    as_conf = AutosubmitConfig(expid)
    # ``.reload`` will call the function to unify the YAML configuration.
    as_conf.reload(True)

    workflow_configuration = as_conf.experiment_data

    # Load the rocrate prepopulated file, or raise an error and write the template.
    # Similar to what COMPSs does.
    # See: https://github.com/bsc-wdc/compss/blob/9e79542eef60afa9e288e7246e697bd7ac42db08/compss/runtime/scripts/
    #      system/provenance/generate_COMPSs_RO-Crate.py
    rocrate_json = workflow_configuration.get("ROCRATE", None)
    if not rocrate_json:
        Log.error(
            dedent("""\
            No ROCRATE configuration value provided! Use it to create your
            JSON-LD schema, using @id, @type, and other schema.org attributes,
            and it will be merged with the values retrieved from the workflow
            configuration. Some values are not present in Autosubmit, such as
            license, so you must provide it if you want to include in your
            RO-Crate data, e.g. create a file $expid/conf/rocrate.yml (or use
            an existing one) with a top level ROCRATE key, containing your
            JSON-LD data:

            ROCRATE:
              INPUTS:
                # Add the extra keys to be exported.
                - "MHM"
              OUTPUTS:
                # Relative to the Autosubmit project folder.
                - "*/*.gif"
              PATCH: |
                {
                  "@graph": [
                    {
                      "@id": "./",
                      "license": "Apache-2.0",
                      "creator": {
                        "@id": "https://orcid.org/0000-0001-8250-4074"
                      }
                    },
                    {
                      "@id": "https://orcid.org/0000-0001-8250-4074",
                      "@type": "Person",
                      "affiliation": {
                          "@id": "https://ror.org/05sd8tv96"
                      }
                    },
                    ...
                  ]
                }
            """)
        )
        raise AutosubmitCritical(
            "You must provide an ROCRATE configuration key when using RO-Crate...",
            7014,
        )

    # Read job list (from pickles) to retrieve start and end time.
    # Code adapted from ``autosubmit stats``.
    job_list = load_job_list(expid, as_conf)
    jobs = job_list.get_job_list()
    exp_stats = Statistics(jobs=jobs, start=None, end=None, queue_time_fix={})
    exp_stats.calculate_statistics()
    start_time = None
    end_time = None
    # N.B.: ``exp_stats.jobs_stat`` is sorted in reverse order.
    number_of_jobs = len(exp_stats.jobs_stat)
    if number_of_jobs > 0:
        start_time = (
            exp_stats.jobs_stat[-1].start_time.replace(microsecond=0).isoformat()
        )
    if number_of_jobs > 1:
        end_time = exp_stats.jobs_stat[0].finish_time.replace(microsecond=0).isoformat()

    from autosubmit.provenance.rocrate import create_rocrate_archive

    return create_rocrate_archive(
        as_conf, rocrate_json, jobs, start_time, end_time, path
    )


def provenance(expid: str, create_rocrate: bool = False) -> bool:
    """Create the experiment provenance archive.

    :param expid: experiment identifier
    :param create_rocrate: flag to enable RO-Crate
    """

    if not create_rocrate:
        msg = "Can not create RO-Crate ZIP file. Argument '--rocrate' required"
        raise AutosubmitCritical(msg, 7012)

    aslogs_folder = Path(
        BasicConfig.LOCAL_ROOT_DIR,
        expid,
        BasicConfig.LOCAL_TMP_DIR,
        BasicConfig.LOCAL_ASLOG_DIR,
    )

    try:
        r = rocrate(expid, Path(aslogs_folder))
        Log.info("RO-Crate ZIP file created!")
        return r is not None
    except Exception as e:
        raise AutosubmitCritical(f"Error creating RO-Crate ZIP file: {str(e)}", 7012)


def report(
    expid: str,
    template_file_path="",
    show_all_parameters=False,
    folder_path="",
    placeholders=False,
) -> bool:
    """Show report for specified experiment.

    :param expid: experiment identifier
    :param template_file_path: path to template file
    :param show_all_parameters: show all parameters
    :param folder_path: path to folder
    :param placeholders: show placeholders
    """
    try:
        ignore_performance_keys = ["error_message", "warnings_job_data", "considered"]
        exp_path = os.path.join(BasicConfig.LOCAL_ROOT_DIR, expid)
        tmp_path = os.path.join(exp_path, BasicConfig.LOCAL_TMP_DIR)
        if folder_path is not None and len(str(folder_path)) > 0:
            tmp_path = folder_path
        # Gather experiment info
        as_conf = AutosubmitConfig(expid)
        try:
            as_conf.reload(True)
            parameters = as_conf.load_parameters()
        except Exception:
            raise AutosubmitCritical(
                "Unable to gather the parameters from config files, check permissions.",
                7012,
            )
        # Performance Metrics call
        try:
            import requests

            BasicConfig.read()
            request = requests.get(
                f"{BasicConfig.AUTOSUBMIT_API_URL}/performance/{expid}"
            )
            performance_metrics = json.loads(request.text)
            # If error, then None
            performance_metrics = (
                None
                if performance_metrics and performance_metrics["error"] is True
                else performance_metrics
            )
            if performance_metrics:
                for key in ignore_performance_keys:
                    performance_metrics.pop(key, None)
        except Exception:
            Log.printlog("Autosubmit couldn't retrieve performance metrics.")
            performance_metrics = None
        # Preparation for section parameters
        try:
            submitter = ParamikoSubmitter(as_conf=as_conf)
            hpcarch = submitter.platforms[as_conf.get_platform()]
        except Exception as e:
            Log.warning(
                f"Failed creating Paramiko submitter, will try loading only the local platform: {str(e)}"
            )
            submitter = ParamikoSubmitter(as_conf=as_conf)
            hpcarch = submitter.platforms[as_conf.get_platform()]

        job_list = load_job_list(expid, as_conf)
        for job in job_list.get_job_list():
            if job.platform_name is None or job.platform_name == "":
                job.platform_name = hpcarch.name
            job.platform = submitter.platforms[job.platform_name]

        if show_all_parameters:
            Log.info("Gathering all parameters (all keys are on upper_case)")
            parameter_output = f"{expid}_parameter_list_{datetime.today().strftime('%Y%m%d-%H%M%S')}.txt"
            parameter_file = open(os.path.join(tmp_path, parameter_output), "w")
            # parameters
            parameters = as_conf.load_parameters()
            global_keys = set(parameters.keys())
            jobs_parameters = {}
            try:
                for job in job_list.get_job_list():
                    job_parameters = job.update_parameters(as_conf, set_attributes=True)
                    for key, value in job_parameters.items():
                        if key in global_keys or key.startswith("JOBS."):
                            continue
                        jobs_parameters["JOBS" + "." + job.section + "." + key] = value
            except Exception:
                pass
            parameters.update(jobs_parameters)
            for key, value in parameters.items():
                if value is not None and len(str(value)) > 0:
                    full_value = key + "=" + str(value) + "\n"
                    parameter_file.write(full_value)
                else:
                    if placeholders:
                        parameter_file.write(key + "=" + "%" + key + "%" + "\n")
                    else:
                        parameter_file.write(key + "=" + "-" + "\n")

            if performance_metrics is not None and len(str(performance_metrics)) > 0:
                for key in performance_metrics:
                    parameter_file.write(
                        f"{key} = {performance_metrics.get(key, '-')}\n"
                    )
            parameter_file.close()

            os.chmod(os.path.join(tmp_path, parameter_output), 0o755)
            Log.result(
                f"A list of all parameters has been written on {os.path.join(tmp_path, parameter_output)}"
            )

        if template_file_path is not None:
            if not os.path.exists(template_file_path):
                raise AutosubmitCritical(
                    f"Template {template_file_path} doesn't exist ", 7014
                )
            Log.info("Rendering report template (keys are case-insensitive)")
            with open(template_file_path, "r") as f:
                template_content = f.read()
            lookup = {k.upper(): str(v) for k, v in parameters.items()}
            if performance_metrics:
                lookup.update(
                    {k.upper(): str(v) for k, v in performance_metrics.items()}
                )
            unknown: list[str] = []

            def _sub(match):
                escaped, key = match.group(1), match.group(2)
                if escaped is not None:
                    return f"%{escaped}%"
                value = lookup.get(key.upper())
                if value is None or value == "":
                    unknown.append(key)
                    return f"%{key}%" if placeholders else "-"
                return value

            rendered = sub(r"%%([^%\s]+)%%|%([^%\s]+)%", _sub, template_content)
            if unknown:
                unique = sorted(set(unknown))
                sample = ", ".join(unique[:10])
                suffix = "..." if len(unique) > 10 else ""
                rendering = "kept verbatim" if placeholders else 'replaced with "-"'
                Log.warning(
                    f"{len(unique)} placeholder(s) in the template did not "
                    f"match any parameter and were {rendering}: {sample}{suffix}"
                )
            template_suffix = os.path.splitext(template_file_path)[1] or ".txt"
            report = (
                f"{expid}_report_"
                f"{datetime.today().strftime('%Y%m%d-%H%M%S')}"
                f"{template_suffix}"
            )
            report_path = os.path.join(tmp_path, report)
            with open(report_path, "w") as f:
                f.write(rendered)
            os.chmod(report_path, 0o755)
            Log.result(f"Report {report} has been created on {report_path}")
        return True
    except AutosubmitError:
        raise
    except AutosubmitCritical:
        raise
    except Exception as e:
        raise AutosubmitCritical(
            "Unknown error while reporting the parameters list, likely it is due IO issues",
            7040,
            str(e),
        )
