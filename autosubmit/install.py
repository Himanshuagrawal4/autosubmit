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

"""Code to install and set up Autosubmit on a new environment."""

from importlib.resources import files
from pathlib import Path

from autosubmit.config.basicconfig import BasicConfig
from autosubmit.database.db_common import create_db
from autosubmit.log.log import Log

__all__ = ["create_required_directories", "install"]


_DEFAULT_DIRECTORY_MODE = 0o775


def _get_required_directories() -> dict[Path, int]:
    """Return the directories required by Autosubmit installation.

    :return: Mapping of directory paths to their required permissions.
    """
    return {
        Path(BasicConfig.LOCAL_ROOT_DIR): _DEFAULT_DIRECTORY_MODE,
        Path(BasicConfig.GLOBAL_LOG_DIR): _DEFAULT_DIRECTORY_MODE,
        Path(BasicConfig.STRUCTURES_DIR): _DEFAULT_DIRECTORY_MODE,
        Path(BasicConfig.JOBDATA_DIR): _DEFAULT_DIRECTORY_MODE,
        Path(BasicConfig.HISTORICAL_LOG_DIR): _DEFAULT_DIRECTORY_MODE,
        Path(BasicConfig.DB_DIR): _DEFAULT_DIRECTORY_MODE,
    }


def _create_directories(directories: dict[Path, int]) -> None:
    """Create directories and set their permissions.

    :param directories: Mapping of directory paths to their required permissions.
    :raises OSError: If a directory cannot be created or its permissions cannot
        be set.
    """
    for path, mode in directories.items():
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(mode)


def create_required_directories() -> None:
    """Create the directories required by Autosubmit.

    :raises OSError: If a directory cannot be created or its permissions cannot
        be set.
    """
    directories = _get_required_directories()
    _create_directories(directories)

    Log.result(
        "\n".join(
            [
                "Directories have been created and configured successfully:",
                *map(str, directories),
            ]
        )
    )


def _create_sqlite_database() -> bool:
    """Create the Autosubmit SQLite database.

    :return: ``True`` if the database was created successfully, otherwise
        ``False`` if the database already exists or could not be created.
    """
    database_path = Path(BasicConfig.DB_PATH)

    if database_path.exists():
        Log.error("Database already exists.")
        return False

    Log.info("Creating autosubmit database...")

    query_file = files("autosubmit.database") / "data/autosubmit.sql"
    query = query_file.read_text()

    if not create_db(query):
        Log.error("Can not write database file")
        return False

    Log.result("Autosubmit database created successfully")
    return True


def _create_postgres_database() -> bool:
    """Create the Autosubmit PostgreSQL database.

    :return: ``True`` if the database was created successfully, otherwise
        ``False`` if the database could not be created.
    """
    Log.info("Creating autosubmit Postgres database...")

    if not create_db(""):
        Log.error("Failed to create Postgres database")
        return False

    return True


def _create_database() -> bool:
    """Create the configured Autosubmit database.

    :return: ``True`` if the database was created successfully, otherwise
        ``False`` if the database could not be created.
    """
    if BasicConfig.DATABASE_BACKEND == "sqlite":
        return _create_sqlite_database()

    return _create_postgres_database()


def install() -> bool:
    """Create the directories and database required by Autosubmit.

    :return: ``True`` if the installation completed successfully, otherwise
        ``False`` if the database could not be created.
    :raises OSError: If a required directory cannot be created or its
        permissions cannot be set.
    """
    create_required_directories()
    return _create_database()
