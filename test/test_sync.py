"""
Mergin Media Sync - a tool to sync media files from Mergin projects to other storage backends

Copyright (C) 2021 Lutra Consulting

License: MIT
"""

import contextlib
import pytest
import os
import shutil
import sqlite3
import time
import uuid
from datetime import datetime, timezone

from mergin import MerginClient, MerginProject, ClientError

from drivers import S3Driver, LocalDriver, GoogleDriveDriver, DriverError
from media_sync import (
    SyncedFiles,
    _find_late_references,
    main,
    config,
    mc_pull,
    media_sync_push,
    mc_download,
    MediaSyncError,
)
from config import validate_config, ConfigError, resolve_s3_config, S3_SETTINGS

from .conftest import (
    API_USER,
    WORKSPACE,
    TMP_DIR,
    TEST_DATA_DIR,
    USER_PWD,
    SERVER_URL,
    TEST_DATA_DIR,
    S3_ENDPOINT,
    S3_ACCESS_KEY,
    S3_SECRET_KEY,
    AWS_S3_BUCKET,
    AWS_S3_REGION,
    AWS_ACCESS_KEY_ID,
    AWS_SECRET_ACCESS_KEY,
    GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE,
    GOOGLE_DRIVE_FOLDER,
    cleanup,
    prepare_mergin_project,
)

from .utils import google_drive_delete_folder, google_drive_list_files_in_folder


def test_sync(mc):
    """Test media sync starting from fresh project and download and then following scenarios

    - simple full copy of all images without reference -> mergin server is not aware of any changes
    - copy only .jpg images -> .png file is ignored
    - copy + change reference table in gpkg -> geopackage is modified
    - move mode -> .jpg file is removed from mergin server
    - switch to .png images and enable lookup only in /images subdirectory -> nothing to do
    """
    project_name = "mediasync_test"
    full_project_name = WORKSPACE + "/" + project_name
    work_project_dir = os.path.join(
        TMP_DIR, project_name + "_work", project_name
    )  # project checkout in working dir for mediasync
    driver_dir = os.path.join(
        TMP_DIR, project_name + "_driver"
    )  # destination dir for 'local' driver

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir), driver_dir])
    prepare_mergin_project(mc, full_project_name)

    # patch config to fit testing purposes
    config.update(
        {
            "ALLOWED_EXTENSIONS": ["png", "jpg"],
            "MERGIN__USERNAME": API_USER,
            "MERGIN__PASSWORD": USER_PWD,
            "MERGIN__URL": SERVER_URL,
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "DRIVER": "local",
            "LOCAL__DEST": driver_dir,
            "OPERATION_MODE": "copy",
            "REFERENCES": [
                {
                    "file": None,
                    "table": None,
                    "local_path_column": None,
                    "driver_path_column": None,
                }
            ],
        }
    )

    main()
    # check synced images
    assert os.path.exists(os.path.join(driver_dir, "img1.png"))
    assert os.path.exists(os.path.join(driver_dir, "images", "img2.jpg"))

    # files in mergin project still exist (copy mode)
    assert os.path.exists(os.path.join(work_project_dir, "img1.png"))
    assert os.path.exists(os.path.join(work_project_dir, "images", "img2.jpg"))

    # no reference changes - no changes to mergin project at all
    project_info = mc.project_info(full_project_name)
    assert project_info["version"] == "v1"
    # remove artifacts from previous run
    shutil.rmtree(work_project_dir)
    shutil.rmtree(driver_dir)

    # limit sync to .jpg only
    config.update({"allowed_extensions": ["jpg"]})
    main()
    # check synced images
    assert not os.path.exists(os.path.join(driver_dir, "img1.png"))
    assert os.path.exists(os.path.join(driver_dir, "images", "img2.jpg"))
    shutil.rmtree(work_project_dir)
    shutil.rmtree(driver_dir)

    # enable references updates
    config.update(
        {
            "REFERENCES": [
                {
                    "file": "survey.gpkg",
                    "table": "notes",
                    "local_path_column": "photo",
                    "driver_path_column": "ext_url",
                }
            ]
        }
    )

    main()
    # check synced images
    copied_file = os.path.join(driver_dir, "images", "img2.jpg")
    assert os.path.exists(copied_file)

    # check references have been changed and pushed
    project_info = mc.project_info(full_project_name)
    assert project_info["version"] == "v2"
    gpkg_conn = sqlite3.connect(
        os.path.join(work_project_dir, config.references[0].file)
    )
    gpkg_cur = gpkg_conn.cursor()
    sql = f"SELECT count(*) FROM {config.references[0].table} WHERE {config.references[0].driver_path_column}='{copied_file}'"
    gpkg_cur.execute(sql)
    assert gpkg_cur.fetchone()[0] == 1
    shutil.rmtree(work_project_dir)
    shutil.rmtree(driver_dir)

    # change to 'move' mode
    config.update({"OPERATION_MODE": "move"})

    main()
    # check synced images
    copied_file = os.path.join(driver_dir, "images", "img2.jpg")
    assert os.path.exists(copied_file)
    # file in mergin project do not exist anymore
    assert not os.path.exists(os.path.join(work_project_dir, "images", "img2.jpg"))
    project_info = mc.project_info(full_project_name)
    assert project_info["version"] == "v3"
    moved_file = next(
        (f for f in project_info["files"] if f["path"] == "images/img2.jpg"), None
    )
    assert not moved_file
    gpkg_conn = sqlite3.connect(
        os.path.join(work_project_dir, config.references[0].file)
    )
    gpkg_cur = gpkg_conn.cursor()
    sql = f"SELECT count(*) FROM {config.references[0].table} WHERE {config.references[0].local_path_column} is Null AND {config.references[0].driver_path_column}='{copied_file}'"
    gpkg_cur.execute(sql)
    assert gpkg_cur.fetchone()[0] == 1
    shutil.rmtree(work_project_dir)
    shutil.rmtree(driver_dir)

    # change mode to .png and also base project path to 'images' - nothing should be done
    config.update({"allowed_extensions": ["png"], "base_path": "images"})
    main()
    # check synced images
    copied_file = os.path.join(driver_dir, "images", "img1.png")
    assert not os.path.exists(copied_file)
    project_info = mc.project_info(full_project_name)
    assert project_info["version"] == "v3"


def test_pull_and_sync(mc):
    """Test media sync if mergin project is ahead of locally downloaded one"""
    project_name = "mediasync_test_pull"
    full_project_name = WORKSPACE + "/" + project_name
    work_project_dir = os.path.join(TMP_DIR, project_name + "_work", project_name)
    driver_dir = os.path.join(TMP_DIR, project_name + "_driver")

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir), driver_dir])
    prepare_mergin_project(mc, full_project_name)

    config.update(
        {
            "MERGIN__USERNAME": API_USER,
            "MERGIN__PASSWORD": USER_PWD,
            "MERGIN__URL": SERVER_URL,
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "DRIVER": "local",
            "LOCAL__DEST": driver_dir,
            "OPERATION_MODE": "copy",
            "ALLOWED_EXTENSIONS": ["png", "jpg"],
            "BASE_PATH": None,
            "REFERENCES": [
                {
                    "file": None,
                    "table": None,
                    "local_path_column": None,
                    "driver_path_column": None,
                }
            ],
        }
    )
    # initial run
    main()

    # let's update project on server - create new .png file and modify reference .gpkg file
    project_dir = os.path.join(TMP_DIR, project_name + "_create")
    if os.path.exists(project_dir):
        shutil.rmtree(project_dir)
    # media sync working dir contains only media files (sparse checkout), use full project copy instead
    mc.download_project(full_project_name, project_dir)
    shutil.copyfile(
        os.path.join(project_dir, "img1.png"), os.path.join(project_dir, "img_new.png")
    )
    gpkg_conn = sqlite3.connect(os.path.join(project_dir, "survey.gpkg"))
    gpkg_conn.enable_load_extension(True)
    gpkg_cur = gpkg_conn.cursor()
    gpkg_cur.execute('SELECT load_extension("mod_spatialite")')
    gpkg_cur.execute("update notes set photo = 'img_new.png' where name = 'test'")
    gpkg_conn.commit()
    mc.push_project(project_dir)
    project_info = mc.project_info(full_project_name)
    assert project_info["version"] == "v2"

    files_to_sync = mc_pull(mc)
    driver = LocalDriver(config)
    media_sync_push(mc, driver, files_to_sync)
    # check synced image
    assert os.path.exists(os.path.join(driver_dir, "img_new.png"))


def test_sparse_checkout(mc):
    """Test only media files and referenced geopackages are downloaded from mergin project
    and project is downloaded again when the configuration of synced files changes"""
    project_name = "mediasync_test_sparse"
    full_project_name = WORKSPACE + "/" + project_name
    work_project_dir = os.path.join(TMP_DIR, project_name + "_work", project_name)
    driver_dir = os.path.join(TMP_DIR, project_name + "_driver")

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir), driver_dir])
    prepare_mergin_project(mc, full_project_name)

    config.update(
        {
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "DRIVER": "local",
            "LOCAL__DEST": driver_dir,
            "OPERATION_MODE": "copy",
            "ALLOWED_EXTENSIONS": ["jpg"],
            "BASE_PATH": None,
            "REFERENCES": [],
        }
    )
    main()
    assert os.path.exists(os.path.join(driver_dir, "images", "img2.jpg"))
    # only .jpg files are downloaded, other project files are not
    assert os.path.exists(os.path.join(work_project_dir, "images", "img2.jpg"))
    assert not os.path.exists(os.path.join(work_project_dir, "img1.png"))
    assert not os.path.exists(os.path.join(work_project_dir, "survey.gpkg"))
    assert not os.path.exists(os.path.join(work_project_dir, "project.qgz"))

    # nothing changed on server
    assert mc_pull(mc) == []

    # project is updated on server - out of sync scope file only, local version is updated anyway
    project_dir = os.path.join(TMP_DIR, project_name + "_create")
    if os.path.exists(project_dir):
        shutil.rmtree(project_dir)
    mc.download_project(full_project_name, project_dir)
    shutil.copyfile(
        os.path.join(project_dir, "img1.png"), os.path.join(project_dir, "img_new.png")
    )
    mc.push_project(project_dir)
    assert not mc_pull(mc)
    assert MerginProject(work_project_dir).version() == "v2"
    assert not os.path.exists(os.path.join(work_project_dir, "img_new.png"))

    # change of synced files leads to new download of the project with new filter
    config.update(
        {
            "ALLOWED_EXTENSIONS": ["png"],
            "REFERENCES": [
                {
                    "file": "survey.gpkg",
                    "table": "notes",
                    "local_path_column": "photo",
                    "driver_path_column": "ext_url",
                }
            ],
        }
    )
    main()
    assert os.path.exists(os.path.join(driver_dir, "img1.png"))
    assert os.path.exists(os.path.join(driver_dir, "img_new.png"))
    assert os.path.exists(os.path.join(work_project_dir, "img1.png"))
    assert os.path.exists(os.path.join(work_project_dir, "survey.gpkg"))
    assert not os.path.exists(os.path.join(work_project_dir, "images", "img2.jpg"))
    assert not os.path.exists(os.path.join(work_project_dir, "project.qgz"))
    # references were updated and pushed
    assert mc.project_info(full_project_name)["version"] == "v3"


def test_legacy_full_checkout(mc):
    """Test project downloaded by older version of media sync (full checkout without filter)
    is downloaded again with sparse checkout filter only once"""
    project_name = "mediasync_test_legacy"
    full_project_name = WORKSPACE + "/" + project_name
    work_project_dir = os.path.join(TMP_DIR, project_name + "_work", project_name)
    driver_dir = os.path.join(TMP_DIR, project_name + "_driver")

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir), driver_dir])
    prepare_mergin_project(mc, full_project_name)

    config.update(
        {
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "DRIVER": "local",
            "LOCAL__DEST": driver_dir,
            "OPERATION_MODE": "copy",
            "ALLOWED_EXTENSIONS": ["jpg"],
            "BASE_PATH": None,
            "REFERENCES": [
                {
                    "file": "survey.gpkg",
                    "table": "notes",
                    "local_path_column": "photo",
                    "driver_path_column": "ext_url",
                }
            ],
        }
    )
    # full checkout as done by older versions of media sync
    mc.download_project(full_project_name, work_project_dir)
    assert os.path.exists(os.path.join(work_project_dir, "project.qgz"))
    assert MerginProject(work_project_dir).file_filter()["include"] is None

    # first pull downloads project again with filter
    files_to_sync = mc_pull(mc)
    assert [f["path"] for f in files_to_sync] == ["images/img2.jpg"]
    assert MerginProject(work_project_dir).file_filter()["include"] == [
        "*.jpg",
        "survey.gpkg",
    ]
    assert not os.path.exists(os.path.join(work_project_dir, "project.qgz"))
    assert not os.path.exists(os.path.join(work_project_dir, "img1.png"))
    media_sync_push(mc, LocalDriver(config), files_to_sync)
    assert os.path.exists(os.path.join(driver_dir, "images", "img2.jpg"))
    assert mc.project_info(full_project_name)["version"] == "v2"

    # following pull does not download project again (marker file would be removed)
    marker_file = os.path.join(work_project_dir, "marker.txt")
    with open(marker_file, "w") as f:
        f.write("not part of sparse checkout")
    assert mc_pull(mc) == []
    assert os.path.exists(marker_file)


def _list_s3_objects(driver, bucket):
    """Return dict of object names and their content types in S3 bucket"""
    objects = driver.client.list_objects_v2(Bucket=bucket).get("Contents", [])
    return {
        o["Key"]: driver.client.head_object(Bucket=bucket, Key=o["Key"])["ContentType"]
        for o in objects
    }


def test_s3_backend(mc):
    """Test media sync connected to S3-compatible backend (needs local service running)"""
    project_name = "mediasync_test_s3"
    full_project_name = WORKSPACE + "/" + project_name
    work_project_dir = os.path.join(TMP_DIR, project_name + "_work", project_name)

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir)])
    prepare_mergin_project(mc, full_project_name)

    # patch config to fit testing purposes
    config.update(
        {
            "MERGIN__USERNAME": API_USER,
            "MERGIN__PASSWORD": USER_PWD,
            "MERGIN__URL": SERVER_URL,
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "OPERATION_MODE": "copy",
            "REFERENCES": [
                {
                    "file": None,
                    "table": None,
                    "local_path_column": None,
                    "driver_path_column": None,
                }
            ],
            "DRIVER": "s3",
            "S3__ENDPOINT": S3_ENDPOINT,
            "S3__ACCESS_KEY": S3_ACCESS_KEY,
            "S3__SECRET_KEY": S3_SECRET_KEY,
            "S3__BUCKET": "test",
            "S3__SECURE": False,
        }
    )

    main()
    # check synced images and their content types
    driver = S3Driver(config)
    s3_objects = _list_s3_objects(driver, "test")
    assert s3_objects["img1.png"] == "image/png"
    assert s3_objects["images/img2.jpg"] == "image/jpeg"

    # files in mergin project still exist (copy mode)
    assert os.path.exists(os.path.join(work_project_dir, "img1.png"))
    assert os.path.exists(os.path.join(work_project_dir, "images", "img2.jpg"))

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir)])
    prepare_mergin_project(mc, full_project_name)

    # deprecated minio driver and settings still work
    config.update(
        {
            "MERGIN__USERNAME": API_USER,
            "MERGIN__PASSWORD": USER_PWD,
            "MERGIN__URL": SERVER_URL,
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "OPERATION_MODE": "copy",
            "REFERENCES": [
                {
                    "file": None,
                    "table": None,
                    "local_path_column": None,
                    "driver_path_column": None,
                }
            ],
            **{f"S3__{key.upper()}": "" for key in S3_SETTINGS},
            "DRIVER": "minio",
            "MINIO__ENDPOINT": S3_ENDPOINT,
            "MINIO__ACCESS_KEY": S3_ACCESS_KEY,
            "MINIO__SECRET_KEY": S3_SECRET_KEY,
            "MINIO__BUCKET": "test1",
            "MINIO__BUCKET_SUBPATH": "subPath",
        }
    )

    main()
    # check synced images
    driver = S3Driver(config)
    s3_objects = _list_s3_objects(driver, "test1")
    assert s3_objects["subPath/img1.png"] == "image/png"
    assert s3_objects["subPath/images/img2.jpg"] == "image/jpeg"


@pytest.fixture
def isolated_aws_env(monkeypatch):
    """Ignore local AWS configuration (region, profile, credentials), like in docker container"""
    for var in ["AWS_REGION", "AWS_DEFAULT_REGION", "AWS_PROFILE"]:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)


@pytest.mark.skipif(
    not AWS_S3_BUCKET, reason="AWS S3 bucket for testing is not configured"
)
@pytest.mark.parametrize(
    "settings,base_url",
    [
        (
            {
                "DRIVER": "s3",
                "S3__BUCKET": AWS_S3_BUCKET,
                "S3__REGION": AWS_S3_REGION,
                "S3__ACCESS_KEY": AWS_ACCESS_KEY_ID,
                "S3__SECRET_KEY": AWS_SECRET_ACCESS_KEY,
                # CI user is not allowed to create buckets
                "S3__CREATE_BUCKET": False,
            },
            f"https://{AWS_S3_BUCKET}.s3.{AWS_S3_REGION}.amazonaws.com",
        ),
        # existing deployments using AWS S3 with legacy minio driver, without region bucket region is detected
        (
            {
                "DRIVER": "minio",
                "MINIO__ENDPOINT": "s3.amazonaws.com",
                "MINIO__SECURE": True,
                "MINIO__BUCKET": AWS_S3_BUCKET,
                "MINIO__ACCESS_KEY": AWS_ACCESS_KEY_ID,
                "MINIO__SECRET_KEY": AWS_SECRET_ACCESS_KEY,
            },
            f"https://s3.amazonaws.com/{AWS_S3_BUCKET}",
        ),
        (
            {
                "DRIVER": "minio",
                "MINIO__ENDPOINT": "s3.amazonaws.com",
                "MINIO__SECURE": True,
                "MINIO__REGION": AWS_S3_REGION,
                "MINIO__BUCKET": AWS_S3_BUCKET,
                "MINIO__ACCESS_KEY": AWS_ACCESS_KEY_ID,
                "MINIO__SECRET_KEY": AWS_SECRET_ACCESS_KEY,
            },
            f"https://{AWS_S3_BUCKET}.s3.{AWS_S3_REGION}.amazonaws.com",
        ),
    ],
    ids=["s3", "legacy_minio_no_region", "legacy_minio_region"],
)
def test_s3_driver_aws(isolated_aws_env, settings, base_url):
    """Test S3 driver with existing AWS S3 bucket (only upload is tested, no Mergin project is needed)

    Uploaded objects are not deleted to allow investigation, they expire with bucket lifecycle rule.
    """
    subpath = f"test-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{uuid.uuid4().hex[:8]}"
    print(f"Uploading test files to s3://{AWS_S3_BUCKET}/{subpath}/")
    config.update(settings)
    config.update({"S3__BUCKET_SUBPATH": subpath})
    resolve_s3_config(config)

    driver = S3Driver(config)
    dest = driver.upload_file(os.path.join(TEST_DATA_DIR, "img1.png"), "img1.png")
    dest_jpg = driver.upload_file(
        os.path.join(TEST_DATA_DIR, "images", "img2.jpg"), "images/img2.jpg"
    )
    assert dest == f"{base_url}/{subpath}/img1.png"
    assert dest_jpg == f"{base_url}/{subpath}/images/img2.jpg"
    head = driver.client.head_object(Bucket=AWS_S3_BUCKET, Key=f"{subpath}/img1.png")
    assert head["ContentType"] == "image/png"
    head = driver.client.head_object(
        Bucket=AWS_S3_BUCKET, Key=f"{subpath}/images/img2.jpg"
    )
    assert head["ContentType"] == "image/jpeg"


@pytest.mark.skipif(
    not AWS_S3_BUCKET, reason="AWS S3 bucket for testing is not configured"
)
def test_s3_driver_aws_missing_bucket(isolated_aws_env):
    """Missing bucket is reported when it can not be created"""
    config.update(
        {
            "DRIVER": "s3",
            "S3__BUCKET": f"{AWS_S3_BUCKET}-missing-{uuid.uuid4().hex[:8]}",
            "S3__REGION": AWS_S3_REGION,
            "S3__ACCESS_KEY": AWS_ACCESS_KEY_ID,
            "S3__SECRET_KEY": AWS_SECRET_ACCESS_KEY,
            "S3__CREATE_BUCKET": False,
        }
    )
    resolve_s3_config(config)
    with pytest.raises(DriverError):
        S3Driver(config)


def test_sync_failures(mc):
    """Test common sync failures"""
    project_name = "mediasync_fail"
    full_project_name = WORKSPACE + "/" + project_name
    work_project_dir = os.path.join(
        TMP_DIR, project_name + "_work", project_name
    )  # project checkout in working dir for mediasync
    driver_dir = os.path.join(
        TMP_DIR, project_name + "_driver"
    )  # destination dir for 'local' driver

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir), driver_dir])
    prepare_mergin_project(mc, full_project_name)

    config.update(
        {
            "ALLOWED_EXTENSIONS": ["png", "jpg"],
            "MERGIN__USERNAME": API_USER,
            "MERGIN__PASSWORD": USER_PWD,
            "MERGIN__URL": SERVER_URL,
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "DRIVER": "local",
            "LOCAL__DEST": driver_dir,
            "OPERATION_MODE": "copy",
            # sparse checkout filter is fixed at download time, so survey.gpkg must be referenced
            # before mc_download() below, otherwise it is not downloaded for the reference tests
            "REFERENCES": [
                {
                    "file": "survey.gpkg",
                    "table": "notes",
                    "local_path_column": "photo",
                    "driver_path_column": "ext_url",
                }
            ],
        }
    )
    driver = LocalDriver(config)
    files_to_sync = mc_download(mc)
    # "remove" .mergin hidden dir to mimic broken working directory
    os.rename(
        os.path.join(work_project_dir, ".mergin"),
        os.path.join(work_project_dir, ".hidden"),
    )

    with pytest.raises(MediaSyncError) as exc:
        media_sync_push(mc, driver, files_to_sync)
    assert (
        "The project working directory does not seem to contain Mergin project"
        in exc.value.args[0]
    )
    os.rename(
        os.path.join(work_project_dir, ".hidden"),
        os.path.join(work_project_dir, ".mergin"),
    )

    # "remove" working project
    os.rename(work_project_dir, work_project_dir + "_renamed")
    with pytest.raises(MediaSyncError) as exc:
        media_sync_push(mc, driver, files_to_sync)
    assert "The project working directory does not exist" in exc.value.args[0]
    os.rename(work_project_dir + "_renamed", work_project_dir)

    # incorrect gpkg details for reference table
    config.update(
        {
            "REFERENCES": [
                {
                    "file": "survey.gpkg",
                    "table": "notes_error",
                    "local_path_column": "photo",
                    "driver_path_column": "ext_url",
                }
            ],
        }
    )
    with pytest.raises(MediaSyncError) as exc:
        media_sync_push(mc, driver, files_to_sync)
    assert "SQLITE error" in exc.value.args[0]

    # reference file not in project -> fail before media files are removed in move mode
    config.update(
        {
            "OPERATION_MODE": "move",
            "REFERENCES": [
                {
                    "file": "missing.gpkg",
                    "table": "notes",
                    "local_path_column": "photo",
                    "driver_path_column": "ext_url",
                }
            ],
        }
    )
    with pytest.raises(MediaSyncError) as exc:
        media_sync_push(mc, driver, files_to_sync)
    assert "Reference file not found in project" in exc.value.args[0]
    assert not os.path.exists(os.path.join(work_project_dir, "missing.gpkg"))
    assert os.path.exists(os.path.join(work_project_dir, "img1.png"))

    config.update(
        {
            "OPERATION_MODE": "copy",
            "REFERENCES": [
                {
                    "file": "survey.gpkg",
                    "table": "notes",
                    "local_path_column": "photo",
                    "driver_path_column": "ext_url",
                }
            ],
        }
    )

    # introduce some unknown local file (files outside of sparse checkout filter are ignored)
    shutil.copyfile(
        os.path.join(work_project_dir, "img1.png"),
        os.path.join(work_project_dir, "new.png"),
    )
    with pytest.raises(MediaSyncError) as exc:
        media_sync_push(mc, driver, files_to_sync)
    assert "There are changes to be added - it should never happen" in exc.value.args[0]
    os.remove(os.path.join(work_project_dir, "new.png"))

    # remove local file which should have been synced -> just skipped
    os.remove(os.path.join(work_project_dir, "img1.png"))
    shutil.rmtree(driver_dir)
    media_sync_push(mc, driver, files_to_sync)
    # check synced images
    assert not os.path.exists(os.path.join(driver_dir, "img1.png"))
    assert os.path.exists(os.path.join(driver_dir, "images", "img2.jpg"))


def test_multiple_tables(mc):
    project_name = "mediasync_test_multiple"
    full_project_name = WORKSPACE + "/" + project_name
    work_project_dir = os.path.join(
        TMP_DIR, project_name + "_work", project_name
    )  # project checkout in working dir for mediasync
    driver_dir = os.path.join(
        TMP_DIR, project_name + "_driver"
    )  # destination dir for 'local' driver

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir), driver_dir])
    prepare_mergin_project(mc, full_project_name)

    # patch config to fit testing purposes
    config.update(
        {
            "ALLOWED_EXTENSIONS": ["png"],
            "MERGIN__USERNAME": API_USER,
            "MERGIN__PASSWORD": USER_PWD,
            "MERGIN__URL": SERVER_URL,
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "DRIVER": "local",
            "LOCAL__DEST": driver_dir,
            "OPERATION_MODE": "copy",
            "REFERENCES": [
                {
                    "file": "survey.gpkg",
                    "table": "notes",
                    "local_path_column": "photo",
                    "driver_path_column": "ext_url",
                },
                {
                    "file": "survey.gpkg",
                    "table": "photos",
                    "local_path_column": "123_photo",
                    "driver_path_column": "ext_url",
                },
            ],
        }
    )

    main()
    # check synced images
    assert os.path.exists(os.path.join(driver_dir, "img1.png"))

    # check references have been changed and pushed
    project_info = mc.project_info(full_project_name)
    assert project_info["version"] == "v2"

    copied_file = os.path.join(driver_dir, "img1.png")
    # check that both tables were updated
    gpkg_conn = sqlite3.connect(
        os.path.join(work_project_dir, config.references[0].file)
    )
    gpkg_cur = gpkg_conn.cursor()
    sql = f"SELECT count(*) FROM {config.references[0].table} WHERE {config.references[0].driver_path_column}='{copied_file}'"
    gpkg_cur.execute(sql)
    assert gpkg_cur.fetchone()[0] == 1
    # check that both tables were updated
    gpkg_conn = sqlite3.connect(
        os.path.join(work_project_dir, config.references[1].file)
    )
    gpkg_cur = gpkg_conn.cursor()
    sql = f"SELECT count(*) FROM {config.references[1].table} WHERE {config.references[1].driver_path_column}='{copied_file}'"
    gpkg_cur.execute(sql)
    assert gpkg_cur.fetchone()[0] == 1


@pytest.mark.parametrize(
    "project_name,config_update",
    [
        (
            "mediasync_test_without_references",
            {},
        ),
        (
            "mediasync_test_with_references_none",
            {"REFERENCES": None},
        ),
        (
            "mediasync_test_with_references_empty_list",
            {"REFERENCES": []},
        ),
    ],
)
def test_sync_without_references(mc, project_name: str, config_update: dict):
    """
    Test media sync running sync without references. It should not fail and just copy files.
    The test just checks that main() runs without errors.
    """
    full_project_name = WORKSPACE + "/" + project_name
    work_project_dir = os.path.join(
        TMP_DIR, project_name + "_work", project_name
    )  # project checkout in working dir for mediasync
    driver_dir = os.path.join(
        TMP_DIR, project_name + "_driver"
    )  # destination dir for 'local' driver

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir), driver_dir])
    prepare_mergin_project(mc, full_project_name)

    config.update(
        {
            "ALLOWED_EXTENSIONS": ["png", "jpg"],
            "MERGIN__USERNAME": API_USER,
            "MERGIN__PASSWORD": USER_PWD,
            "MERGIN__URL": SERVER_URL,
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "DRIVER": "local",
            "LOCAL__DEST": driver_dir,
            "OPERATION_MODE": "copy",
            "BASE_PATH": None,
        }
    )
    config.update(config_update)

    main()

    assert os.path.exists(os.path.join(driver_dir, "img1.png"))
    assert os.path.exists(os.path.join(driver_dir, "images", "img2.jpg"))
    # geopackage is not needed without references so it is not downloaded nor changed
    assert not os.path.exists(os.path.join(work_project_dir, "survey.gpkg"))
    assert mc.project_info(full_project_name)["version"] == "v1"


@pytest.mark.skipif(
    not (
        GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE
        and os.path.exists(GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE)
    ),
    reason="Google Drive service account for testing is not configured",
)
def test_google_drive_backend(mc):
    """Test media sync connected to google drive backend"""
    project_name = "mediasync_test_googledrive"
    full_project_name = WORKSPACE + "/" + project_name
    work_project_dir = os.path.join(TMP_DIR, project_name + "_work", project_name)

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir)])
    prepare_mergin_project(mc, full_project_name)

    # invalid config
    config.update(
        {
            "MERGIN__USERNAME": API_USER,
            "MERGIN__PASSWORD": USER_PWD,
            "MERGIN__URL": SERVER_URL,
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "OPERATION_MODE": "copy",
            "REFERENCES": [
                {
                    "file": None,
                    "table": None,
                    "local_path_column": None,
                    "driver_path_column": None,
                }
            ],
            "DRIVER": "google_drive",
            "GOOGLE_DRIVE__FOLDER": GOOGLE_DRIVE_FOLDER,
            "GOOGLE_DRIVE__SHARE_WITH": "",
        }
    )

    with pytest.raises(ConfigError):
        validate_config(config)

    # patch config to fit testing purposes
    config.update(
        {
            "MERGIN__USERNAME": API_USER,
            "MERGIN__PASSWORD": USER_PWD,
            "MERGIN__URL": SERVER_URL,
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "OPERATION_MODE": "copy",
            "REFERENCES": [
                {
                    "file": None,
                    "table": None,
                    "local_path_column": None,
                    "driver_path_column": None,
                }
            ],
            "DRIVER": "google_drive",
            "GOOGLE_DRIVE__SERVICE_ACCOUNT_FILE": GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE,
            "GOOGLE_DRIVE__FOLDER": GOOGLE_DRIVE_FOLDER,
            "GOOGLE_DRIVE__SHARE_WITH": "",
        }
    )

    google_drive_delete_folder(GoogleDriveDriver(config), GOOGLE_DRIVE_FOLDER)

    main()

    google_drive_files = google_drive_list_files_in_folder(
        GoogleDriveDriver(config), GOOGLE_DRIVE_FOLDER
    )

    assert "img1.png" in google_drive_files
    assert "images/img2.jpg" in google_drive_files

    # files in mergin project still exist (copy mode)
    assert os.path.exists(os.path.join(work_project_dir, "img1.png"))
    assert os.path.exists(os.path.join(work_project_dir, "images", "img2.jpg"))


def _setup_recovery_test(mc, project_name, operation_mode):
    """Prepare project on server and config with references for tests of sync recovery"""
    full_project_name = WORKSPACE + "/" + project_name
    work_project_dir = os.path.join(TMP_DIR, project_name + "_work", project_name)
    driver_dir = os.path.join(TMP_DIR, project_name + "_driver")

    cleanup(mc, full_project_name, [os.path.dirname(work_project_dir), driver_dir])
    prepare_mergin_project(mc, full_project_name)

    config.update(
        {
            "MERGIN__PROJECT_NAME": full_project_name,
            "WORKING_DIR": os.path.dirname(work_project_dir),
            "DRIVER": "local",
            "LOCAL__DEST": driver_dir,
            "OPERATION_MODE": operation_mode,
            "REFERENCES": [
                {
                    "file": "survey.gpkg",
                    "table": "notes",
                    "local_path_column": "photo",
                    "driver_path_column": "ext_url",
                }
            ],
        }
    )
    return full_project_name, work_project_dir, driver_dir


# conflicted copy of media file created by other client
SERVER_CONFLICTED_COPY = "img1 (conflicted copy, other v1).png"


def _update_survey(project_dir, sql):
    gpkg_conn = sqlite3.connect(os.path.join(project_dir, "survey.gpkg"))
    gpkg_conn.enable_load_extension(True)
    gpkg_cur = gpkg_conn.cursor()
    gpkg_cur.execute('SELECT load_extension("mod_spatialite")')
    gpkg_cur.execute(sql)
    gpkg_conn.commit()
    gpkg_conn.close()


def _add_new_photo(project_dir):
    """Add new .png file and reference it in .gpkg file"""
    shutil.copyfile(
        os.path.join(TEST_DATA_DIR, "img1.png"),
        os.path.join(project_dir, "img_new.png"),
    )
    _update_survey(
        project_dir, "update notes set photo = 'img_new.png' where name = 'test'"
    )


def _edit_synced_reference(project_dir):
    """Edit the same column of the same feature as media sync does (edit conflict)"""
    _update_survey(
        project_dir, "update notes set ext_url = 'manual_url' where name = 'img1'"
    )


def _change_schema(project_dir):
    """Change schema of .gpkg file, so that local changes can not be rebased"""
    _update_survey(project_dir, "alter table notes add column extra text")


def _add_conflicted_copy(project_dir):
    """Add conflicted copy of media file"""
    shutil.copyfile(
        os.path.join(TEST_DATA_DIR, "img1.png"),
        os.path.join(project_dir, SERVER_CONFLICTED_COPY),
    )


def _push_server_change(full_project_name, change):
    """Update project on server by other client
    :param change: function modifying files in the project directory
    """
    mc = MerginClient(SERVER_URL, login=API_USER, password=USER_PWD)
    project_dir = os.path.join(TMP_DIR, full_project_name.split("/")[-1] + "_other")
    if os.path.exists(project_dir):
        shutil.rmtree(project_dir)
    mc.download_project(full_project_name, project_dir)
    change(project_dir)
    mc.push_project(project_dir)


def _server_synced_references(mc, full_project_name, project_dir):
    """Returns number of features with references to synced files in .gpkg file on server"""
    if os.path.exists(project_dir):
        shutil.rmtree(project_dir)
    mc.download_project(full_project_name, project_dir)
    gpkg_conn = sqlite3.connect(os.path.join(project_dir, "survey.gpkg"))
    gpkg_cur = gpkg_conn.cursor()
    gpkg_cur.execute("SELECT count(*) FROM notes WHERE ext_url IS NOT NULL")
    return gpkg_cur.fetchone()[0]


@pytest.mark.parametrize("operation_mode", ["copy", "move"])
def test_recover_after_failed_push(mc, mocker, operation_mode):
    """Test that changes left by failed push are rebased on server changes and pushed in the next sync"""
    project_name = f"mediasync_recover_{operation_mode}"
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, project_name, operation_mode
    )
    driver = LocalDriver(config)

    files_to_sync = mc_download(mc)
    # push of updated references fails (e.g. network error)
    mocker.patch.object(mc, "push_project", side_effect=ClientError("Network error"))
    with pytest.raises(MediaSyncError) as exc:
        media_sync_push(mc, driver, files_to_sync)
    mocker.stopall()
    assert "Mergin client error on push" in exc.value.args[0]
    assert os.path.exists(os.path.join(driver_dir, "img1.png"))
    assert os.path.exists(os.path.join(driver_dir, "images", "img2.jpg"))
    assert mc.project_info(full_project_name)["version"] == "v1"

    # meanwhile project is updated on server by someone else
    _push_server_change(full_project_name, _add_new_photo)
    assert mc.project_info(full_project_name)["version"] == "v2"

    # next sync pushes pending changes rebased on top of server changes and syncs new files
    files_to_sync = mc_pull(mc)
    assert mc.project_info(full_project_name)["version"] == "v3"
    assert [f["path"] for f in files_to_sync] == ["img_new.png"]
    media_sync_push(mc, driver, files_to_sync)
    assert os.path.exists(os.path.join(driver_dir, "img_new.png"))

    project_info = mc.project_info(full_project_name)
    assert project_info["version"] == "v4"
    server_files = [f["path"] for f in project_info["files"]]
    if operation_mode == "move":
        assert "img1.png" not in server_files
        assert "images/img2.jpg" not in server_files
        assert "img_new.png" not in server_files
    else:
        assert "img_new.png" in server_files
    assert (
        _server_synced_references(
            mc, full_project_name, os.path.join(TMP_DIR, project_name + "_check")
        )
        == 3
    )

    # sync is not blocked afterwards
    assert mc_pull(mc) == []
    assert mc.project_info(full_project_name)["version"] == "v4"


@pytest.mark.parametrize("operation_mode", ["copy", "move"])
def test_recover_after_edit_conflict(mc, mocker, caplog, operation_mode):
    """Test that sync continues after rebase of pending changes with edit conflict (same feature edited on server)"""
    project_name = f"mediasync_recover_edit_conflict_{operation_mode}"
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, project_name, operation_mode
    )
    driver = LocalDriver(config)

    files_to_sync = mc_download(mc)
    mocker.patch.object(mc, "push_project", side_effect=ClientError("Network error"))
    with pytest.raises(MediaSyncError):
        media_sync_push(mc, driver, files_to_sync)
    mocker.stopall()

    # meanwhile the same column of the same feature is updated on server by someone else
    _push_server_change(full_project_name, _edit_synced_reference)

    # pending changes are rebased with edit conflict and pushed
    caplog.clear()
    assert mc_pull(mc) == []
    assert mc.project_info(full_project_name)["version"] == "v3"
    edit_conflicts = [
        f for f in os.listdir(work_project_dir) if "(edit conflict, " in f
    ]
    assert len(edit_conflicts) == 1
    # user is warned only in the move mode, where reference to a new file could be lost
    warned = "please check references to media files manually" in caplog.text
    caplog.clear()
    assert warned == (operation_mode == "move")

    # edit conflict file does not block next sync and the warning is not repeated
    assert mc_pull(mc) == []
    assert mc.project_info(full_project_name)["version"] == "v3"
    assert "please check references" not in caplog.text


@pytest.mark.parametrize("operation_mode", ["copy", "move"])
def test_recover_after_conflict(mc, mocker, operation_mode):
    """Test that project is downloaded and synced again when pending changes can not be rebased on server changes"""
    project_name = f"mediasync_recover_conflict_{operation_mode}"
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, project_name, operation_mode
    )
    driver = LocalDriver(config)

    files_to_sync = mc_download(mc)
    mocker.patch.object(mc, "push_project", side_effect=ClientError("Network error"))
    with pytest.raises(MediaSyncError):
        media_sync_push(mc, driver, files_to_sync)
    mocker.stopall()

    # meanwhile schema of .gpkg file is changed on server, so local changes can not be rebased
    _push_server_change(full_project_name, _change_schema)

    # project is downloaded again and all media files are synced
    files_to_sync = mc_pull(mc)
    assert sorted(f["path"] for f in files_to_sync) == ["images/img2.jpg", "img1.png"]
    assert not [f for f in os.listdir(work_project_dir) if "conflict" in f]
    assert mc.project_info(full_project_name)["version"] == "v2"
    media_sync_push(mc, driver, files_to_sync)

    project_info = mc.project_info(full_project_name)
    assert project_info["version"] == "v3"
    server_files = [f["path"] for f in project_info["files"]]
    assert ("img1.png" in server_files) == (operation_mode == "copy")
    assert (
        _server_synced_references(
            mc, full_project_name, os.path.join(TMP_DIR, project_name + "_check")
        )
        == 2
    )
    assert mc_pull(mc) == []


def test_conflict_on_push_retry(mc, mocker):
    """Test that project is downloaded and synced again when push is retried and local changes can not be rebased"""
    project_name = "mediasync_conflict_push_retry"
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, project_name, "copy"
    )
    driver = LocalDriver(config)
    mocker.patch("media_sync.SYNC_ATTEMPT_WAIT", 0)

    files_to_sync = mc_download(mc)
    # schema of .gpkg file is changed on server between pull and push of media sync
    push_project = mc.push_project

    def push_after_server_change(directory):
        if mc.push_project.call_count == 1:
            _push_server_change(full_project_name, _change_schema)
        return push_project(directory)

    mocker.patch.object(mc, "push_project", side_effect=push_after_server_change)
    media_sync_push(mc, driver, files_to_sync)

    assert not [f for f in os.listdir(work_project_dir) if "conflict" in f]
    assert mc.project_info(full_project_name)["version"] == "v3"
    assert (
        _server_synced_references(
            mc, full_project_name, os.path.join(TMP_DIR, project_name + "_check")
        )
        == 2
    )


def test_recover_after_unfinished_pull(mc):
    """Test that project is downloaded and synced again after unfinished pull, but only without manual changes"""
    project_name = "mediasync_unfinished_pull"
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, project_name, "copy"
    )
    mc_download(mc)
    # pull failed in the final stage, server version of locked file is kept in metadata dir
    unfinished_pull_dir = os.path.join(work_project_dir, ".mergin", "unfinished_pull")
    os.makedirs(unfinished_pull_dir)
    shutil.copyfile(
        os.path.join(work_project_dir, "survey.gpkg"),
        os.path.join(unfinished_pull_dir, "survey.gpkg"),
    )
    assert mc.has_unfinished_pull(work_project_dir)

    # local changes not made by media sync are not lost
    new_file = os.path.join(work_project_dir, "new.png")
    shutil.copyfile(os.path.join(work_project_dir, "img1.png"), new_file)
    with pytest.raises(MediaSyncError) as exc:
        mc_pull(mc)
    assert "There are pending changes in the local directory" in exc.value.args[0]
    assert os.path.exists(new_file)
    os.remove(new_file)

    # project is downloaded again and all media files are synced
    files_to_sync = mc_pull(mc)
    assert sorted(f["path"] for f in files_to_sync) == ["images/img2.jpg", "img1.png"]
    assert not mc.has_unfinished_pull(work_project_dir)
    assert mc_pull(mc) == []


def test_sync_conflicted_copy_from_server(mc):
    """Test that conflicted copy of media file pushed to server by other client is synced as any other file"""
    project_name = "mediasync_server_conflicted_copy"
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, project_name, "copy"
    )
    driver = LocalDriver(config)

    media_sync_push(mc, driver, mc_download(mc))
    assert mc.project_info(full_project_name)["version"] == "v2"

    _push_server_change(full_project_name, _add_conflicted_copy)
    files_to_sync = mc_pull(mc)
    assert [f["path"] for f in files_to_sync] == [SERVER_CONFLICTED_COPY]
    media_sync_push(mc, driver, files_to_sync)
    assert os.path.exists(os.path.join(driver_dir, SERVER_CONFLICTED_COPY))

    # tracked conflicted copy does not block next sync
    assert mc_pull(mc) == []
    assert mc.project_info(full_project_name)["version"] == "v3"


def test_push_retried_after_server_change(mc, mocker):
    """Test that push rejected because of newer version on server is retried after pull of server changes"""
    project_name = "mediasync_push_retry"
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, project_name, "copy"
    )
    driver = LocalDriver(config)
    mocker.patch("media_sync.SYNC_ATTEMPT_WAIT", 0)

    files_to_sync = mc_download(mc)
    # project is updated on server by someone else between pull and push of media sync
    push_project = mc.push_project

    def push_after_server_change(directory):
        if mc.push_project.call_count == 1:
            _push_server_change(full_project_name, _add_new_photo)
        return push_project(directory)

    mocker.patch.object(mc, "push_project", side_effect=push_after_server_change)
    media_sync_push(mc, driver, files_to_sync)

    # first push is rejected, after pull the new file is synced too
    assert os.path.exists(os.path.join(driver_dir, "img_new.png"))
    assert mc.project_info(full_project_name)["version"] == "v4"
    assert (
        _server_synced_references(
            mc, full_project_name, os.path.join(TMP_DIR, project_name + "_check")
        )
        == 3
    )


def test_sync_not_recovered(mc):
    """Test that sync is not resumed when there are local changes not made by media sync"""
    project_name = "mediasync_not_recovered"
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, project_name, "copy"
    )
    mc_download(mc)

    # unknown local file
    new_file = os.path.join(work_project_dir, "new.png")
    shutil.copyfile(os.path.join(work_project_dir, "img1.png"), new_file)
    with pytest.raises(MediaSyncError) as exc:
        mc_pull(mc)
    assert "There are pending changes in the local directory" in exc.value.args[0]
    os.remove(new_file)

    # media files are not removed in the copy mode
    os.rename(
        os.path.join(work_project_dir, "img1.png"),
        os.path.join(TMP_DIR, project_name + "_img1.png"),
    )
    with pytest.raises(MediaSyncError) as exc:
        mc_pull(mc)
    assert "There are pending changes in the local directory" in exc.value.args[0]
    os.rename(
        os.path.join(TMP_DIR, project_name + "_img1.png"),
        os.path.join(work_project_dir, "img1.png"),
    )

    assert mc_pull(mc) == []
    assert mc.project_info(full_project_name)["version"] == "v1"


def _synced_notes(project_dir):
    """Returns features ordered by their id as list of (name, photo, ext_url)"""
    gpkg_conn = sqlite3.connect(os.path.join(project_dir, "survey.gpkg"))
    notes = gpkg_conn.execute(
        "SELECT name, photo, ext_url FROM notes ORDER BY fid"
    ).fetchall()
    gpkg_conn.close()
    return notes


def _add_notes(*notes):
    """Returns change adding features with given (name, photo, ext_url)"""

    def change(project_dir):
        for note in notes:
            values = ", ".join("NULL" if v is None else f"'{v}'" for v in note)
            _update_survey(
                project_dir,
                f"insert into notes (name, photo, ext_url) values ({values})",
            )

    return change


@pytest.mark.parametrize("operation_mode", ["copy", "move"])
@pytest.mark.parametrize("list_stored", [True, False], ids=["list", "no-list"])
def test_references_added_after_sync(mc, operation_mode, list_stored):
    """Features added after the sync of a file they reference (e.g. copies of a feature) get its link too"""
    project_name = f"mediasync_late_{operation_mode}_{list_stored}"
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, project_name, operation_mode
    )
    driver = LocalDriver(config)
    media_sync_push(mc, driver, mc_download(mc))
    synced_notes = _synced_notes(work_project_dir)
    link = os.path.join(driver_dir, "img1.png")
    assert link in [note[2] for note in synced_notes]
    if not list_stored:
        # files were synced by version which did not store the list
        SyncedFiles.from_config().path.unlink()

    late_notes = [
        ("copy", "img1.png", None),
        ("another copy", "img1.png", ""),
        ("own link", "img1.png", "manual_url"),
        ("not sent yet", "missing.png", None),
        ("no photo", None, None),
        ("empty", "", ""),
    ]
    if not list_stored:
        # the right link would not be known, see test_links_of_other_features
        late_notes.remove(("own link", "img1.png", "manual_url"))
    _push_server_change(full_project_name, _add_notes(*late_notes))
    version = int(mc.project_info(full_project_name)["version"][1:])

    # there is no new file to sync
    files_to_sync = mc_pull(mc)
    assert files_to_sync == []
    media_sync_push(mc, driver, files_to_sync)

    if operation_mode == "copy":
        # the link is known from the other feature even without the list
        expected = [("copy", "img1.png", link), ("another copy", "img1.png", link)]
        expected += late_notes[2:]
    elif list_stored:
        expected = [("copy", None, link), ("another copy", None, link)]
        expected += [("own link", None, link)] + late_notes[3:]
    else:
        expected = late_notes
    updated = expected != late_notes
    version += updated
    check_dir = os.path.join(TMP_DIR, project_name + "_check")
    _server_synced_references(mc, full_project_name, check_dir)
    assert _synced_notes(check_dir) == synced_notes + expected
    assert mc.project_info(full_project_name)["version"] == f"v{version}"

    # nothing is left for the next sync
    media_sync_push(mc, driver, mc_pull(mc))
    assert mc.project_info(full_project_name)["version"] == f"v{version}"


def test_file_added_again_after_move(mc, mocker):
    """New file with the same path as a file moved before is not mistaken for it"""
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, "mediasync_late_again", "move"
    )
    driver = LocalDriver(config)
    media_sync_push(mc, driver, mc_download(mc))
    synced_notes = _synced_notes(work_project_dir)

    def add_photo(project_dir):
        shutil.copyfile(
            os.path.join(TEST_DATA_DIR, "images", "img2.jpg"),
            os.path.join(project_dir, "img1.png"),
        )
        _add_notes(("new", "img1.png", None))(project_dir)

    _push_server_change(full_project_name, add_photo)
    files_to_sync = mc_pull(mc)
    assert [f["path"] for f in files_to_sync] == ["img1.png"]
    mocker.patch.object(driver, "upload_file", side_effect=DriverError("disk is full"))
    media_sync_push(mc, driver, files_to_sync)
    mocker.stopall()
    # the reference waits for the file
    assert _synced_notes(work_project_dir) == synced_notes + [("new", "img1.png", None)]

    media_sync_push(mc, driver, files_to_sync)
    link = os.path.join(driver_dir, "img1.png")
    assert _synced_notes(work_project_dir) == synced_notes + [("new", None, link)]


def test_references_wait_for_replaced_file(mc, mocker):
    """New features do not get the link of an older file with the same path while the new one fails to sync"""
    full_project_name, work_project_dir, driver_dir = _setup_recovery_test(
        mc, "mediasync_late_replaced", "copy"
    )
    driver = LocalDriver(config)
    media_sync_push(mc, driver, mc_download(mc))
    synced_notes = _synced_notes(work_project_dir)

    def replace_photo(project_dir):
        shutil.copyfile(
            os.path.join(TEST_DATA_DIR, "images", "img2.jpg"),
            os.path.join(project_dir, "img1.png"),
        )
        _add_notes(("new", "img1.png", None))(project_dir)

    _push_server_change(full_project_name, replace_photo)
    files_to_sync = mc_pull(mc)
    assert [f["path"] for f in files_to_sync] == ["img1.png"]
    mocker.patch.object(driver, "upload_file", side_effect=DriverError("disk is full"))
    media_sync_push(mc, driver, files_to_sync)
    mocker.stopall()
    waiting = synced_notes + [("new", "img1.png", None)]
    assert _synced_notes(work_project_dir) == waiting
    # neither with the next sync
    media_sync_push(mc, driver, mc_pull(mc))
    assert _synced_notes(work_project_dir) == waiting

    media_sync_push(mc, driver, files_to_sync)
    link = os.path.join(driver_dir, "img1.png")
    assert _synced_notes(work_project_dir) == synced_notes + [("new", "img1.png", link)]


@pytest.fixture
def late_tables(tmp_path):
    """Returns function which creates tables with (photo, link) and finds files whose links are missing in them"""

    def find(synced_files, *tables):
        project_path = tmp_path / "survey"
        project_path.mkdir(exist_ok=True)
        with contextlib.closing(sqlite3.connect(project_path / "s.gpkg")) as conn:
            for number, rows in enumerate(tables):
                conn.execute(f"DROP TABLE IF EXISTS t{number}")
                conn.execute(f"CREATE TABLE t{number} (photo TEXT, link TEXT)")
                conn.executemany(f"INSERT INTO t{number} VALUES (?, ?)", rows)
            conn.commit()
        config.update(
            {
                "MERGIN__PROJECT_NAME": "workspace/survey",
                "WORKING_DIR": str(tmp_path),
                "OPERATION_MODE": "copy",
                "REFERENCES": [
                    {
                        "file": "s.gpkg",
                        "table": f"t{number}",
                        "local_path_column": "photo",
                        "driver_path_column": "link",
                    }
                    for number in range(len(tables))
                ],
            }
        )
        return _find_late_references(synced_files)

    return find


def test_links_of_other_features(late_tables):
    """Link of another feature is used only if there is no doubt about it"""
    late = ("a.jpg", None)
    linked = ("a.jpg", "https://drive/a.jpg")
    by_hand = ("a.jpg", "https://example.com/mine")
    found = {"a.jpg": "https://drive/a.jpg"}
    assert late_tables({}, [linked, late, ("b.jpg", "")]) == found
    # the order of features and tables does not matter
    assert late_tables({}, [by_hand, linked, late]) == {}
    assert late_tables({}, [linked, by_hand, late]) == {}
    assert late_tables({}, [linked, late], [by_hand, late]) == {}
    assert late_tables({}, [by_hand, late], [linked, late]) == {}
    assert late_tables({}, [linked], [late]) == found
    # what media sync did itself is always known
    assert late_tables(found, [by_hand, late], [("a.jpg", "other"), late]) == found
    # the file has been replaced and the new one is not synced yet
    assert late_tables({"a.jpg": None}, [linked, late]) == {}


def test_many_features_with_one_file(late_tables):
    """Time needed grows with number of features, not with its square"""
    link = "https://drive/a.jpg"
    rows = [("a.jpg", link)] * 20000 + [("a.jpg", None)] * 20000
    start = time.monotonic()
    assert late_tables({}, rows) == {"a.jpg": link}
    assert time.monotonic() - start < 5


def test_synced_files(tmp_path, caplog):
    """List of synced files is kept per project and problems with it do not stop the sync"""
    synced_files = SyncedFiles(str(tmp_path), "https://server", "workspace/survey")
    assert synced_files.load() == {}
    synced_files.add({})
    assert not synced_files.path.exists()
    synced_files.add({"a.jpg": "link a", "photos/é.jpg": "link b"})
    synced_files.add({"a.jpg": "new link a"})
    expected = {"a.jpg": "new link a", "photos/é.jpg": "link b"}
    assert synced_files.load() == expected
    assert os.listdir(tmp_path) == [".survey_synced_files.json"]

    # the same directory is used for projects with the same name in other workspaces
    assert SyncedFiles(str(tmp_path), "https://server", "other/survey").load() == {}
    assert SyncedFiles(str(tmp_path), "https://other", "workspace/survey").load() == {}
    assert not caplog.records

    synced_files.path.write_text('{"url": ')
    assert synced_files.load() == {}
    assert "Unable to read list of synced files" in caplog.text
    synced_files.add({"a.jpg": "link a"})
    assert synced_files.load() == {"a.jpg": "link a"}

    SyncedFiles(str(tmp_path / "missing"), "https://server", "w/survey").add({"a": "b"})
    assert "Unable to store list of synced files" in caplog.text
