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
const { folder, name, width, seen, full, at, zone, script, edits } = JSON.parse(process.argv[1]);
(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ viewport: { width, height: seen }, timezoneId: zone, reducedMotion: 'reduce' });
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
    if (url.host === 'site.test' && file.endsWith('.css'))
      return route.fulfill({ contentType: 'text/css', body: fs.readFileSync(file, 'utf8').replace(/([0-9.]+)vh\\b/g, (_, n) => n * full / 100 + 'px') });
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


def ask(n, brand, day, **more):
    return {"thread_id": f"P{n}", "brand_name": brand, "status": "New inquiry", "creator_accepted": "Not yet", "i_replied": False, "last_from_me": False,
            "last_message_date": f"{day}T12:00:00-08:00", "compensation_type": "Flat fee", "compensation_currency": "USD", "compensation_amount": 100 * n, **more}


def browse(folder, records, script, name="index.html", width=1280, at="2026-12-16T20:00:00Z", zone="America/Los_Angeles", seen=900, full=None, **site):
    """Opens a page at that time in that time zone and returns what `script` returns. You see `seen` pixels of it. On a phone "100vh" is
    more than that while the address bar shows: `full`."""
    build_site(records, "2026-12-16T18:00:00+00:00", folder, today="2026-12-16", edit_store={"repo": "me/edits", "token": "t"}, **site)
    shutil.copy(DOCS / "style.css", folder)
    r = subprocess.run(["node", "-e", RUN, json.dumps({"folder": str(folder), "name": name, "width": width, "seen": seen, "full": full or seen, "at": at, "zone": zone, "script": script,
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


# --------------------------------------------------------------- the pop-up's Close button
WHERE = """
        const where = () => page.evaluate(() => {
          document.querySelector('#pop .pop-body').scrollTop = 1e5;
          const x = document.querySelector('.pop-x').getBoundingClientRect(), pop = document.querySelector('#pop').getBoundingClientRect();
          const hit = document.elementFromPoint((x.left + x.right) / 2, (x.top + x.bottom) / 2);
          return { top: x.top, height: x.height, width: x.width, tappable: !!hit && hit.classList.contains('pop-x'), pop: [pop.left, pop.top, pop.right, pop.bottom] };
        });
        await page.click('#deals .due[data-deal="T1-0"]'); return where();"""
LONG = deal(1, "Nike", summary="A long story. " * 200)


@pytest.mark.parametrize("width, seen, full", [(440, 755, 956), (440, 872, 956), (375, 553, 667)])  # address bar open, folded, small phone
def test_on_a_phone_close_stays_clear_of_the_address_bar(tmp_path, width, seen, full):
    at = browse(tmp_path, [LONG], WHERE, width=width, seen=seen, full=full)
    left, top, right, bottom = at["pop"]
    assert top >= .1 * seen and at["top"] >= top and at["tappable"]
    assert at["height"] >= 44 and at["width"] >= 44  # a fingertip
    assert left >= 0 and right <= width and bottom <= seen


@pytest.mark.parametrize("width, seen, full", [(1280, 600, 600), (1024, 700, 768)])  # a small laptop, a tablet with its bars showing
def test_on_a_wide_screen_the_whole_pop_up_fits(tmp_path, width, seen, full):
    at = browse(tmp_path, [LONG], WHERE, width=width, seen=seen, full=full)
    assert at["pop"][1] >= 12 and at["pop"][3] <= seen - 12 and at["tappable"]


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


# --------------------------------------------------------------- every screen size
SCAM = {"label": "Likely scam", "score": 5, "against": "Misspelled address.", "reasons": []}
MAYBE = {"label": "Suspicious", "score": 30, "against": "Odd address.", "reasons": []}
STEPS = [{"item": "1 Instagram Reel", "draft_due": "2026-12-17", "post_due": "2026-12-23"}, {"item": "3 Stories", "post_due": "2027-01-19"}]
WORST = [  # the longest labels each column can have
    deal(1, "A Rather Long Brand Name", status="Contract sent", deliverable_items=STEPS, deliverables=[s["item"] for s in STEPS], compensation_amount=12500),
    deal(2, "Nike", status="Completed", payment_status="Partly paid", partnership_type="Ambassador"),
    deal(8, "Kumo", compensation_type="Commission", compensation_amount=None), deal(10, "Reebok", status="Negotiating", creator_accepted="Counter-offered",
                                                                                     compensation_type="Commission", compensation_amount=None),
    deal(3, "Nike", status="Completed", payment_status="Invoiced"),
    deal(11, "Fila", status="Completed", payment_status="Paid", paid_date="2025-11-02", compensation_amount=11250),  # last year's earnings too
    ask(1, "Nike", "2026-12-14"), ask(2, "Vans", "2026-01-14"),  # a brand you have worked with, and an old pitch
    deal(4, "Asics", status="Negotiating", creator_accepted="Counter-offered", last_from_me=True, compensation_type="Flat fee + commission", compensation_amount=None),
    *({**deal(n, b), "status": s, "creator_accepted": "Not yet", "i_replied": False, "last_from_me": False, "verification": v, "partnership_type": "Ambassador"}
      for n, b, s, v in ((5, "Puma", "New inquiry", SCAM), (6, "Mori", "Awaiting my reply", MAYBE), (7, "Vans", "Declined", None)))]
LOOK = """
        const all = [];
        for (const width of WIDTHS) {
          await page.setViewportSize({ width, height: 900 });
          all.push(...await page.evaluate(width => {
            const bad = [], shown = e => e && e.offsetParent !== null, box = e => e.getBoundingClientRect(), doc = document.scrollingElement;
            document.querySelectorAll('details.finished').forEach(d => { d.open = true; });
            document.querySelectorAll('tbody.collapsed').forEach(b => b.classList.remove('collapsed'));
            if (doc.scrollWidth > doc.clientWidth) bad.push('the page scrolls sideways');
            document.querySelectorAll('.table-wrap').forEach(w => { if (shown(w) && w.scrollWidth > w.clientWidth) bad.push(w.firstChild.id + ' scrolls sideways'); });
            document.querySelectorAll('table.deals td, table.deals tr.group-head th, table.deals thead th').forEach(c => {
              if (!shown(c) || ['c-deliv', 'c-brand', 'c-what'].some(k => c.classList.contains(k))) return;  // these end in … on purpose
              const r = document.createRange(); r.selectNodeContents(c); const t = r.getBoundingClientRect(), b = box(c);
              const cut = [c, ...c.querySelectorAll('*')].some(x => shown(x) && x.scrollWidth > x.clientWidth + (x === c ? 0 : 1) && getComputedStyle(x).overflow !== 'visible');
              if (t.width && (t.right > b.right + 1 || t.left < b.left - 1 || t.bottom > b.bottom + 1) || cut) bad.push(c.closest('table').id + ' cuts off "' + c.innerText.trim() + '"');
            });
            document.querySelectorAll('table.deals thead .c-deliv, table.deals thead .c-brand').forEach(h => {
              const least = h.classList.contains('c-brand') ? (width > 760 ? 140 : 80) : 140;
              if (shown(h) && box(h).width < least) bad.push(h.closest('table').id + ' ' + h.innerText.trim() + ' is ' + Math.round(box(h).width) + 'px'); });
            const text = e => { const r = document.createRange(); r.selectNodeContents(e); return r.getBoundingClientRect(); };
            document.querySelectorAll('.part th').forEach(h => {
              if (shown(h) && (text(h).height > 30 || text(h).right > box(h.closest('table')).right)) bad.push('the heading "' + h.innerText.trim() + '" does not fit'); });
            const tiles = [...document.querySelectorAll('.money-grid .m')];
            if (tiles.length && tiles.length !== 3) bad.push(tiles.length + ' money tiles');
            tiles.forEach(m => { if (text(m).right > box(m).right - 10) bad.push('"' + m.innerText + '" does not fit its tile'); });
            const nav = document.querySelector('nav.tabs');
            const items = [...document.querySelectorAll('header.site a')].map(box), gaps = items.slice(1).map((x, i) => x.left - items[i].right);
            if (width >= 360 && Math.min(...gaps) < 10) bad.push('the menu items are ' + Math.min(...gaps).toFixed(1) + 'px apart');
            if (nav.scrollWidth > nav.clientWidth) bad.push('the menu needs ' + nav.scrollWidth + 'px and has ' + nav.clientWidth);
            if (getComputedStyle(nav).maskImage !== 'none') bad.push('the menu fades out');
            const rows = [...document.querySelectorAll('.chips')].filter(shown);
            rows.forEach((c, i) => { const next = rows[i + 1]; if (next && box(next).top >= box(c).bottom && (box(next).top - box(c).bottom > 20 || Math.abs(box(next).left - box(c).left) > 1))
              bad.push('the second row of filters is off by ' + Math.round(box(next).top - box(c).bottom) + 'px down, ' + Math.round(box(next).left - box(c).left) + 'px in'); });
            document.querySelectorAll('.hint').forEach(h => { const p = h.previousElementSibling; if (shown(h) && shown(p) && box(h).top - box(p).bottom < 6) bad.push('"' + h.innerText.slice(0, 24) + '" touches what is above it'); });
            return bad.map(x => width + ': ' + x);
          }, width));
        }
        return all;"""


@pytest.mark.parametrize("name", ["index.html", "unanswered.html"])
@pytest.mark.parametrize("widths", [[320, 360, 390, 430, 600, 760], [761, 800, 893, 940, 941, 1024, 1080], [1081, 1180, 1240, 1241, 1366, 1920]])
def test_nothing_is_cut_off(tmp_path, name, widths):
    records = [*WORST, deal(9, "Lumi", payment_status="Paid", post_due_date=None, compensation_amount=None)]
    problems = browse(tmp_path, records, LOOK.replace("WIDTHS", json.dumps(widths)), name=name)
    assert not problems, "\n".join(problems)


# --------------------------------------------------------------- the parts of "Awaiting reply"
PITCHES = [deal(1, "Mori"), ask(1, "Nova", "2026-12-15"), ask(2, "Mori", "2026-12-10"), ask(3, "Vela", "2026-12-09"), ask(4, "Mori Beauty", "2026-12-08"),
           ask(5, "Lumi", "2026-08-01", compensation_type="Product only", partnership_type="Gifting / product seeding"), ask(6, "Tara", "2026-07-01"),
           ask(7, "Kumo", "2026-12-01", i_replied=True, status="Declined", creator_accepted="Declined")]
SEEN = """
        const seen = () => page.evaluate(() => [...document.querySelectorAll('#inbox tbody tr')].filter(r => r.offsetParent && !r.classList.contains('empty-row'))
          .map(r => r.cells[0].innerText.replace('▸', '').replace(/\\s+/g, ' ').trim()));
        const fold = '#inbox .part button', state = () => page.getAttribute(fold, 'aria-expanded');
"""
FRONT = ["Brands you have worked with 1", "Mori", "Other brands 3", "Nova", "Vela", "Mori Beauty"]


def test_older_pitches_are_folded_away_until_you_open_them(tmp_path):
    got = browse(tmp_path, PITCHES, SEEN + """
        const out = [await seen(), await state()];
        await page.click(fold); out.push(await seen(), await state());
        await page.focus(fold); await page.keyboard.press('Enter'); out.push(await seen(), await state()); return out;""", name="unanswered.html")
    folded, opened = [*FRONT, "Older than 90 days 2"], [*FRONT, "Older than 90 days 2", "Lumi", "Tara"]
    assert got == [folded, "false", opened, "true", folded, "false"]


def test_a_search_finds_folded_pitches_and_a_filter_counts_them(tmp_path):
    got = browse(tmp_path, PITCHES, SEEN + """
        const out = [];
        await page.fill('#q', 'tara'); out.push(await seen(), await state());
        await page.fill('#q', ''); out.push((await seen()).slice(-1), await state());
        await page.click('[data-pay=gifting]'); out.push(await seen(), await page.isVisible('#inbox .empty-row'));
        await page.click('[data-pay=all]'); await page.click('[data-section=declined]'); out.push(await seen()); return out;""", name="unanswered.html")
    assert got == [["Older than 90 days 1", "Tara"], "true", ["Older than 90 days 2"], "false", ["Older than 90 days 1"], False, ["Kumo"]]


def test_sorting_keeps_the_parts_in_order(tmp_path):
    got = browse(tmp_path, PITCHES, SEEN + """
        await page.click(fold); await page.click('#inbox thead .c-pay button'); const pay = await seen();
        await page.click('#inbox thead .c-brand button'); return [pay, await seen()];""", name="unanswered.html")
    assert got == [["Brands you have worked with 1", "Mori", "Other brands 3", "Mori Beauty", "Vela", "Nova", "Older than 90 days 2", "Tara", "Lumi"],
                   ["Brands you have worked with 1", "Mori", "Other brands 3", "Vela", "Nova", "Mori Beauty", "Older than 90 days 2", "Tara", "Lumi"]]


@pytest.mark.parametrize("name, table", [("index.html", "#deals"), ("unanswered.html", "#inbox")])
def test_phones_show_the_whole_name(tmp_path, name, table):
    brands = ["Golden Whale Studio", "en route Jewelry", "Mizumo (Mizuhaku Group)"] + (["Mirror Self-Portrait Studio", "JUDYCREATIVE"] if table == "#inbox" else [])
    make = deal if table == "#deals" else lambda n, b: ask(n, b, "2026-12-10")
    got = browse(tmp_path, [make(n, b) for n, b in enumerate([*brands, "Tara", "Tara"], 1)], """
        const out = [];
        for (const width of [360, 390, 440, 1280]) {
          await page.setViewportSize({ width, height: 900 });
          out.push(await page.evaluate(table => [...document.querySelectorAll(table + ' .grp tr:not(.child)')].map(r => {
            const x = r.querySelector('.c-brand a, .c-brand button');
            return [x.scrollHeight <= x.clientHeight + 1 && x.scrollWidth <= x.clientWidth, Math.round(r.getBoundingClientRect().height)];
          }), %s));
        }
        return out;""" % json.dumps(table), name=name)
    assert all(whole and height <= 68 for size in got[:3] for whole, height in size), got
    assert all(height == 48 for _, height in got[3])  # one line on a computer
