const { chromium } = require('playwright');
const path = require('path');
(async () => {
  const dir = process.argv[2], out = process.argv[3], title = process.argv[4] || 'Scale Agent &amp; Scale Port Scanner — คู่มือการติดตั้ง';
  const b = await chromium.launch(); const p = await b.newPage();
  await p.goto('file://' + path.join(dir, 'manual.html'));
  await p.evaluate(() => document.fonts.ready);
  const missing = await p.evaluate(() => [...document.fonts].filter(f => f.status !== 'loaded').map(f => f.family + f.weight));
  console.log('fonts not loaded (unused ok):', missing.length);
  await p.pdf({ path: out, format: 'A4', printBackground: true, preferCSSPageSize: true,
    displayHeaderFooter: true, headerTemplate: '<div></div>',
    footerTemplate: '<div style="width:100%;font-size:8px;color:#888;padding:0 16mm;display:flex;justify-content:space-between;font-family:Loma,sans-serif"><span>' + title + '</span><span><span class="pageNumber"></span> / <span class="totalPages"></span></span></div>' });
  await b.close();
})();
