"""What the pages do in a real browser. Skipped where Node with Playwright is not installed. Nothing leaves this machine: the
site is served from the test's folder, and a stand-in for GitHub keeps what the page saves."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tracker.site import build_site

DOCS = Path(__file__).parents[1] / "docs"
RUN = """
const { chromium } = require('playwright'), fs = require('fs');
const { folder, name, width, at, zone, script, edits } = JSON.parse(process.argv[1]);
(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width, height: 900 }, timezoneId: zone, reducedMotion: 'reduce' });
  context.setDefaultTimeout(4000);
  await context.addInitScript(() => localStorage.setItem('deals-key', btoa('0'.repeat(32))));
  const page = await context.newPage(), errors = [], github = { content: null, saves: 0, fail: null };
  if (edits) {  // saved before, locked with the page's key
    const key = await crypto.subtle.importKey('raw', Buffer.from('0'.repeat(32)), 'AES-GCM', false, ['encrypt']), iv = new Uint8Array(12);
    const ct = Buffer.from(await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, key, Buffer.from(JSON.stringify(edits))));
    github.content = btoa(JSON.stringify({ v: 1, iv: Buffer.from(iv).toString('base64'), ct: ct.toString('base64') }));
  }
  page.on('pageerror', e => errors.push(e.message));
  await page.clock.setFixedTime(new Date(at));
  await page.route(/./, async route => {
    const url = new URL(route.request().url()), file = folder + url.pathname;
    if (url.host === 'site.test') return fs.existsSync(file) ? route.fulfill({ path: file }) : route.fulfill({ status: 404, body: '' });
    if (url.host !== 'api.github.com') return route.abort();
    if (github.fail) return github.fail(route);
    if (route.request().method() === 'GET') return github.content ? route.fulfill({ json: { sha: 's' + github.saves, content: github.content } })
                                                                  : route.fulfill({ status: 404, json: {} });
    github.content = JSON.parse(route.request().postData()).content; github.saves++;
    return route.fulfill({ json: {} });
  });
  const open = () => page.goto('https://site.test/' + name, { waitUntil: 'load' });
  await open();
  const out = await new Function('page', 'github', 'open', 'return (async () => {' + script + '})()')(page, github, open);
  console.log(JSON.stringify({ out, errors }));
  await browser.close();
})().catch(e => { console.error(e.stack); process.exit(1); });
"""

pytestmark = pytest.mark.skipif(
    not shutil.which("node") or subprocess.run(["node", "-e", "require('playwright')"], capture_output=True).returncode != 0,
    reason="needs Node with Playwright")

ACCEPTED = {"status": "In progress", "creator_accepted": "Accepted", "i_replied": True, "last_from_me": True, "last_message_date": "2026-12-14T12:00:00-08:00",
            "compensation_type": "Flat fee", "compensation_currency": "USD", "deliverables": ["Instagram Reel"], "post_due_date": "2027-01-09"}


def deal(n, brand, **more):
    return {**ACCEPTED, "thread_id": f"T{n}", "brand_name": brand, "title": f"Reel {n}", "compensation_amount": 1000, "payment_status": "Invoiced", **more}


def browse(folder, records, script, name="index.html", width=1280, at="2026-12-16T20:00:00Z", zone="America/Los_Angeles", **site):
    """Opens a page at that time in that time zone and returns what `script` returns."""
    build_site(records, "2026-12-16T18:00:00+00:00", folder, today="2026-12-16", edit_store={"repo": "me/edits", "token": "t"}, **site)
    shutil.copy(DOCS / "style.css", folder)
    r = subprocess.run(["node", "-e", RUN, json.dumps({"folder": str(folder), "name": name, "width": width, "at": at, "zone": zone, "script": script,
                                                       "edits": site.get("edits")})],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
    got = json.loads(r.stdout)
    assert got["errors"] == []
    return got["out"]


# --------------------------------------------------------------- dates filled in for you
@pytest.mark.parametrize("at, zone, today", [
    ("2026-12-23T03:00:00Z", "America/Los_Angeles", "2026-12-22"), ("2027-01-01T07:30:00Z", "America/Los_Angeles", "2026-12-31"),
    ("2026-12-22T23:30:00Z", "Europe/Berlin", "2026-12-23"), ("2026-12-22T20:00:00Z", "America/Los_Angeles", "2026-12-22")])
def test_payment_forms_fill_in_your_own_date(tmp_path, at, zone, today):
    got = browse(tmp_path, [deal(1, "Nike")], """
        await page.click('#pay-add');
        const received = await page.inputValue('#pay-form input[type=date]');
        await page.click('#deals [data-deal="T1-0"]');
        await page.selectOption('#pop .pe-form select', 'Paid');
        return [received, await page.inputValue('#pop .pe-form input[type=date]')];""", at=at, zone=zone)
    assert got == [today, today]


# --------------------------------------------------------------- the payment pop-up
SAYS = """
        const says = async () => [(await page.innerText('#pop .pe-now')).replace(/\\s+/g, ' '), (await page.innerText('#deals .paybtn')).replace(/\\s+/g, ' ')];
        const see = () => page.click('#deals [data-deal="T1-0"]');
        const saved = n => page.waitForFunction(() => /Saved/.test(document.querySelector('#pop .pay-edit .pe-msg').textContent));
"""


def test_the_pop_up_shows_what_you_just_saved(tmp_path):
    got = browse(tmp_path, [deal(1, "Nike")], SAYS + """
        await see(); const out = [await says()];
        await page.selectOption('#pop .pe-form select', 'Paid'); await page.click('#pop .pe-save'); await saved(); out.push(await says());
        await page.click('#pop .pe-clear'); await page.waitForFunction(() => /emails/.test(document.querySelector('#pop .pe-now').textContent)); out.push(await says());
        return out.concat([await page.innerText('#pop .pay-edit .pe-msg'), github.saves]);""")
    assert got[:3] == [["Waiting for payment From the emails", "Waiting for payment"], ["Paid Set by you", "Paid ●"], ["Waiting for payment From the emails", "Waiting for payment"]]
    assert got[3].startswith("Saved") and got[4] == 2


def test_a_change_saved_on_another_device_shows_in_the_pop_up(tmp_path):
    got = browse(tmp_path, [deal(1, "Nike")], SAYS + """
        await see(); await page.selectOption('#pop .pe-form select', 'Paid'); await page.click('#pop .pe-save'); await saved();
        await open(); await see(); return says();""")
    assert got == ["Paid Set by you", "Paid ●"]


def test_undoing_a_change_the_page_was_built_with(tmp_path):
    got = browse(tmp_path, [deal(1, "Nike")], SAYS + """
        await see(); const out = [await says()];
        await page.click('#pop .pe-clear'); await page.waitForFunction(() => /emails/.test(document.querySelector('#pop .pe-now').textContent));
        return out.concat([await says()]);""", edits={"deals": {"T1-0": {"payment_status": "Paid", "paid_date": "2026-12-10"}}})
    assert got == [["Paid Set by you", "Paid ●"], ["Waiting for payment From the emails", "Waiting for payment"]]


@pytest.mark.parametrize("fail, says", [
    ("r => r.abort('internetdisconnected')", "Could not reach GitHub. Check your connection and try again."),
    ("r => r.fulfill({ status: 200, body: '<html>Sorry</html>' })", "GitHub's answer could not be read. Try again in a minute."),
    ("r => r.fulfill({ status: 503, body: 'no' })", "GitHub answered 503. Try again in a minute.")])
def test_a_failed_save_says_what_to_do(tmp_path, fail, says):
    got = browse(tmp_path, [deal(1, "Nike")], """
        github.fail = %s; await page.click('#deals [data-deal="T1-0"]');
        await page.selectOption('#pop .pe-form select', 'Paid'); await page.click('#pop .pe-save');
        await page.waitForFunction(() => !/Saving/.test(document.querySelector('#pop .pay-edit .pe-msg').textContent));
        return [await page.innerText('#pop .pay-edit .pe-msg'), await page.innerText('#deals .paybtn'), await page.isEnabled('#pop .pe-save')];""" % fail)
    assert got == [says, "Waiting for payment", True]


# --------------------------------------------------------------- brand groups
def test_a_group_opens_with_a_button_and_counts_what_the_filter_shows(tmp_path):
    ask = {"status": "New inquiry", "creator_accepted": "Not yet", "i_replied": False, "last_from_me": False, "last_message_date": "2026-12-14T12:00:00-08:00"}
    three = [{**ask, "thread_id": f"T{n}", "brand_name": "Mori", "title": f"Offer {n}", "compensation_type": t} for n, t in enumerate(["Flat fee", "Product only", "Product only"])]
    got = browse(tmp_path, three, """
        const look = () => page.evaluate(() => [document.querySelector('.group-head .c-deliv').textContent, document.querySelector('.grp-btn').getAttribute('aria-expanded'),
                                                [...document.querySelectorAll('#inbox tr.child')].filter(r => r.offsetParent).length]);
        const out = [await look()];
        await page.focus('.grp-btn'); await page.keyboard.press('Enter'); out.push(await look());
        await page.click('.group-head .c-last'); out.push(await look());
        await page.click('[data-pay=gifting]'); out.push(await look());
        await page.fill('#q', 'offer 2'); out.push(await look()); return out;""", name="unanswered.html")
    assert got == [["3 deals", "false", 0], ["3 deals", "true", 3], ["3 deals", "false", 0], ["2 of 3 deals", "false", 0], ["1 of 3 deals", "true", 1]]
