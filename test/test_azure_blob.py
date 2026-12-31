"""
Mergin Media Sync - a tool to sync media files from Mergin projects to other storage backends

Copyright (C) 2021 Lutra Consulting

License: MIT

Tests of Azure Blob Storage driver, no Mergin project is needed. They run with Azurite, the free emulator
from Microsoft (see docs/development.md), or with a real storage account.
"""

import base64
import os
import urllib.error
import urllib.request
import uuid

import pytest

from config import config, validate_config
from drivers import AzureBlobDriver, DriverError

from .conftest import (
    TEST_DATA_DIR,
    AZURE_STORAGE_CONFIGURED,
    AZURE_STORAGE_ENDPOINT,
    AZURE_STORAGE_ACCOUNT_NAME,
    AZURE_STORAGE_ACCOUNT_KEY,
)

pytestmark = pytest.mark.skipif(
    not AZURE_STORAGE_CONFIGURED,
    reason="Azure Blob Storage for testing is not configured",
)

IMG = os.path.join(TEST_DATA_DIR, "img1.png")
IMG_JPG = os.path.join(TEST_DATA_DIR, "images", "img2.jpg")


@pytest.fixture
def container():
    """Name of a container, which is deleted at the end if the test created it"""
    name = f"media-sync-test-{uuid.uuid4().hex[:8]}"
    yield name
    client = _driver(name).client
    client.delete_container()


def _driver(container, **settings):
    config.update(
        {
            "MERGIN__USERNAME": "user",
            "MERGIN__PASSWORD": "password",
            "MERGIN__PROJECT_NAME": "test/project",
            "DRIVER": "azure",
            "AZURE_BLOB__ENDPOINT": AZURE_STORAGE_ENDPOINT,
            "AZURE_BLOB__ACCOUNT_NAME": AZURE_STORAGE_ACCOUNT_NAME,
            "AZURE_BLOB__ACCOUNT_KEY": AZURE_STORAGE_ACCOUNT_KEY,
            "AZURE_BLOB__CONTAINER": container,
            "AZURE_BLOB__CREATE_CONTAINER": "",
            **{f"AZURE_BLOB__{key.upper()}": value for key, value in settings.items()},
        }
    )
    validate_config(config)
    return AzureBlobDriver(config)


def test_upload(container):
    """Files are stored with their path and content type in a container created on the first start"""
    driver = _driver(container)
    url = driver.upload_file(IMG_JPG, "images/img2.jpg")
    assert url == f"{driver.client.url}/images/img2.jpg"

    blob = driver.client.download_blob("images/img2.jpg")
    assert blob.properties.content_settings.content_type == "image/jpeg"
    with open(IMG_JPG, "rb") as f:
        assert blob.readall() == f.read()

    # existing container is used, file with the same name is replaced
    driver = _driver(container, create_container=False)
    assert driver.upload_file(IMG, "images/img2.jpg") == url
    with open(IMG, "rb") as f:
        assert driver.client.download_blob("images/img2.jpg").readall() == f.read()


@pytest.mark.parametrize(
    "path,url_path",
    [
        ("Trou d'homme é #4.png", "Trou%20d%27homme%20%C3%A9%20%234.png"),
        ("a/100% done?.png", "a/100%25%20done%3F.png"),
    ],
)
def test_url_of_special_names(container, path, url_path):
    """URL written to references leads to the file whatever its name is"""
    driver = _driver(container)
    url = driver.upload_file(IMG, path)
    assert url == f"{driver.client.url}/{url_path}"
    assert [b.name for b in driver.client.list_blobs()] == [path]

    # files are private unless the container allows anonymous access
    with pytest.raises(urllib.error.HTTPError):
        urllib.request.urlopen(url)
    if AZURE_STORAGE_ENDPOINT:
        driver.client.set_container_access_policy(
            signed_identifiers={}, public_access="blob"
        )
        with urllib.request.urlopen(url) as response, open(IMG, "rb") as f:
            assert response.read() == f.read()
            assert response.headers["Content-Type"] == "image/png"


def test_prefix_and_public_url(container):
    driver = _driver(
        container,
        blob_path_prefix="/north/",
        public_url="https://photos.example.com/media/",
    )
    url = driver.upload_file(IMG, "my photo.png")
    assert url == "https://photos.example.com/media/north/my%20photo.png"
    assert [b.name for b in driver.client.list_blobs()] == ["north/my photo.png"]


def test_missing_container():
    """Missing container is reported when it should not be created"""
    with pytest.raises(DriverError, match="does not exist"):
        _driver(f"missing-{uuid.uuid4().hex[:8]}", create_container=False)


@pytest.mark.parametrize(
    "settings",
    [
        {"account_key": "not a key"},
        {"account_key": base64.b64encode(b"another key").decode()},
        {"container": "Not Allowed"},
    ],
)
def test_wrong_settings(settings):
    """Mistakes in settings are reported as errors of the driver"""
    with pytest.raises(DriverError, match="Azure Blob Storage driver init error"):
        _driver(**{"container": "media-sync-test", **settings})


def test_upload_failure(container):
    """Failed upload is reported, so that the other files are still synced"""
    driver = _driver(container)
    driver.client.delete_container()
    with pytest.raises(DriverError, match="Azure Blob Storage driver error"):
        driver.upload_file(IMG, "img1.png")
