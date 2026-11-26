"""
Mergin Media Sync - a tool to sync media files from Mergin projects to other storage backends

Copyright (C) 2021 Lutra Consulting

License: MIT
"""

import argparse
import datetime
import gc
import os
import pathlib
import time

from config import (
    config,
    project_dir,
    validate_config,
    ConfigError,
    update_config_path,
)
from drivers import DriverError, create_driver
from media_sync import (
    auth_token_expires_soon,
    auth_token_rejected,
    create_mergin_client,
    mc_download,
    media_sync_push,
    mc_pull,
    AuthTokenStore,
    MediaSyncError,
)
from version import __version__
from log_functions import (
    LOG_LEVELS,
    handle_error_and_exit,
    logger,
    setup_logger,
)

# upper limit (in seconds) of the wait time between retries after repeated failures
MAX_RETRY_WAIT = 600
# upper limit (in seconds) of the wait time for failed logins - credentials rejected
# by the server can not be fixed by retrying and too frequent failed logins may lock the account
MAX_LOGIN_RETRY_WAIT = 3600
# default number of consecutive failed retries of startup (login / initial download) or unexpected errors before the daemon exits
DEFAULT_MAX_FAILED_RETRIES = 10


def retry_wait_time(
    sleep_time: int, failures: int, max_wait: int = MAX_RETRY_WAIT
) -> int:
    """Seconds to wait before the next attempt after `failures` consecutive failed attempts.

    Doubles with each failure up to max_wait, but never less than sleep_time."""
    # limit the exponent to avoid huge numbers with many failures
    wait_time = sleep_time * 2 ** min(failures - 1, 32)
    return min(wait_time, max(sleep_time, max_wait))


def run_sync_cycle(mc, drivers):
    """Sync all projects. Download the project if it is not present yet or pull changes, then sync media files.

    Failure of one project does not prevent syncing the others, MediaSyncError is raised at the end
    if any of the projects failed.

    :param drivers: list of (project settings, driver) tuples
    """
    failed = []
    for project, driver in drivers:
        name = project.project_name
        try:
            if not os.path.exists(project_dir(project)):
                logger.info(
                    f"Project {name}: directory not found. Downloading from Mergin maps server..."
                )
                files_to_sync = mc_download(mc, project)
            else:
                logger.info(
                    f"Project {name}: pulling changes from Mergin maps server..."
                )
                files_to_sync = mc_pull(mc, project)
            media_sync_push(mc, driver, project, files_to_sync)
            logger.info(f"Project {name}: sync complete.")
        except MediaSyncError as e:
            logger.error(f"Project {name}: media sync error: {e}")
            failed.append(name)

    if failed:
        raise MediaSyncError(f"Sync failed for projects: {', '.join(failed)}")


def run_daemon(drivers, sleep_time: int, max_failed_retries: int) -> None:
    """Keep syncing until killed. Failures (including login and initial download) are retried within
    this process with exponential backoff instead of exiting, so the daemon does not
    log in again on every restart by the container / service manager.

    Sync errors after a successful start are retried indefinitely. Startup failures (login, initial download)
    and unexpected errors make the daemon exit after `max_failed_retries` consecutive failed retries (0 = never exit).
    """
    mc = None
    started = False
    failures = 0
    fatal_failures = 0

    while True:
        logger.info(
            f"Heartbeat: {datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat()} UTC"
        )
        login_failed = False

        try:
            if mc is None:
                logger.info("Logging in to Mergin maps server...")
                mc = create_mergin_client()

            run_sync_cycle(mc, drivers)
            started = True

            if auth_token_expires_soon(mc):
                logger.info("Refreshing Mergin maps server auth token...")
                mc = create_mergin_client()

            failures = 0
            fatal_failures = 0

        except Exception as e:
            failures += 1
            # client is created by login as the first step, so no client means the login has failed
            login_failed = mc is None
            if not started or not isinstance(e, MediaSyncError):
                fatal_failures += 1
            if isinstance(e, MediaSyncError):
                logger.error(f"Media sync error: {e}")
            else:
                logger.exception(f"Unexpected error: {e!r}")

            if max_failed_retries and fatal_failures > max_failed_retries:
                handle_error_and_exit(
                    f"Giving up after {max_failed_retries} retries, the daemon will exit"
                )
            # server may reject the token before it expires, log in again on the next attempt in such case
            if mc is not None and auth_token_rejected(mc):
                logger.warning(
                    "Mergin maps server auth token was rejected, going to log in again"
                )
                AuthTokenStore.from_config().remove()
                mc = None

        if failures:
            wait_time = retry_wait_time(
                sleep_time,
                failures,
                MAX_LOGIN_RETRY_WAIT if login_failed else MAX_RETRY_WAIT,
            )
            logger.info(
                f"Failed attempt #{failures}, going to sleep for {wait_time} seconds before retrying"
            )
        else:
            wait_time = sleep_time
            logger.info(f"Sleeping for {wait_time} seconds...")
        time.sleep(wait_time)


def main():
    parser = argparse.ArgumentParser(
        prog="media_sync_daemon.py",
        description="Synchronization tool for media files in Mergin Maps project to other backends.",
        epilog="www.merginmaps.com",
    )

    parser.add_argument(
        "config_file",
        nargs="?",
        default="config.yaml",
        help="Path to file with configuration. Default is ./config.yaml",
    )
    parser.add_argument(
        "--log-file",
        default="",
        help="Store logging also to file.",
    )
    parser.add_argument(
        "--log-verbosity",
        choices=LOG_LEVELS,
        default="INFO",
        help="Set level of logging into log file. Default is INFO.",
    )

    args = parser.parse_args()
    try:
        setup_logger(
            pathlib.Path(args.log_file) if args.log_file else None,
            args.log_verbosity,
        )
    except OSError as e:
        parser.error(f"Unable to open log file: {e}")
    logger.info(f"== Starting Mergin Media Sync daemon v{__version__} ==")

    try:
        update_config_path(args.config_file)
        validate_config(config)
    except (IOError, ConfigError) as e:
        handle_error_and_exit(f"Configuration error: {e}")

    sleep_time = config.as_int("daemon.sleep_time")
    max_failed_retries = config.get(
        "daemon.max_failed_retries", default=DEFAULT_MAX_FAILED_RETRIES, cast="@int"
    )

    drivers = []
    for project in config.projects:
        try:
            drivers.append((project, create_driver(config, project)))
        except DriverError as e:
            handle_error_and_exit(
                f"Driver error in project {project.project_name}: {e}"
            )

    logger.info("Entering sync loop...")
    run_daemon(drivers, sleep_time, max_failed_retries)


if __name__ == "__main__":
    main()
