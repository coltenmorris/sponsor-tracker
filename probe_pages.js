// Temporary and read-only: open the real pages with today's data, press everything that opens or filters, count what is wrong.
// Prints counts and fixed page words only: never a brand, amount or email text.
let pw; try { pw = require('playwright-core'); } catch { pw = require('playwright'); }
const http = require('http'), fs = require('fs'), path = require('path');
const [, , deals, ig, home, want] = process.argv, PASS = process.env.SITE_PASSWORD, W = JSON.parse(want || '{}');
const roots = { '/winter-ig/': ig, '/sponsor-tracker/': deals, '/': home };
const type = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.jpg': 'image/jpeg', '.woff2': 'font/woff2', '.json': 'application/json' };
const srv = http.createServer((q, r) => { let u = decodeURIComponent(q.url.split('?')[0]); if (u.endsWith('/')) u += 'index.html'; const k = Object.keys(roots).find(k => u.startsWith(k)), f = path.join(roots[k], u.slice(k.length));
  fs.readFile(f, (e, b) => { if (e) { r.writeHead(404); return r.end(); } r.writeHead(200, { 'content-type': type[path.extname(f)] || 'application/octet-stream' }); r.end(b); }); });
srv.listen(0, async () => {
  const base = `http://localhost:${srv.address().port}`, b = await pw.chromium.launch(process.env.CH ? { channel: process.env.CH } : {}); let bad = 0;
  const say = (...a) => console.log(...a);
  await Promise.all([360, 390, 768, 1280].map(async w => {
    const x = await b.newContext({ viewport: { width: w, height: 850 }, timezoneId: 'America/Los_Angeles', reducedMotion: 'reduce' }), p = await x.newPage(); let errs = 0, miss = 0; const out = [];
    p.on('pageerror', () => errs++); p.on('response', r => { if (r.status() === 404) miss++; });
    await p.route(/cdninstagram|fbcdn|googleapis|gstatic/, r => r.abort());
    const basics = () => p.evaluate(() => ({ sticksOut: document.documentElement.scrollWidth - innerWidth, badWords: (document.body.innerText.match(/NaN|undefined|Invalid Date|\[object|\bnull\b/g) || []).length }));
    const cut = () => p.evaluate(() => { let n = 0, c = 0, chop = 0; const m = document.createElement('span'); m.style.cssText = 'position:absolute;visibility:hidden;white-space:nowrap'; document.body.append(m);
      document.querySelectorAll('table.deals tbody tr').forEach(tr => { const d = tr.querySelector('.c-brand'); if (!d || !d.offsetParent) return; const t = d.innerText.replace('▸', '').trim(); if (!t) return; n++; const el = d.querySelector('.grp-btn,a,span') || d, s = getComputedStyle(el), cs = getComputedStyle(d); m.style.font = s.font; m.style.letterSpacing = s.letterSpacing; m.textContent = t;
        const btn = d.querySelector('.grp-btn'), room = d.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) - (btn ? 14 : 0); if (m.offsetWidth > room + 1) { c++; if (btn) chop++; } }); m.remove(); return { names: n, cutShort: c, groupsCut: chop }; });
    await p.goto(base + '/'); await p.waitForTimeout(400); out.push('home before unlocking ' + JSON.stringify(await basics()));
    await p.goto(base + '/sponsor-tracker/'); await p.fill('#pw', PASS); if (!(await p.isChecked('#keep'))) await p.check('#keep'); const t0 = Date.now(); await p.evaluate(() => document.querySelector('form').requestSubmit());
    await p.waitForFunction(() => document.querySelectorAll('table.deals tbody tr').length > 0, null, { timeout: 15000 }); out.push(`deals opens in ${Date.now() - t0} ms ` + JSON.stringify(await basics()));
    await p.evaluate(() => document.querySelectorAll('details').forEach(d => { d.open = true; })); await p.waitForTimeout(150);
    out.push('headings ' + JSON.stringify(await p.evaluate(() => [...document.querySelectorAll('h2')].map(h => h.innerText.replace(/\s+/g, ' ').trim()))));
    out.push('deal names ' + JSON.stringify(await cut()));
    // press every button that opens a pop-up
    const N = await p.evaluate(() => { const v = [...document.querySelectorAll('.paybtn,.details')].filter(e => e.offsetParent); v.forEach((e, i) => { e.dataset.probe = i; }); return v.length; }); let ok = 0, odd = 0;
    for (let i = 0; i < N; i++) { const r = await p.evaluate(i => { document.querySelector(`[data-probe="${i}"]`).click(); const d = document.querySelector('dialog[open]'); if (!d) return 'none'; const t = d.innerText; const o = /NaN|undefined|Invalid Date|\[object|\bnull\b/.test(t) || t.length < 40 || d.scrollWidth > d.clientWidth + 1 || d.getBoundingClientRect().right > innerWidth + 1; d.close(); return o ? 'odd' : 'ok'; }, i); if (r === 'ok') ok++; else odd++; }
    out.push(`pop-ups ${ok} of ${N} fine, ${odd} odd`); if (odd) bad++;
    await p.goto(base + '/sponsor-tracker/unanswered.html'); await p.waitForFunction(() => document.querySelectorAll('table.deals tbody tr').length > 0, null, { timeout: 15000 }); await p.waitForTimeout(300);
    out.push('unanswered ' + JSON.stringify(await basics()) + ' names ' + JSON.stringify(await cut()));
    out.push('filters ' + JSON.stringify(await p.evaluate(() => { const seen = {}; const rows = () => [...document.querySelectorAll('table.deals tbody tr')].filter(r => r.offsetParent).length; const lab = c => c.innerText.replace(/\s+/g, ' ').trim();
      for (const c of document.querySelectorAll('.chip[data-section]')) { c.click(); seen[lab(c)] = rows(); } document.querySelector('.chip[data-section="unanswered"]').click(); for (const c of document.querySelectorAll('.chip[data-pay]')) { c.click(); seen[lab(c)] = rows(); } document.querySelector('.chip[data-pay="all"]').click(); return seen; })));
    out.push('menu ' + JSON.stringify(await p.evaluate(() => document.querySelector('nav.tabs').innerText.replace(/\s+/g, ' ').trim())));
    await p.goto(base + '/'); await p.waitForTimeout(900); out.push('home after unlocking ' + JSON.stringify(await basics()) + ' still asks to unlock: ' + (await p.evaluate(() => /Unlock the deal board/.test(document.body.innerText))));
    for (const u of ['/winter-ig/', '/winter-ig/analytics.html']) { await p.goto(base + u); await p.waitForTimeout(400); out.push(u + ' ' + JSON.stringify(await basics())); }
    say(`\n${w} px: script errors ${errs}, missing files ${miss}\n   ` + out.join('\n   ')); if (errs) bad++; await x.close(); }));
  await b.close(); srv.close(); process.exitCode = bad ? 1 : 0; });
