"""The sign-in lockout counts per caller, so the caller must not be able to choose who it is."""
import dataclasses

import pytest
from starlette.requests import Request

from icloud_mcp.auth import client_source
from icloud_mcp.server import create_server
from test_outbox import client, env  # noqa: F401


def req(peer, *headers):
    return Request({"type": "http", "method": "POST", "path": "/", "client": (peer, 1), "headers": [(k.encode(), v.encode()) for k, v in headers]})


XFF, CF = "x-forwarded-for", "cf-connecting-ip"


@pytest.mark.parametrize("header, headers, source", [            # privacy-ok: documentation and private test addresses
    ("auto", [(XFF, "198.51.100.1, 203.0.113.9")], "203.0.113.9"),                    # the caller wrote the first, the proxy the last
    ("auto", [(XFF, "198.51.100.1"), (XFF, "203.0.113.9")], "203.0.113.9"),           # the same in two header lines
    ("auto", [(XFF, "198.51.100.1, 10.0.0.1")], "10.0.0.1"),                          # privacy-ok: a proxy that does not see the caller
    ("x-forwarded-for:2", [(XFF, "198.51.100.1, 203.0.113.9, 10.0.0.1")], "203.0.113.9"),   # privacy-ok: two proxies in a row
    ("x-forwarded-for:2", [(XFF, "203.0.113.9")], "203.0.113.9"),
    ("auto", [(CF, "198.51.100.1"), (XFF, "203.0.113.9")], "203.0.113.9"),
    ("auto", [(XFF, "203.0.113.9:1001")], "203.0.113.9"),                             # a port differs with every connection
    ("auto", [(XFF, "[2001:db8:1:2::9]:1001")], "2001:db8:1:2::/64"),
    ("auto", [(XFF, "203.0.113.9, unknown"), (CF, "198.51.100.1")], "172.16.0.3"),    # privacy-ok
    ("auto", [(XFF, "made up")], "172.16.0.3"),                                       # privacy-ok
    ("auto", [(XFF, "10.0.0.7")], "10.0.0.7"),                                        # privacy-ok
    ("auto", [(CF, "203.0.113.9")], "203.0.113.9"),
    ("x-forwarded-for", [(CF, "198.51.100.1"), (XFF, "203.0.113.9")], "203.0.113.9"),
    ("cf-connecting-ip", [(XFF, "198.51.100.1")], "172.16.0.3"),                      # privacy-ok
    ("none", [(CF, "198.51.100.1"), (XFF, "198.51.100.1")], "172.16.0.3"),            # privacy-ok
    ("auto", [(CF, "2001:db8:1:2:aaaa::1")], "2001:db8:1:2::/64"),
])
def test_the_caller_cannot_choose_its_own_lockout_key(header, headers, source):
    assert client_source(req("172.16.0.3", *headers), header) == source               # privacy-ok


@pytest.mark.parametrize("path, data", [("/outbox", {}), ("/login", {"p": "x"})])
async def test_a_made_up_header_does_not_buy_more_guesses(env, path, data):  # noqa: F811
    mcp, provider = create_server(dataclasses.replace(env[0], client_ip_header="x-forwarded-for"))
    async with client(mcp.streamable_http_app(host="0.0.0.0")) as c:
        for i in range(10):
            assert provider.login_allowed("203.0.113.9")
            await c.post(path, data={**data, "password": "wrong"},
                         headers={CF: f"198.51.100.{i}", XFF: f"198.51.100.{i}, 203.0.113.9"})
    assert not provider.login_allowed("203.0.113.9") and list(provider.failures) == ["203.0.113.9"]


@pytest.mark.parametrize("value", ["x-real-ip", "x-forwarded-for:0", "auto:2"])
def test_an_unknown_header_setting_is_refused(env, value):  # noqa: F811
    with pytest.raises(SystemExit, match="CLIENT_IP_HEADER"):
        dataclasses.replace(env[0], client_ip_header=value).validate_for_server()


def test_the_web_server_leaves_the_peer_address_alone(env, monkeypatch):  # noqa: F811
    from icloud_mcp import server
    seen = {}
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.setattr(server, "start_warmup", lambda *args: None)
    server.main([])
    assert seen["proxy_headers"] is False
