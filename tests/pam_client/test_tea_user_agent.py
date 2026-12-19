"""Exercise Tea serialization and Bearer authentication up to the offline HTTP boundary."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from alibabacloud_tea_openapi.client import Client
from alibabacloud_tea_openapi.models import Config, OpenApiRequest
from alibabacloud_tea_openapi.utils import Utils
from darabonba.core import DaraCore
from darabonba.runtime import ExtendsParameters, RuntimeOptions

from cloud_idaas.core import HttpConfiguration
from cloud_idaas.pam_client import IDaaSPamClient


def _client(agent, token="offline-token"):
    provider = Mock()
    provider.get_bearer_token.return_value = token
    http = HttpConfiguration.from_dict({"userAgent": agent, "userAgentHostnameEnabled": False})
    return IDaaSPamClient("pam.example", "instance", provider, http_configuration=http)


def _send(client, request, runtime):
    client.do_roarequest("GetApiKey", "2022-02-25", "HTTPS", "GET", "Anonymous", "/test", "json", request, runtime)


def _agents(headers):
    return [value for key, value in headers.items() if key.lower() == "user-agent"]


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setenv("ALIBABA_CLOUD_USER_AGENT", "environment-probe")
    offline = Mock()
    offline.send.return_value = SimpleNamespace(
        status_code=200,
        reason="OK",
        headers={"Content-Type": "application/json"},
        content=b'{"credentialContent":{"apiKeyContent":{"apiKey":"fixture"}}}',
    )
    monkeypatch.setattr(DaraCore, "_get_session", Mock(return_value=offline))
    return offline


@pytest.mark.parametrize(
    "configured, explicit, extended, expected",
    [
        ("c" * 512, {}, {}, "c" * 512),
        ("c" * 513, {}, {}, None),
        ("bad\r\nconfig", {}, {}, None),
        ("configured", {"USER-AGENT": "x" * 512}, {"User-Agent": "extended"}, "x" * 512),
        ("configured", {"User-Agent": "x" * 513}, {}, "configured"),
        ("configured", {"User-Agent": "bad\r\nvalue"}, {}, "configured"),
        ("configured", {"User-Agent": "non-ASCII: 中文"}, {"USER-AGENT": "extended"}, "extended"),
        ("configured", {"User-Agent": "first", "user-agent": "last", "USER-AGENT": "bad\t"}, {}, "last"),
    ],
)
def test_pam_tea_header_selected_before_dispatch(session, monkeypatch, configured, explicit, extended, expected):
    client = _client(configured)
    request = OpenApiRequest(headers={**explicit, "Authorization": "Bearer offline-token"})
    runtime = RuntimeOptions(extends_parameters=ExtendsParameters(headers=extended.copy()))
    selected = []
    apply_headers = Utils.apply_retry_headers

    def capture(headers, *args):
        selected.append(_agents(headers))
        return apply_headers(headers, *args)

    monkeypatch.setattr(Utils, "apply_retry_headers", capture)
    _send(client._client, request, runtime)
    sent = session.send.call_args.args[0].headers
    assert selected == [_agents(sent)] and len(selected[0]) == 1
    actual = sent["User-Agent"]
    if expected is None:
        assert actual.startswith("idaas-python-pam-client-sdk/")
    else:
        assert actual == expected
    assert len(actual.encode("ascii")) <= 512 and actual.isprintable()
    assert "environment-probe" not in actual and "offline-token" not in actual
    assert sent["Authorization"] == "Bearer offline-token"
    assert request.headers == {**explicit, "Authorization": "Bearer offline-token"}
    assert runtime.extends_parameters.headers == extended


def test_pam_interleaved_tea_instances_preserve_headers_and_bearer(session, monkeypatch):
    first, second = _client("first/1", "first-token"), _client("second/1", "second-token")
    ordinary = Client(Config(endpoint="ordinary.example", user_agent="ordinary/1"))
    apply_headers = Utils.apply_retry_headers

    def interleave(headers, *args):
        if headers.get("user-agent") == "first/1":
            assert second.get_api_key("credential") == "fixture"
            _send(ordinary, OpenApiRequest(), RuntimeOptions())
        return apply_headers(headers, *args)

    monkeypatch.setattr(Utils, "apply_retry_headers", interleave)
    assert first.get_api_key("credential") == "fixture"
    second_headers, ordinary_headers, first_headers = [call.args[0].headers for call in session.send.call_args_list]
    for name, headers in (("first", first_headers), ("second", second_headers)):
        assert _agents(headers) == [name + "/1"]
        assert headers["Authorization"] == "Bearer " + name + "-token"
    assert "ordinary/1" in ordinary_headers["User-Agent"]
    assert "AlibabaCloud" in ordinary_headers["User-Agent"]
    assert "Authorization" not in ordinary_headers
