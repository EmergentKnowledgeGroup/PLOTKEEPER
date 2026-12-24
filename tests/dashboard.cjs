// Disposable Edge test. All requests are intercepted; no installed service used.
const { chromium } = require('playwright-core');
const fs = require('node:fs');
const assert = require('node:assert/strict');
const path = require('node:path');
(async () => {
  const browser = await chromium.launch({ channel:'msedge', headless:true });
  try {
    const page = await browser.newPage({ viewport:{width:1280,height:860} });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    page.setDefaultTimeout(6000);
    const runs = ['First','Second'].map((title,i) => ({run_id: String(i+1), title, state:'OPEN', project_name:'Fixture'}));
    let release;
    const delayed = new Promise(resolve => release=resolve);
    const tasks = Array.from({length:1000}, (_, i) => ({task_id:`T${i}`, title:`Item ${i}`, status:'pending', workstream:'Regression', parent_task_id: i%2 ? `T${i-1}` : null}));
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== 'http://127.0.0.1:47831' || route.request().method() !== 'GET') return route.abort();
      if (url.pathname === '/api/runs') return route.fulfill({json:runs});
      if (/^\/api\/runs\/[12]$/.test(url.pathname)) {
        const id = Number(url.pathname.at(-1));
        if (id === 1) await delayed;
        return route.fulfill({json:{run:runs[id-1],tasks, reports:[{text:`Report ${id}`}]}});
      }
      const file = ({'/':'index.html','/web/app.js':'app.js','/web/styles.css':'styles.css'})[url.pathname];
      if (!file) return route.fulfill({status:404});
      return route.fulfill({path:path.join(process.env.PK_WEB || 'plotkeeper/web', file)});
    });
    await page.goto('http://127.0.0.1:47831/');
    const pick = async id => {
      await page.click('#run-picker-button');
      await page.click(`[data-run-id="${id}"]`);
    };
    const first = page.waitForRequest('**/api/runs/1');
    await pick(1); await first;
    await pick(2);
    await page.waitForSelector('.task-row');
    const finished = page.waitForResponse('**/api/runs/1');
    release(); await (await finished).finished();
    await page.waitForTimeout(150);
    assert.equal(await page.textContent('#run-goal'),'Second');
    assert.match(await page.textContent('#detail-reports'), /Report 2/);
    assert.equal(await page.locator('.task-row').count(),500);
    await page.click('[data-task-id="T1"]');
    assert.equal(await page.textContent('#detail-heading'),'Item 1');
    await page.fill('#task-filter','item 995');
    assert.equal(await page.locator('.task-row').count(),1);
    await page.click('.task-button');
    assert.equal(await page.textContent('#detail-heading'),'Item 995');
    runs.push({run_id:'3', title:'New arrival', state:'OPEN', project_name:'Fixture'});
    await page.click('#refresh');
    await page.waitForSelector('[data-run-id="3"]', {state:'attached'});
    await page.waitForSelector('#refresh:enabled');
    assert.equal(await page.inputValue('#run-selector'),'2');
    assert.equal(await page.textContent('#detail-heading'),'Item 995');
    assert.equal(await page.inputValue('#task-filter'),'item 995');
    for(const width of [1280,390]) {
      await page.setViewportSize({width,height:840});
      await page.evaluate(()=>window.scrollTo(0,0));
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth <= innerWidth));
      await page.screenshot({path:`../proof/edge-${width}.png`});
    }
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({edge:browser.version(), fixtureTasks:1000, delayedSelection:true, child:true, filter:true, widths:[1280,390],errors}));
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1});
