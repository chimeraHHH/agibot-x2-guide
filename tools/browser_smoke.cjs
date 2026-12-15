/** Optional end-to-end QA. Always start a disposable in-memory console. */
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const { spawn, execFileSync } = require('node:child_process');
const { createInterface } = require('node:readline');
const { once } = require('node:events');
const { join, resolve } = require('node:path');
const { readFileSync, existsSync } = require('node:fs');
const macChrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const root = resolve(__dirname, '..');

async function main() {
  const service = spawn(
    join(root, '.venv/bin/python'),
    [
      '-c',
      'from guide.api import serve; from guide.runtime import interpreter; serve(0,":memory:",' +
        (process.env.X2_TEST_MODEL ? 'interpreter()' : 'None') +
        ')',
    ],
    { cwd: root, stdio: ['ignore', 'pipe', 'inherit'] },
  );
  let browser;
  try {
    const stdout = createInterface({ input: service.stdout });
    const [line] = await once(stdout, 'line', { signal: AbortSignal.timeout(8000) });
    const url = line.match(/http:\/\/127\.0\.0\.1:\d+\//)[0];
    browser = await chromium.launch({
      headless: true,
      args: ['--enable-unsafe-swiftshader'],
      executablePath: process.env.CHROME_PATH || (existsSync(macChrome) ? macChrome : undefined),
    });
    const page = await browser.newPage({ viewport: { width: 1440, height: 940 } });
    page.setDefaultTimeout(18000);
    const issues = [];
    page.on('pageerror', (err) => issues.push(err.message));
    page.on('request', (req) => {
      if (!req.url().startsWith(url)) issues.push(req.url());
    });
    const click = (selector) => page.locator(selector).first().click();
    const contains = (sel, text) =>
      page.locator(sel).getByText(text, { exact: false }).first().waitFor();
    const say = async (text) => {
      await page.fill('#text', text);
      await page.press('#text', 'Enter');
      await page.waitForFunction(() => document.querySelector('#text').value === '');
    };
    await page.goto(url);
    await page.locator('#scenario option[value=shopping]').waitFor({ state: 'attached' });
    await click('#clockmode');
    await page.waitForFunction(() => document.querySelector('#scene').dataset.pose === '178,374');
    for (const view of ['entrance', 'aisle', 'lounge', 'accessories', 'follow', 'overview']) {
      await page.selectOption('#camera', view);
      await page.waitForFunction((v) => document.querySelector('#scene').dataset.view === v, view);
      assert(await page.locator('#scene').isVisible());
    }
    await click('#plan');
    await contains('#diagram', '玻璃橱窗');
    await click('#plan');
    if (process.env.X2_TEST_SPEECH) {
      assert(await page.locator('#importAudio').isVisible());
      await page.setInputFiles('#audioFile', join(root, 'artifacts/speech/03-input.aiff'));
      await page.waitForFunction(
        () => document.querySelector('#text').value.includes('洗手间'),
        undefined,
        { timeout: 45000 },
      );
      await contains('#messages', '等待顾客');
      await page.press('#text', 'Enter');
      await contains('#messages', '东侧');
      await click('[data-action=reset]');
      await contains('#messages', '等待顾客');
      console.log('PASS: local audio import, editable draft and submitted answer');
    }
    if (process.env.X2_TEST_MODEL) {
      await contains('#language', 'Qwen3');
      await say('请问哪儿能解个手？');
      await contains('#messages', '洗手间');
      await contains('#messages', 'Qwen3');
      await click('[data-action=reset]');
      await contains('#messages', '等待顾客');
    }
    console.log('PASS: 6 WebGL viewpoints, plan and initial robot pose');
    await click('[data-action=presence]');
    await contains('#messages', '欢迎');
    await say('服务台在哪');
    await click('button[data-say="西区"]');
    await contains('#messages', '西区服务台');
    await say('带我去服饰区');
    await click('#transport [data-action=confirm]');
    await click('[data-seconds="1"]');
    await contains('#clock', '00:00:01');
    await click('[data-key=obstacle]');
    await contains('#position', '移动锁定');
    await page.waitForFunction(() => document.querySelector('#scene').dataset.halted === 'true');
    assert.equal(await page.locator('#scene').getAttribute('data-pose'), '178,339');
    assert(await page.locator('#transport [data-action=resume]').isDisabled());
    await click('[data-key=obstacle]');
    await click('#transport [data-action=resume]');
    await contains('#position', '带路中');
    await click('[data-seconds="45"]');
    await contains('#position', '已到达');
    assert.equal(await page.locator('#scene').getAttribute('data-pose'), '178,110');
    await say('找店员');
    await click('nav [data-tab=inbox]');
    await click('#tickets [data-key=declined]');
    await click('#tickets [data-key=retry]');
    await click('#tickets [data-key=accepted]');
    await contains('#tickets', '已接单');
    await click('nav [data-tab=database]');
    await click('#edit');
    const sample = JSON.parse(await page.inputValue('#raw'));
    sample.catalog.items[0].price = -1;
    await page.fill('#raw', JSON.stringify(sample));
    await click('#save');
    await contains('#editor', '价格应为');
    sample.catalog.items[0].price = 888;
    await page.fill('#raw', JSON.stringify(sample));
    await click('#save');
    await contains('#goods', '888');
    await page.selectOption('#versions', '1');
    await click('#back');
    await contains('#version', 'V3');
    await contains('#goods', '699');
    await click('nav [data-tab=home]');
    await click('[data-action=reset]');
    await contains('#messages', '等待顾客');
    console.log('PASS: conversation, simulated motion, staff retry, publish and rollback');
    for (const key of [
      ...(process.env.X2_TEST_MODEL ? ['stylist'] : []),
      'shopping',
      'offline',
      'recover',
      'redirect',
    ]) {
      await page.selectOption('#scenario', key);
      await click('#play');
      await page.waitForFunction(() => document.querySelector('#scenario').disabled);
      await page.waitForFunction(() => !document.querySelector('#scenario').disabled, undefined, {
        timeout: 90000,
      });
      const notice = await page.locator('#toast').innerText();
      assert.match(notice, /演示完成/, key + ' ' + notice);
      console.log('PASS: ' + key);
    }
    await click('nav [data-tab=logs]');
    const [download] = await Promise.all([page.waitForEvent('download'), click('#logs a[download]')]);
    const records = JSON.parse(readFileSync(await download.path(), 'utf8'));
    const verified = execFileSync(join(root, 'sim'), ['verify', '--file', await download.path()], {
      encoding: 'utf8',
    });
    assert.match(verified, /复跑一致/);
    assert.equal(records.summary.tickets.accepted, process.env.X2_TEST_MODEL ? 4 : 3);
    assert.equal(records.summary.events.arrived, process.env.X2_TEST_MODEL ? 5 : 4);
    for (const width of [1280, 768, 390, 360]) {
      await page.setViewportSize({ width, height: 860 });
      for (const tab of ['logs', 'database', 'inbox', 'home']) {
        await click('nav [data-tab=' + tab + ']');
        const overflow = await page.evaluate(
          () => document.documentElement.scrollWidth - window.innerWidth,
        );
        assert(overflow <= 1, tab + ' overflow at ' + width + ': ' + overflow);
      }
    }
    await click('#queue');
    await contains('#queue', '等候 1');
    await click('[data-action=end]');
    await contains('#messages', '下一位');
    assert.deepEqual(issues, []);
    console.log('PASS: local export, responsive layouts, no browser errors or external requests');
  } finally {
    service.kill();
    if (browser) await browser.close();
  }
}
main().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
