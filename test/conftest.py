import os
import tempfile
import shutil

import pytest

from mergin import MerginClient, ClientError
from config import config, S3_SETTINGS

SERVER_URL = os.environ.get("TEST_MERGIN_URL")
API_USER = os.environ.get("TEST_API_USERNAME")
USER_PWD = os.environ.get("TEST_API_PASSWORD")
TMP_DIR = tempfile.gettempdir()
TEST_DATA_DIR = os.path.join(os.path.dirname(os.path.realpath(__file__)), "test_data")
WORKSPACE = os.environ.get("TEST_API_WORKSPACE")
# local S3-compatible server
S3_ENDPOINT = os.environ.get("TEST_S3_ENDPOINT")
# dummy credentials of servers started by test/s3_servers/start.sh,
# in format required by Garage: GK + 24 hex chars and 64 hex chars
S3_ACCESS_KEY = os.environ.get("TEST_S3_ACCESS_KEY", "GK" + "0" * 23 + "1")
S3_SECRET_KEY = os.environ.get("TEST_S3_SECRET_KEY", "0" * 63 + "2")
# optional, needed e.g. by Garage (see test/s3_servers/start.sh)
S3_REGION = os.environ.get("TEST_S3_REGION")
S3_CREATE_BUCKET = os.environ.get("TEST_S3_CREATE_BUCKET", "true")
# existing AWS S3 bucket, tests are skipped if not set
AWS_S3_BUCKET = os.environ.get("TEST_AWS_S3_BUCKET")
AWS_S3_REGION = os.environ.get("TEST_AWS_S3_REGION")
AWS_ACCESS_KEY_ID = os.environ.get("TEST_AWS_ACCESS_KEY_ID")
AWS_SECRET_ACCESS_KEY = os.environ.get("TEST_AWS_SECRET_ACCESS_KEY")
GOOGLE_DRIVE_FOLDER = os.environ.get("TEST_GOOGLE_DRIVE_FOLDER")
GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE = os.environ.get(
    "TEST_GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE"
)

# Azurite (emulator) or a real storage account, tests are skipped if neither is set
AZURE_STORAGE_ENDPOINT = os.environ.get("TEST_AZURE_STORAGE_ENDPOINT")
AZURE_STORAGE_CONFIGURED = bool(
    AZURE_STORAGE_ENDPOINT or os.environ.get("TEST_AZURE_STORAGE_ACCOUNT_NAME")
)
# the default is the account built in Azurite, its key is public and the same for everyone
AZURE_STORAGE_ACCOUNT_NAME = os.environ.get(
    "TEST_AZURE_STORAGE_ACCOUNT_NAME", "devstoreaccount1"
)
AZURE_STORAGE_ACCOUNT_KEY = os.environ.get(
    "TEST_AZURE_STORAGE_ACCOUNT_KEY",
    "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw==",
)


@pytest.fixture(scope="function")
def mc() -> MerginClient:
    assert SERVER_URL and API_USER and USER_PWD
    return MerginClient(SERVER_URL, login=API_USER, password=USER_PWD)


@pytest.fixture(scope="function", autouse=True)
def setup_config():
    config.update(
        {
            "ALLOWED_EXTENSIONS": ["png", "jpg"],
            "MERGIN__USERNAME": API_USER,
            "MERGIN__PASSWORD": USER_PWD,
            "MERGIN__URL": SERVER_URL,
            "MERGIN__PROJECT_NAME": "",
            "WORKING_DIR": os.path.join(TMP_DIR, "mediasync"),
            "OPERATION_MODE": "copy",
            "DRIVER": "",
            "REFERENCES": [],
            "BASE_PATH": "",
            **{f"S3__{key.upper()}": "" for key in S3_SETTINGS},
            **{f"MINIO__{key.upper()}": "" for key in S3_SETTINGS},
            "AZURE_BLOB__ACCOUNT_NAME": "",
            "AZURE_BLOB__ACCOUNT_KEY": "",
            "AZURE_BLOB__CONTAINER": "",
            "AZURE_BLOB__BLOB_PATH_PREFIX": "",
            "AZURE_BLOB__CREATE_CONTAINER": "",
            "AZURE_BLOB__PUBLIC_URL": "",
            "AZURE_BLOB__ENDPOINT": "",
            "DAEMON__MAX_FAILED_RETRIES": 10,
        }
    )


def cleanup(mc, project, dirs):
    """Cleanup leftovers from previous test if needed such as remote project and local directories"""
    try:
        print("Deleting project on Mergin server: " + project)
        mc.delete_project_now(project)
    except ClientError as e:
        print("Deleting project error: " + str(e))
    for d in dirs:
        if os.path.exists(d):
            shutil.rmtree(d)


def prepare_mergin_project(mc, project_name):
    # copy test data to some temp dir, upload to mergin server and clean up working dir
    project_dir = os.path.join(TMP_DIR, project_name + "_create")
    cleanup(mc, project_name, [project_dir])

    shutil.copytree(os.path.join(TEST_DATA_DIR), project_dir)
    mc.create_project_and_push(project_name, project_dir)
