import json
from unittest.mock import patch

import pytest

import report_upload


def response_payload(**changes):
    payload = {
        "latest_version": "2.6.0",
        "download_page": "https://llmpk.shuzhipic.top",
        "message": "修复成绩展示，建议更新。",
    }
    payload.update(changes)
    return payload


@pytest.mark.parametrize(("latest", "current", "expected"), [
    ("2.5.1", "2.5.0", True),
    ("2.10.0", "2.9.9", True),
    ("3.0.0", "2.5.0", True),
    ("4", "3.9.9", True),
    ("2.5.0", "2.5.0", False),
    ("2.5.0", "2.5", False),
    ("2.5", "2.5.0.0", False),
    ("2.4.9", "2.5.0", False),
])
def test_numeric_version_comparison(latest, current, expected):
    assert report_upload.is_newer_version(latest, current) is expected


@pytest.mark.parametrize("version", ["", "v2.5.0", "2..5", "2.5-beta", "2.5.", 2.5, None])
def test_version_rejects_non_numeric_segments(version):
    with pytest.raises(ValueError):
        report_upload.numeric_version(version)


def test_update_response_validation_and_fixed_download_page():
    update = report_upload.validate_update_response(response_payload(
        latest_version=" 2.6.0 ",
        download_page="https://example.invalid/download?from=server",
        message="  更新说明  ",
    ))
    assert update == {
        "latest_version": "2.6.0",
        "download_page": "https://llmpk.shuzhipic.top",
        "message": "更新说明",
    }


@pytest.mark.parametrize("payload", [
    None,
    [],
    {},
    response_payload(latest_version="v2.6.0"),
    response_payload(latest_version=""),
    response_payload(download_page=""),
    response_payload(download_page=None),
    response_payload(message="  "),
    response_payload(message=123),
])
def test_invalid_update_response_is_rejected(payload):
    with pytest.raises(ValueError):
        report_upload.validate_update_response(payload)


def test_only_newer_valid_response_produces_update():
    assert report_upload.newer_update(response_payload(), "2.5.0") is not None
    assert report_upload.newer_update(response_payload(latest_version="2.5.0"), "2.5.0") is None
    assert report_upload.newer_update(response_payload(latest_version="2.4.9"), "2.5.0") is None


def test_fetch_update_sends_only_get_without_request_body():
    endpoint = report_upload.DEFAULTS["update_endpoint"]
    seen = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return json.dumps(response_payload()).encode("utf-8")

    def fake_urlopen(request, timeout):
        seen["method"] = request.get_method()
        seen["url"] = request.full_url
        seen["body"] = request.data
        seen["timeout"] = timeout
        return Response()

    with patch("report_upload.urllib.request.urlopen", fake_urlopen):
        update = report_upload.fetch_update(endpoint, "2.5.0")

    assert update is not None
    assert seen == {"method": "GET", "url": endpoint, "body": None, "timeout": 5}
