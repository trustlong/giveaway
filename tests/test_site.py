"""Browser tests for the giveaway site.

Run from the repo root:
    pip install pytest playwright && playwright install chromium
    python -m pytest tests -q

Each test serves index.html locally, replaces items.json and the claims
script with fakes, and fixes the clock, so nothing touches the real sheet.
Set CHROME=/path/to/chrome to use an installed Chrome instead.
"""
import datetime as dt
import functools
import http.server
import json
import os
import pathlib
import threading

import pytest
from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent
REAL = json.loads((ROOT / "items.json").read_text())
T = dt.datetime(2026, 12, 10, 15, 0, tzinfo=dt.timezone.utc)  # 10 AM New York
PIN = "123456"
MIN = 60_000


def iso(d):
    return d.isoformat().replace("+00:00", "Z")


def item(n, hours_old, **kw):
    """Item n (1-based, borrowing a real photo) posted `hours_old` hours before T."""
    base = dict(REAL[(n - 1) % len(REAL)])
    base.update(id=n, claimed=False, picked=False, claimedBy=None,
                postedAt=iso(T - dt.timedelta(hours=hours_old)),
                posted=(T - dt.timedelta(hours=hours_old)).astimezone(
                    dt.timezone(dt.timedelta(hours=-5))).strftime("%Y-%m-%d"))
    base.update(kw)
    return base


# ---------- fixtures ----------

@pytest.fixture(scope="session")
def server():
    class Quiet(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass
    handler = functools.partial(Quiet, directory=str(ROOT))
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/index.html"
    httpd.shutdown()


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        exe = os.environ.get("CHROME") or ("/usr/bin/google-chrome" if os.path.exists("/usr/bin/google-chrome") else None)
        b = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch()
        yield b
        b.close()


class Site:
    """One visitor's phone, with a fake items.json and claims script."""

    def __init__(self, browser, url, items, claims=None, aliases=None, name=None,
                 owner=False, hang_claims=False, path=""):
        self.items, self.claims, self.aliases = items, dict(claims or {}), dict(aliases or {})
        self.posts, self.hang = [], hang_claims
        self.ctx = browser.new_context(viewport={"width": 390, "height": 844})
        self.ctx.route("**/items.json*", lambda r: r.fulfill(
            status=200, content_type="application/json", body=json.dumps(self.items)))
        self.ctx.route("https://script.google.com/**", self._api)
        init = ""
        if name:
            init += f"localStorage.setItem('claimName',{json.dumps(name)});"
        if owner:
            init += "localStorage.setItem('ownerOK','true');"
        if init:
            self.ctx.add_init_script(init)
        self.page = self.ctx.new_page()
        self.errors = []
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.clock.install(time=T.timestamp())
        self.page.goto(url + path)
        self.wait(3000)

    def _api(self, r):
        def send(o):
            r.fulfill(status=200, content_type="application/json", body=json.dumps(o))
        if r.request.method == "POST":
            d = json.loads(r.request.post_data or "{}")
            self.posts.append(d)
            if d.get("action") == "auth":
                return send({"ok": d.get("code") == PIN})
            key = str(d.get("id"))
            if key in self.claims:
                return send({"ok": False, "error": "taken", "claims": self.claims})
            self.claims[key] = d.get("name")
            return send({"ok": True, "claims": self.claims})
        if self.hang:
            return  # never answer: the page should stay in its loading state
        send({"ok": True, "claims": self.claims, "aliases": self.aliases})

    def wait(self, ms):
        self.page.clock.run_for(ms)
        self.page.wait_for_timeout(50)

    def reload(self):
        self.page.reload()
        self.wait(3000)

    def grid(self):
        """Ids with a Claim button in the main list."""
        return sorted(int(x) for x in self.page.eval_on_selector_all(
            "#grid button.claim", "e=>e.map(x=>x.dataset.id)"))

    def yours(self):
        return sorted(int(x) for x in self.page.eval_on_selector_all(
            "#yrow .fyc[data-id]", "e=>e.map(x=>x.dataset.id)"))

    def visible(self, sel):
        return self.page.locator(sel).is_visible()

    def close(self):
        assert not self.errors, self.errors
        self.ctx.close()


@pytest.fixture
def site(browser, server):
    opened = []

    def make(*a, **kw):
        s = Site(browser, server, *a, **kw)
        opened.append(s)
        return s

    yield make
    for s in opened:
        s.close()


# ---------- public page ----------

def test_grid_shows_only_available_items(site):
    items = [item(1, 2), item(2, 2), item(3, 2, claimed=True), item(4, 2, picked=True)]
    s = site(items, claims={"2": "Joy"})
    assert s.grid() == [1]
    assert "1 still available" in s.page.inner_text(".counts")


def test_expired_items_leave_the_list(site):
    s = site([item(1, 2), item(2, 24 * 4)])
    assert s.grid() == [1]


def test_friendly_message_when_nothing_is_left(site):
    s = site([item(1, 24 * 4), item(2, 2, claimed=True)])
    assert s.grid() == []
    text = s.page.inner_text("#grid")
    assert "check back soon" in text and "try another filter" not in text


def test_skeleton_until_claims_load(site):
    s = site([item(1, 2)], hang_claims=True)
    assert s.page.evaluate("document.body.classList.contains('loading')")
    assert s.grid() == []
    s.wait(9000)  # gives up waiting after 8 s and shows what it has
    assert s.grid() == [1]


def test_your_claims_section_uses_aliases(site):
    items = [item(1, 30), item(2, 30), item(3, 30)]
    s = site(items, claims={"1": "Weilong Zhuo", "2": "Mark Zhuo", "3": "Joy"},
             aliases={"Weilong Zhuo": "Mark Zhuo"}, name="Mark Zhuo")
    assert s.visible("#yours")
    assert s.yours() == [1, 2]


def test_claim_flow_and_first_claim_wins(site):
    s = site([item(1, 2), item(2, 2)])
    s.page.click('#grid button.claim[data-id="1"]')
    s.page.fill("#who", "Joy Lee")
    s.page.fill("#con", "555-0100")
    s.page.click("#go")
    s.wait(500)
    assert "It's yours, Joy Lee" in s.page.inner_text("#ok")
    assert s.posts[-1]["id"] == 1 and s.posts[-1]["name"] == "Joy Lee"
    s.page.click("#cx")
    assert s.grid() == [2] and s.yours() == [1]
    # someone else got item 2 first
    s.claims["2"] = "Erica Sun"
    s.page.click('#grid button.claim[data-id="2"]')
    s.page.click("#go")
    s.wait(500)
    assert "someone just claimed" in s.page.inner_text("#ok")


def test_new_items_appear_without_reload(site):
    items = [item(1, 2)]
    s = site(items, name="Joy")
    s.items = items + [item(2, 0)]
    s.wait(10 * MIN + 1000)
    assert s.grid() == [1, 2]


def test_page_text_never_mentions_the_rule(site):
    s = site([item(1, 2)])
    text = s.page.inner_text("body").lower()
    for word in ["fair", "limit", "delay", "8 hours", "too many", "hidden for"]:
        assert word not in text, word


# ---------- new-item delay for frequent claimers ----------

def heavy(n_recent=5):
    """n_recent claims by Erica on items posted 20 h ago, plus 3 items posted 2 h ago."""
    items = [item(i, 20) for i in range(1, n_recent + 1)] + [item(i, 2) for i in (11, 12, 13)]
    claims = {str(i): "Erica Sun" for i in range(1, n_recent + 1)}
    return items, claims


def test_under_the_line_sees_everything(site):
    items, claims = heavy(4)
    s = site(items, claims=claims, name="Erica Sun")
    assert s.grid() == [11, 12, 13]


def test_over_the_line_new_items_wait_8_hours(site):
    items, claims = heavy(5)
    s = site(items, claims=claims, name="Erica Sun")
    assert s.grid() == []
    other = site(items, claims=claims, name="Joy")
    assert other.grid() == [11, 12, 13]
    s.wait(6 * 3600_000 + 11 * MIN)  # items are now just over 8 h old
    assert s.grid() == [11, 12, 13]


def test_alias_counts_toward_the_line(site):
    items, claims = heavy(5)
    claims["1"] = "erica"
    s = site(items, claims=claims, aliases={"erica": "Erica Sun"}, name="Erica Sun")
    assert s.grid() == []


def test_old_claims_dont_count(site):
    items = [item(i, 24 * 6) for i in range(1, 6)] + [item(11, 2)]
    for i in items[:5]:
        i["posted"] = "2026-12-10"  # still listed, but posted 6 days ago by postedAt
    s = site(items, claims={str(i): "Erica Sun" for i in range(1, 6)}, name="Erica Sun")
    assert 11 in s.grid()


def test_items_never_vanish_after_crossing_the_line(site):
    items, claims = heavy(4)
    s = site(items, claims=claims, name="Erica Sun")
    assert s.grid() == [11, 12, 13]
    s.claims["11"] = "Erica Sun"  # her 5th
    s.wait(61_000)
    assert s.grid() == [12, 13]
    s.reload()
    assert s.grid() == [12, 13]


def test_next_new_item_after_crossing_is_held_back(site):
    items, claims = heavy(4)
    s = site(items, claims=claims, name="Erica Sun")
    joy = site(items, claims=claims, name="Joy")
    s.claims["11"] = "Erica Sun"
    joy.claims["11"] = "Erica Sun"
    s.wait(61_000)
    new = items + [item(20, -1)]  # posted a minute after T
    s.items = joy.items = new
    s.wait(10 * MIN)
    joy.wait(11 * MIN)
    assert 20 not in s.grid()
    assert 20 in joy.grid()
    s.reload()
    assert 20 not in s.grid()


def test_released_when_claims_age_out(site):
    # 5 claims on items posted 5 days minus 2 h ago; they age out 2 h later,
    # while item 11 is still new.
    items = [item(i, 24 * 5 - 2) for i in range(1, 6)] + [item(11, 0)]
    for i in items[:5]:
        i["posted"] = "2026-12-10"
    s = site(items, claims={str(i): "Erica Sun" for i in range(1, 6)}, name="Erica Sun")
    assert 11 not in s.grid()
    s.wait(2 * 3600_000 + 11 * MIN)
    assert 11 in s.grid()


# ---------- owner view ----------

def press(s, digits):
    for d in digits:
        s.page.click(f'#keys [data-k="{d}"]')
    s.wait(500)


def test_owner_view_needs_pin(site):
    s = site([item(1, 2)], claims={"1": "Joy"}, path="#owner")
    assert s.visible("#lock") and not s.visible("#own")
    press(s, "111111")
    assert "Wrong passcode" in s.page.inner_text("#lockmsg")
    assert s.page.locator("#dots i.on").count() == 0
    press(s, "12345")
    s.page.click('#keys [data-k="del"]')
    press(s, "56")
    assert s.visible("#own") and not s.visible("#lock")
    assert s.page.evaluate("localStorage.getItem('ownerOK')") == "true"
    s.page.click("#ownlock")
    assert s.visible("#lock")


def test_keyboard_entry(site):
    s = site([item(1, 2)], path="#owner")
    s.page.keyboard.type(PIN)
    s.wait(500)
    assert s.visible("#own")


def test_view_as_only_when_unlocked(site):
    items = [item(1, 30)]
    locked = site(items, claims={"1": "Xena"}, path="?as=xena")
    assert not locked.visible("#asbar")
    assert not locked.visible("#yours")
    unlocked = site(items, claims={"1": "Xena"}, owner=True, path="?as=xena")
    assert "Viewing as Xena" in unlocked.page.inner_text("#asbar")
    assert unlocked.yours() == [1]


def test_view_as_links_in_owner_view(site):
    items = [item(1, 30), item(2, 30, claimed=True)]
    s = site(items, claims={"1": "Xena"}, owner=True, path="#owner")
    hrefs = s.page.eval_on_selector_all("#ownlist .who h3 a", "e=>e.map(x=>x.getAttribute('href'))")
    assert hrefs == ["./?as=Xena"]
    heads = s.page.inner_text("#ownlist")
    assert "By text or in person" in heads
