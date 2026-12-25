"""What screen readers get from the dashboard: a name for the list of waiting requests, counts said in words, decoration
kept quiet, and a request chosen from a link landing on that request.

Upstream 0.14.0 (#124) checks these on its server-rendered pages. This fork serves the Ionic app (static/app) in their
place, so the same intent is checked on what the app renders; the connect page still uses dashboard.css."""
from test_dashboard import client, queue, signed_in, web  # noqa: F401  (web is a fixture)


async def app_file(c, name):
    r = await c.get(f"/dashboard/app/{name}")
    assert r.status_code == 200, name
    return r.text


async def test_the_list_of_waiting_requests_has_a_name(web):
    app, mcp, _, _ = web()
    queue(mcp)
    async with client(app) as c:
        await signed_in(c)
        today = await app_file(c, "today.js")
    assert '<ion-list class="inset" aria-label="Requests waiting for your approval">' in today


async def test_the_waiting_count_is_said_in_words_and_the_number_is_hidden(web):
    app, *_ = web()
    async with client(app) as c:
        js, css = await app_file(c, "app.js"), await app_file(c, "app.css")
    assert 'data-count aria-hidden="true"' in js and 'data-badge aria-hidden="true"' in js   # the bare number is not read out
    assert js.count('<span class="sr-only" data-said></span>') == 2                         # the side entry and the tab
    assert "`, ${n} waiting`" in js                                                          # ...say it in words instead
    assert ".sr-only{" in css


async def test_choosing_a_request_lands_on_it(web):
    app, mcp, _, _ = web()
    oid = queue(mcp)
    async with client(app) as c:
        await signed_in(c)
        r = await c.get(f"/dashboard/approvals?item=mail:{oid}")
        assert r.status_code == 303 and r.headers["location"] == f"/dashboard#/item/mail:{oid}"
        js = await app_file(c, "app.js")
    assert "function itemFromHash()" in js and 'replace(/^(imessage|calendar|mail):/, "external:")' in js


def test_the_disclosure_arrows_are_not_read_out():
    from icloud_mcp.dashboard import _CSS
    assert 'content:"▸"/""' in _CSS and 'content:"▾"/""' in _CSS
    assert ".sr-only{" in _CSS
