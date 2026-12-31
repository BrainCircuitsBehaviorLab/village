import logging
import os
import shlex
import subprocess
from datetime import datetime
from pathlib import Path

import fire

from village.external_camera.server import SUFFIX as EXTERNAL_SUFFIX
from village.scripts.time_utils import time_utils
from village.scripts.utils import same_disk, setup_logging

# Files checked in each ssh call: all of them in a single command could exceed
# the maximum length of a command line.
REMOTE_CHECK_BATCH = 200


def check_files_for_backup_remote(
    files: list[str],
    directory: str,
    backup_dir: str,
    remote_user: str,
    remote_host: str,
    port: int | None,
) -> list[str]:
    """Checks which files have been backed up on a remote server.

    The files are checked in batches of REMOTE_CHECK_BATCH, one ssh call each.
    If a call fails, its files are kept (not removed) and the error is logged.

    Args:
        files (list[str]): List of filenames to check.
        directory (str): The local directory containing the files.
        backup_dir (str): The remote backup directory.
        remote_user (str): Username on remote system.
        remote_host (str): Remote hostname or IP.
        port (int | None): SSH port.

    Returns:
        list[str]: List of full paths of files that can be safe to remove locally.
    """
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    if port is not None:
        ssh += ["-p", str(port)]
    ssh.append(f"{remote_user}@{remote_host}")

    files_to_remove = []
    for i in range(0, len(files), REMOTE_CHECK_BATCH):
        batch = files[i : i + REMOTE_CHECK_BATCH]
        backup_paths = [str(Path(backup_dir, f)) for f in batch]
        # Runs on the server: prints the backup paths that exist
        remote_command = (
            "for f in "
            + " ".join(shlex.quote(b) for b in backup_paths)
            + '; do if [ -e "$f" ]; then echo "$f"; fi; done'
        )
        try:
            result = subprocess.run(
                [*ssh, remote_command], capture_output=True, timeout=120
            )
        except Exception as e:
            logging.error(f"Could not check the backup on the server: {e}")
            continue
        if result.returncode != 0:
            logging.error(
                "Could not check the backup on the server: "
                + result.stderr.decode(errors="replace").strip()
            )
            continue
        backed_up = set(result.stdout.decode().splitlines())
        for file, backup_path in zip(batch, backup_paths, strict=True):
            if backup_path in backed_up:
                files_to_remove.append(str(Path(directory, file)))

    return files_to_remove


def check_files_for_backup_local(
    files: list[str], directory: str, backup_dir: str
) -> list[str]:
    """Checks which files have been backed up locally (e.g., external drive).

    If the backup directory is on the same disk as the files (the external
    drive is not mounted), nothing is considered backed up.

    Args:
        files (list[str]): List of filenames to check.
        directory (str): The local directory containing the source files.
        backup_dir (str): The local backup directory.

    Returns:
        list[str]: List of full paths of files that can be safe to remove.
    """
    if same_disk(backup_dir, directory):
        logging.error(
            f"The backup directory {backup_dir} is on the same disk as the videos,"
            " not on an external drive: no video is removed."
        )
        return []
    files_to_remove = []
    for file in files:
        try:
            backup_path = Path(backup_dir, file)
            if backup_path.exists():
                files_to_remove.append(str(Path(directory, file)))
        except Exception:
            pass
    return files_to_remove


def parse_timestamp_from_filename(filename: str) -> datetime | None:
    """Parses a timestamp from a filename.

    Args:
        filename (str): The filename string.

    Returns:
        datetime | None: The parsed datetime object, or None if parsing fails.
    """
    # Assuming the timestamp is in the format ..._..._YYYYMMDD_HHMMSS.something,
    # or ..._YYYYMMDD_HHMMSS_EXTERNAL.something (videos of the external camera),
    # read as the same name without _EXTERNAL
    head, external, extension = filename.rpartition(EXTERNAL_SUFFIX + ".")
    name = head + "." + extension if external else filename
    try:
        timestamp_str = name.split("_")[-2] + name.split("_")[-1].split(".")[0]
        return datetime.strptime(timestamp_str, "%Y%m%d%H%M%S")
    except (ValueError, IndexError):  # IndexError: a name without "_"
        return None


def remove_old_data(
    directory: str,
    days: int,
    safe: bool,
    backup_dir: str,
    remote: bool,
    remote_user: str | None = None,
    remote_host: str | None = None,
    port: int | None = None,
    only_corridor: bool = False,
) -> None:
    """Core logic to identify and remove old data files.

    Args:
        directory (str): Directory to clean up.
        days (int): Retention period in days.
        safe (bool): If True, verifies backup before deletion.
        backup_dir (str): Backup directory path.
        remote (bool): If True, checks remote backup; otherwise local.
        remote_user (str | None): Remote username.
        remote_host (str | None): Remote host.
        port (int | None): SSH port.
        only_corridor (bool): If True, only the corridor videos (CORRIDOR_*) are
            removed, and the task videos are left untouched (used when there is
            no synchronization, so the task videos have no backup).
    """
    removed_count = 0
    files_to_check = []
    files_to_remove = []
    cutoff = time_utils.hours_ago(days * 24)

    for root, _dirs, files in os.walk(directory):
        for file in files:
            file_path = str(Path(root, file))
            relative_file_path = os.path.relpath(file_path, directory)
            file_timestamp = parse_timestamp_from_filename(file)

            if file_timestamp and file_timestamp < cutoff:
                # if file starts with CORRIDOR_, remove it
                if file.startswith("CORRIDOR_"):
                    removed_count = remove_file(file_path, removed_count)
                elif only_corridor:
                    continue
                elif backup_dir:
                    files_to_check.append(relative_file_path)
                else:
                    removed_count = remove_file(file_path, removed_count)

    if safe:
        if remote:
            assert (
                remote_user is not None
            ), "Remote user must be provided for remote backup check"
            assert (
                remote_host is not None
            ), "Remote host must be provided for remote backup check"

            files_to_remove = check_files_for_backup_remote(
                files_to_check, directory, backup_dir, remote_user, remote_host, port
            )
        else:
            files_to_remove = check_files_for_backup_local(
                files_to_check, directory, backup_dir
            )
    else:
        logging.info("Safe mode is off, skipping backup check")
        files_to_remove = files_to_check

    for file in files_to_remove:
        removed_count = remove_file(file, removed_count)

    if removed_count == 0:
        logging.info(f"No files removed from {directory}")
    else:
        logging.info(
            f"Removed {removed_count} files older than {days} days from {directory}"
        )


def remove_file(file_path: str, removed_count: int) -> int:
    """Removes a single file and logs the action.

    Args:
        file_path (str): Path to the file.
        removed_count (int): Current count of removed files.

    Returns:
        int: Updated count of removed files.
    """
    Path(file_path).unlink()
    logging.info(f"Removed {file_path}")
    return removed_count + 1


def main(
    directory: str,
    days: int,
    safe: bool,
    backup_dir: str,
    remote: bool,
    remote_user: str | None = None,
    remote_host: str | None = None,
    port: int | None = None,
    only_corridor: bool = False,
) -> None:
    """Main function to remove old data files from a directory.

    Args:
        directory (str): Directory to clean up.
        days (int): Retention period in days.
        safe (bool): If True, verifies backup before deletion.
        backup_dir (str): Backup directory path.
        remote (bool): If True, checks remote backup; otherwise local.
        remote_user (str | None): Remote username.
        remote_host (str | None): Remote host.
        port (int | None): SSH port.
        only_corridor (bool): If True, only the corridor videos are removed.
    """

    log_file, file_handler = setup_logging(logs_subdirectory="data_removal_logs")
    logging.info(f"Logging to file: {log_file}")
    try:
        remove_old_data(
            directory,
            days,
            safe,
            backup_dir,
            remote,
            remote_user,
            remote_host,
            port,
            only_corridor,
        )
    except Exception as e:
        logging.error(f"An error occurred: {str(e)}")
    logging.info("Data removal script completed")

    # Close the log file handler properly
    logging.getLogger().removeHandler(file_handler)
    file_handler.close()
    logging.shutdown()


if __name__ == "__main__":
    fire.Fire(main)
    # main(
    #     directory="/home/pi/village_projects/visual_and_COT/data/videos",
    #     days=8,
    #     safe=True,
    #     backup_dir="/archive/training_village/visual_and_COT_data/videos",
    #     remote=True,
    #     remote_user="training_village",
    #     remote_host="cluster",
    #     # port=4022,
    # )
