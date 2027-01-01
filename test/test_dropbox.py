"""
Mergin Media Sync - a tool to sync media files from Mergin projects to other storage backends

Copyright (C) 2021 Lutra Consulting

License: MIT

Tests of Dropbox driver without Dropbox: answers are made up, but they are objects of Dropbox SDK.
"""

from datetime import datetime
import os

import pytest
from dropbox.exceptions import ApiError, AuthError, RateLimitError
from dropbox.files import FileMetadata, GetMetadataError, LookupError
from dropbox.sharing import (
    CreateSharedLinkWithSettingsError,
    FileLinkMetadata,
    LinkPermissions,
    ListSharedLinksResult,
    SharedLinkAlreadyExistsMetadata,
)
from requests.exceptions import ConnectionError

from config import config
from drivers import DropboxDriver, DriverError

from .conftest import TEST_DATA_DIR

IMG = os.path.join(TEST_DATA_DIR, "img1.png")
LINK = "https://www.dropbox.com/scl/fi/abc/img1.png?rlkey=xyz&dl=0"
DIRECT_LINK = "https://www.dropbox.com/scl/fi/abc/img1.png?rlkey=xyz&dl=1"


def _link(url):
    """Shared link as returned by Dropbox SDK"""
    return FileLinkMetadata(
        url=url,
        name="img1.png",
        link_permissions=LinkPermissions(
            can_revoke=True,
            visibility_policies=[],
            can_set_expiry=False,
            can_remove_expiry=False,
            allow_download=True,
            can_allow_download=True,
            can_disallow_download=False,
            allow_comments=False,
            team_restricts_comments=False,
        ),
        client_modified=datetime(2026, 12, 31),
        server_modified=datetime(2026, 12, 31),
        rev="a1c10ce0dd78",
        size=1,
    )


def _no_file():
    error = GetMetadataError.path(LookupError.not_found)
    return ApiError("request", error, None, None)


@pytest.fixture
def client(mocker):
    """Mocked Dropbox client"""
    client = mocker.MagicMock()
    client.sharing_create_shared_link_with_settings.return_value = _link(LINK)
    client.files_get_metadata.side_effect = _no_file()
    mocker.patch("drivers.dropbox.Dropbox", return_value=client)
    return client


def _driver(folder="/media/", links=True):
    reference = {
        "file": "survey.gpkg",
        "table": "notes",
        "local_path_column": "photo",
        "driver_path_column": "ext_url",
    }
    config.update(
        {
            "DRIVER": "dropbox",
            "DROPBOX__FOLDER": folder,
            "REFERENCES": [reference] if links else [],
        }
    )
    return DropboxDriver(config)


def _link_exists(existing):
    error = CreateSharedLinkWithSettingsError.shared_link_already_exists(existing)
    return ApiError("request", error, None, None)


@pytest.mark.parametrize(
    "folder,path",
    [
        ("/media/", "/media/images/img1.png"),
        ("a/b", "/a/b/images/img1.png"),
        ("", "/images/img1.png"),
        (None, "/images/img1.png"),
    ],
)
def test_upload(client, folder, path):
    assert _driver(folder).upload_file(IMG, "images/img1.png") == DIRECT_LINK
    data, dest = client.files_upload.call_args.args
    assert dest == path
    with open(IMG, "rb") as f:
        assert data == f.read()
    client.sharing_create_shared_link_with_settings.assert_called_once_with(path)


def test_upper_and_lower_case(client):
    """Dropbox does not distinguish them: one file must not replace another, in the move mode it is the only copy"""
    driver = _driver()
    driver.upload_file(IMG, "photos/Tree.png")
    for path in ("photos/tree.png", "Photos/Tree.png"):
        with pytest.raises(DriverError, match="would replace /media/photos/Tree.png"):
            driver.upload_file(IMG, path)

    # also when the first one was uploaded some time ago
    client.files_get_metadata.side_effect = None
    client.files_get_metadata.return_value = FileMetadata(name="Tree.png")
    driver = _driver()
    with pytest.raises(DriverError, match="would replace /media/photos/Tree.png"):
        driver.upload_file(IMG, "photos/tree.png")
    client.files_upload.assert_called_once()

    # the same file can be replaced
    driver.upload_file(IMG, "photos/Tree.png")
    assert client.files_upload.call_count == 2

    # nothing is uploaded if Dropbox does not tell
    error = GetMetadataError.path(LookupError.restricted_content)
    client.files_get_metadata.side_effect = ApiError("request", error, None, None)
    with pytest.raises(DriverError, match="restricted_content"):
        driver.upload_file(IMG, "photos/bush.png")
    assert client.files_upload.call_count == 2


def test_direct_link(client):
    """Links of the older format, without a parameter and with it set already"""
    for link, direct_link in [
        (
            "https://www.dropbox.com/s/a/b.png?dl=0",
            "https://www.dropbox.com/s/a/b.png?dl=1",
        ),
        ("https://www.dropbox.com/s/a/b.png", "https://www.dropbox.com/s/a/b.png?dl=1"),
        (DIRECT_LINK, DIRECT_LINK),
    ]:
        client.sharing_create_shared_link_with_settings.return_value.url = link
        assert _driver().upload_file(IMG, "img1.png") == direct_link


def test_no_links_without_references(client):
    """Anyone with a link can open the file, so no link is created if it is not needed"""
    assert _driver(links=False).upload_file(IMG, "img1.png") == "/media/img1.png"
    client.files_upload.assert_called_once()
    client.sharing_create_shared_link_with_settings.assert_not_called()


def test_existing_link(client):
    """File is uploaded again, its link is a part of the error or it has to be found"""
    create_link = client.sharing_create_shared_link_with_settings
    create_link.side_effect = _link_exists(
        SharedLinkAlreadyExistsMetadata.metadata(_link(LINK))
    )
    assert _driver().upload_file(IMG, "img1.png") == DIRECT_LINK
    client.sharing_list_shared_links.assert_not_called()

    create_link.side_effect = _link_exists(None)
    links = ListSharedLinksResult(links=[_link(LINK)], has_more=False)
    client.sharing_list_shared_links.return_value = links
    assert _driver().upload_file(IMG, "img1.png") == DIRECT_LINK
    client.sharing_list_shared_links.assert_called_once_with(
        path="/media/img1.png", direct_only=True
    )

    links.links = []
    with pytest.raises(DriverError, match="could not retrieve shared link"):
        _driver().upload_file(IMG, "img1.png")


@pytest.mark.parametrize(
    "error",
    [
        ApiError("request", "path/insufficient_space", None, None),
        RateLimitError("request", backoff=1),
        ConnectionError("no connection"),
    ],
)
def test_upload_failure(client, error):
    """Failed upload is reported, so that the other files are still synced"""
    driver = _driver()
    client.files_upload.side_effect = error
    with pytest.raises(DriverError, match="Dropbox driver error"):
        driver.upload_file(IMG, "img1.png")

    client.files_upload.side_effect = None
    client.sharing_create_shared_link_with_settings.side_effect = error
    with pytest.raises(DriverError, match="Dropbox driver error"):
        driver.upload_file(IMG, "img1.png")


def test_wrong_credentials(client):
    client.users_get_current_account.side_effect = AuthError("request", "invalid")
    with pytest.raises(DriverError, match="Dropbox driver init error"):
        _driver()
