"""
Mergin Media Sync - a tool to sync media files from Mergin projects to other storage backends

Copyright (C) 2021 Lutra Consulting

License: MIT

Tests of SharePoint driver without SharePoint, a small server gives the answers (see fake_graph.py)
"""

import os

import pytest
import requests

import drivers
from config import config
from drivers import DriverError, SharePointDriver, create_driver

from .conftest import TEST_DATA_DIR

IMG = os.path.join(TEST_DATA_DIR, "img1.png")
SITE_URL = "https://contoso.sharepoint.com/sites/Field%20Surveys"


@pytest.fixture
def waits(mocker):
    """Waiting is recorded instead of done"""
    return mocker.patch.object(drivers.time, "sleep")


@pytest.fixture
def driver(fake_graph):
    config.update({"DRIVER": "sharepoint", **fake_graph.settings()})
    return create_driver(config)


def _content(path=IMG):
    with open(path, "rb") as f:
        return f.read()


def test_upload(driver, fake_graph):
    """File gets to the default library of the site, folders are created, link leads to the site"""
    assert isinstance(driver, SharePointDriver)
    url = driver.upload_file(IMG, "images/north/img1.png")
    assert url == f"{SITE_URL}/Shared%20Documents/images/north/img1.png"
    assert fake_graph.libraries["Documents"] == {"images/north/img1.png": _content()}
    assert fake_graph.types["images/north/img1.png"] == "image/png"

    # the same file again: it is replaced, link stays, folders are not asked for again
    fake_graph.requests.clear()
    img2 = os.path.join(TEST_DATA_DIR, "images", "img2.jpg")
    assert driver.upload_file(img2, "images/north/img1.png") == url
    assert fake_graph.libraries["Documents"]["images/north/img1.png"] == _content(img2)
    assert len(fake_graph.requests) == 1


def test_library_and_folder(fake_graph):
    """Library is found by its name (also on the next page), folder may be there already"""
    fake_graph.folders["Photos"].add("2026")
    config.update(
        {
            "DRIVER": "sharepoint",
            **fake_graph.settings(),
            "SHAREPOINT__LIBRARY": "photos",
            # it is a number when it is set with environment variable
            "SHAREPOINT__FOLDER": 2026,
        }
    )
    url = create_driver(config).upload_file(IMG, "img1.png")
    assert url == f"{SITE_URL}/Photos/2026/img1.png"
    assert list(fake_graph.libraries["Photos"]) == ["2026/img1.png"]

    config.update({"SHAREPOINT__LIBRARY": "Pictures"})
    with pytest.raises(
        DriverError, match="no document library 'Pictures'.*: Documents, Photos"
    ):
        create_driver(config)


@pytest.mark.parametrize(
    "name", ["Trou d'homme é #4.png", "50% + 1 & more.png", "a/b c/ž (2)=[x],;@$.png"]
)
def test_special_characters(driver, fake_graph, name):
    url = driver.upload_file(IMG, name)
    assert list(fake_graph.libraries["Documents"]) == [name]
    assert "#" not in url and " " not in url


def test_upper_and_lower_case(driver, fake_graph):
    """SharePoint does not distinguish them: one file must not replace another, in the move mode it is the only copy"""
    img2 = os.path.join(TEST_DATA_DIR, "images", "img2.jpg")
    driver.upload_file(IMG, "photos/Tree.png")
    for path in ("photos/tree.png", "photos/Tree.PNG", "Photos/Tree.png"):
        with pytest.raises(DriverError, match="would replace photos/Tree.png"):
            driver.upload_file(img2, path)

    # also when the first one was uploaded some time ago
    driver = create_driver(config)
    with pytest.raises(DriverError, match="would replace photos/Tree.png"):
        driver.upload_file(img2, "photos/tree.png")
    assert fake_graph.libraries["Documents"] == {"photos/Tree.png": _content()}

    # the same file can be replaced, others in a folder with a different case are fine
    driver.upload_file(img2, "photos/Tree.png")
    driver.upload_file(IMG, "Photos/bush.png")
    assert fake_graph.libraries["Documents"] == {
        "photos/Tree.png": _content(img2),
        "photos/bush.png": _content(),
    }


def test_large_file(driver, fake_graph, mocker):
    mocker.patch.object(SharePointDriver, "MAX_SIZE", os.path.getsize(IMG))
    driver.upload_file(IMG, "img1.png")
    mocker.patch.object(SharePointDriver, "MAX_SIZE", os.path.getsize(IMG) - 1)
    with pytest.raises(DriverError, match="is over 250 MB"):
        driver.upload_file(IMG, "img2.png")
    assert list(fake_graph.libraries["Documents"]) == ["img1.png"]


def test_deleted_folder(driver, fake_graph):
    """Folder deleted on the site is created again with the next attempt"""
    driver.upload_file(IMG, "images/img1.png")
    fake_graph.folders["Documents"].clear()
    with pytest.raises(DriverError, match="404 itemNotFound"):
        driver.upload_file(IMG, "images/img2.png")
    driver.upload_file(IMG, "images/img2.png")
    assert "images/img2.png" in fake_graph.libraries["Documents"]


def test_waiting(driver, fake_graph, waits):
    """The driver waits as long as the service asks for, but not forever"""
    fake_graph.failures += [
        ("/content", 429, {"Retry-After": "17"}),
        ("/content", 503, {}),
        ("/content", 429, {"Retry-After": "86400"}),
    ]
    driver.upload_file(IMG, "img1.png")
    assert [call.args[0] for call in waits.call_args_list] == [17, 4, 300]
    assert "img1.png" in fake_graph.libraries["Documents"]

    fake_graph.failures += [("/content", 429, {})] * SharePointDriver.MAX_ATTEMPTS
    with pytest.raises(DriverError, match="429 fails: on purpose"):
        driver.upload_file(IMG, "img2.png")


def test_token(driver, fake_graph, mocker):
    """Token is used until it is about to expire or it is refused"""

    def sign_ins():
        return sum("oauth2" in request for request in fake_graph.requests)

    driver.upload_file(IMG, "img1.png")
    assert sign_ins() == 1
    fake_graph.tokens = ["revoked"]
    driver.upload_file(IMG, "img1.png")
    assert sign_ins() == 2
    now = drivers.time.monotonic()
    mocker.patch.object(drivers.time, "monotonic", return_value=now + 3500)
    driver.upload_file(IMG, "img1.png")
    assert sign_ins() == 3


@pytest.mark.parametrize(
    "setting, value, message",
    [
        ("CLIENT_SECRET", "wrong", "401 invalid_client: AADSTS7000215"),
        ("SITE_URL", "https://contoso.sharepoint.com/sites/None", "404 itemNotFound"),
    ],
)
def test_wrong_settings(fake_graph, setting, value, message):
    config.update({**fake_graph.settings(), f"SHAREPOINT__{setting}": value})
    with pytest.raises(DriverError, match=message) as e:
        SharePointDriver(config)
    assert "wrong" not in str(e.value)


def test_errors(driver, fake_graph, mocker, waits):
    """Every reason a file can't be uploaded is a DriverError, so that the other files are still synced"""
    with pytest.raises(DriverError, match="The provided name is not valid"):
        driver.upload_file(IMG, "what?.png")
    with pytest.raises(DriverError):
        driver.upload_file(IMG + ".missing", "img1.png")
    # an answer which is not from Graph, e.g. from a proxy
    response = requests.Response()
    response.status_code, response.reason = 403, "Forbidden"
    response._content = b"<html>Blocked</html>"
    mocker.patch.object(driver._session, "request", return_value=response)
    with pytest.raises(DriverError, match="403 Forbidden"):
        driver.upload_file(IMG, "img1.png")
    mocker.patch.object(
        driver._session, "request", side_effect=requests.ConnectionError("no network")
    )
    with pytest.raises(DriverError, match="no network"):
        driver.upload_file(IMG, "img1.png")
    assert waits.call_count == SharePointDriver.MAX_ATTEMPTS - 1
