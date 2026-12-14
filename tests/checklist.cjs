const {chromium} = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');
const url = require('node:url');

(async () => {
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1160, height: 810}});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => { if (!r.url().startsWith('file:')) errors.push('network'); });
    await page.goto(url.pathToFileURL(path.resolve('Plotkeeper.html')).href);
    assert.equal(await page.textContent('#percent'), '50%');
    await page.setViewportSize({width: 360, height: 800});
    async function load(name, text, error = '') {
      await page.setInputFiles('#file', {name, mimeType: 'text/plain', buffer: Buffer.from(text)});
      await page.waitForFunction(({name, error}) => {
        const message = document.querySelector('#error').textContent;
        return error ? message.includes(error) : !message && document.querySelector('#name').textContent === name;
      }, {name, error}, {timeout: 5000});
    }
    await load('team.md', '# Team\n- [x] <img src=X>\n```\n    ```\n- [x] skip\n   ```\t\n- [ ] ' + 'a'.repeat(300));
    assert.equal(await page.locator('li').count(), 2);
    assert.equal(await page.locator('img').count(), 0);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await page.selectOption('#status', 'pending');
    assert.equal(await page.locator('li').count(), 1);
    await page.fill('#query', 'absent');
    assert.equal(await page.locator('li').count(), 0);
    await page.click('#clear');
    await load('invalid.md', 'bad', 'retained');
    assert.equal(await page.locator('li').count(), 2);
    await load('long.md', '- [ ] sample\n'.repeat(103));
    await page.click('#more');
    assert.equal(await page.locator('li').count(), 103);
    await load('large.md', '- [ ] t\n'.repeat(5001), '5,000');
    assert.deepEqual(errors, []);
    console.log('PASS Edge: desktop, narrow layout, filters, inert markup, indented fences, invalid retention, paging, bounds, no network');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
