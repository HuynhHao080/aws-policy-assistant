// Run only as a child of ss1_isolated_identity. Credentials are transient stdin data.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { closeSync, fsyncSync, openSync, writeSync } from 'node:fs';
import { createRequire } from 'node:module';
import { isAbsolute } from 'node:path';

export const questions = [
  'Khách hàng có bao nhiêu ngày để yêu cầu hoàn tiền theo chính sách chuẩn?',
  'Chính sách có bảo vệ thời trang không?',
];
const refusals = new Set([
  'Tôi chưa tìm thấy thông tin phù hợp trong tài liệu của bạn hoặc chính sách chung. Hãy chọn tài liệu đã xử lý và hỏi cụ thể hơn.',
  'Tôi không có đủ bằng chứng trong tài liệu để trả lời câu hỏi này.',
]);

export function checkBrowserAnswer(payload, index, documentId) {
  const citations = payload.citations;
  if (!Array.isArray(citations)) return false;
  if (index === 1) return payload.grounded === false && !citations.length && refusals.has(payload.answer);
  return payload.grounded === true && /\b30 ngày\b/.test(payload.answer ?? '') && citations.length > 0 &&
    citations.every(c => c.doc_id === documentId && c.page === 1 &&
      /\b30 ngày kể từ\s+ngày mua\b/i.test(c.excerpt ?? ''));
}

async function run(config) {
  const { origin, api, domain, journal, chromium, playwright, s3Hosts, users } = config;
  assert.equal(config.account, '308374654946');
  assert.match(origin, /^https:\/\/[a-z0-9]+\.cloudfront\.net$/);
  assert.match(api, /^https:\/\/[a-z0-9]+\.execute-api\.ap-southeast-1\.amazonaws\.com\/Prod$/);
  assert.match(domain, /^https:\/\/[a-z0-9-]+\.auth\.ap-southeast-1\.amazoncognito\.com$/);
  assert.ok([chromium, playwright, journal].every(isAbsolute));
  const pdf = Buffer.from(config.pdf_b64, 'base64');
  assert.equal(createHash('sha256').update(pdf).digest('hex'), config.sha256);
  const requirePackage = createRequire(import.meta.url);
  const browser = await requirePackage(playwright).chromium.launch({ executablePath: chromium });
  function log(event, data = {}) {
    const fd = openSync(journal, 'a');
    try {
      writeSync(fd, JSON.stringify({ time: Math.floor(Date.now() / 1000), event, ...data }) + '\n');
      fsyncSync(fd);
    } finally { closeSync(fd); }
  }
  const sent = { sessions: 0, uploads: 0, submits: 0, asks: 0 };
  const doc = { id: null };
  const apiOrigin = new URL(api).origin;
  const issuer = 'https://cognito-idp.ap-southeast-1.amazonaws.com/' + config.pool;
  function when(page, method, path, action) {
    return Promise.all([
      page.waitForResponse(response => new URL(response.url()).origin === apiOrigin &&
        new URL(response.url()).pathname === '/Prod' + path && response.request().method() === method),
      action(),
    ]).then(([response]) => response);
  }
  async function pageFor(index) {
    const [subject, username, password] = users[index];
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, serviceWorkers: 'block' });
    await context.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url()), method = request.method();
      if (url.origin === origin && method === 'GET') return route.continue();
      if (url.origin === domain && ['GET', 'POST', 'OPTIONS'].includes(method)) return route.continue();
      if (method === 'GET' && url.href === issuer + '/.well-known/jwks.json') return route.continue();
      if (url.protocol === 'https:' && s3Hosts.includes(url.hostname) && method === 'POST' &&
          index === 0 && doc.id && !sent.uploads && url.pathname === '/') {
        sent.uploads++;
        log('upload_intent', { doc: doc.id });
        return route.continue();
      }
      if (url.origin !== apiOrigin || !url.pathname.startsWith('/Prod/')) return route.abort();
      if (method === 'GET' || method === 'OPTIONS') return route.continue();
      if (index !== 0) return route.abort();
      const endpoint = url.pathname.slice(5);
      if (method === 'POST' && endpoint === '/documents/upload-session' && !sent.sessions) {
        sent.sessions++;
        // Observe the actual session receipt before the browser can send its one POST to S3.
        const response = await route.fetch({ maxRedirects: 0, maxRetries: 0 });
        if (response.status() !== 200) return route.fulfill({ response });
        const data = await response.json();
        if (!/^doc-[a-f0-9]{32}$/.test(data.doc_id) || data.require_version || data.upload_method !== 'POST' ||
            data.s3_key !== 'quarantine/' + data.doc_id + '/document') return route.abort();
        doc.id = data.doc_id;
        log('document_session', { doc: doc.id, subject, fixture: 'policy-standard.pdf', sha256: config.sha256, strict: false });
        return route.fulfill({ response });
      }
      if (method === 'POST' && endpoint === '/documents/submit' && sent.uploads === 1 && !sent.submits) {
        const body = request.postDataJSON();
        if (body?.doc_id !== doc.id || body.s3_key !== 'quarantine/' + doc.id + '/document') return route.abort();
        sent.submits++;
        return route.continue();
      }
      if (method === 'POST' && endpoint === '/ask' && sent.asks < questions.length) {
        const body = request.postDataJSON();
        if (body?.question !== questions[sent.asks] || body.source_scope !== 'documents' ||
            body.document_ids?.length !== 1 || body.document_ids[0] !== doc.id) return route.abort();
        sent.asks++;
        return route.continue();
      }
      return route.abort();
    });
    const page = await context.newPage();
    page.on('response', async response => {
      const url = new URL(response.url());
      if (index !== 0 || !doc.id || response.request().method() !== 'POST' ||
          url.protocol !== 'https:' || !s3Hosts.includes(url.hostname)) return;
      try {
        const headers = await response.allHeaders();
        const version = headers['x-amz-version-id'];
        if (response.ok() && version && version !== 'null') {
          log('upload_verified', { doc: doc.id, version, request_id: headers['x-amz-request-id'] });
        }
      } catch { log('browser_receipt_unavailable'); }
    });
    await page.goto(origin + '/');
    await page.locator('#guest-welcome').waitFor({ state: 'visible' });
    await page.locator('#auth-button').click();
    await page.waitForURL(u => u.origin === domain);
    await page.locator('input[name="username"]:visible').first().fill(username);
    await page.locator('input[name="password"]:visible').first().fill(password);
    await page.locator('button[type="submit"]:visible, input[type="submit"]:visible').first().click();
    await page.waitForURL(u => u.origin === origin);
    await page.waitForFunction(expected => document.querySelector('#account-label')?.textContent === expected, username);
    log('browser_authenticated', { alias: index === 0 ? 'a' : 'b' });
    return page;
  }
  try {
    let stage = 'auth';
    log('browser_step', { stage });
    const owner = await pageFor(0);
    const other = await pageFor(1);
    const nav = (page, key) => page.locator('#main-navigation [data-view="' + key + '"]').click();

    stage = 'legacy_upload';
    log('browser_step', { stage });
    await nav(owner, 'documents');
    await owner.locator('#pdf-file').setInputFiles({ name: 'policy-standard.pdf', mimeType: 'application/pdf', buffer: pdf });
    const created = await when(owner, 'POST', '/documents/submit', () => owner.locator('#upload-button').click());
    assert.ok(created.ok());
    assert.equal((await created.json()).doc_id, doc.id);
    await owner.locator('#upload-status').getByText('PDF đã sẵn sàng', { exact: false }).waitFor({ timeout: 210_000 });
    await owner.getByRole('button', { name: 'Xem văn bản', exact: true }).click();
    await owner.locator('#document-text-dialog').getByText(/30 ngày/).first().waitFor();
    await owner.locator('#close-document-text').click();
    await owner.getByRole('button', { name: 'Hỏi từ PDF này', exact: true }).click();
    await owner.waitForFunction(() => document.querySelector('#source-scope').value === 'documents');

    for (const [i, question] of questions.entries()) {
      log('browser_step', { stage: i ? 'refusal' : 'grounded_answer' });
      await owner.locator('#question').fill(question);
      const response = await when(owner, 'POST', '/ask', () => owner.locator('#ask-button').click());
      const body = await response.json();
      const pass = response.status() === 200 && checkBrowserAnswer(body, i, doc.id);
      log('browser_ask', { case: i ? 'E2' : 'F1', status: response.status(), passed: pass,
        grounded: typeof body.grounded === 'boolean' ? body.grounded : null,
        citation_pages: Array.isArray(body.citations) ? body.citations.slice(0, 8).map(c => Number(c.page) || null) : [],
        request_id: (await response.allHeaders())['x-amzn-requestid'] });
      assert.ok(pass);
      const answer = owner.locator('#answer-area');
      await answer.getByText(i ? 'Chưa đủ thông tin' : 'Có nguồn tham khảo', { exact: true }).waitFor();
      if (i) {
        assert.equal(await answer.locator('.citation-card').count(), 0);
      } else {
        await answer.locator('.citation-card').first().click();
        const preview = await when(owner, 'GET', '/documents/' + doc.id + '/text',
          () => owner.locator('#policy-dialog').getByRole('button', { name: 'Xem văn bản trang' }).click());
        assert.ok(preview.ok());
        assert.equal((await preview.json()).page, 1);
        await owner.locator('#document-citation-preview mark').filter({ hasText: /30 ngày/ }).first().waitFor();
        await owner.locator('#close-document-text').click();
      }
    }

    log('browser_step', { stage: 'history_isolation_logout' });
    await nav(owner, 'history');
    for (const q of questions) await owner.locator('#history-list').getByText(q, { exact: true }).waitFor();
    await nav(other, 'documents');
    await other.getByText('Chưa có tài liệu. Tải PDF đầu tiên của bạn ở phía trên.', { exact: true }).waitFor();
    await nav(other, 'history');
    await other.getByText('Chưa có cuộc hỏi đáp nào.', { exact: true }).waitFor();

    for (const width of [1280, 390, 320]) {
      await owner.setViewportSize({ width, height: 800 });
      assert.ok(await owner.evaluate(async () => {
        await document.fonts.ready;
        return document.documentElement.scrollWidth <= innerWidth;
      }));
    }
    await owner.locator('#auth-button').click();
    await owner.locator('#guest-welcome').waitFor({ state: 'visible' });
    assert.equal(await owner.locator('#account-label').textContent(), 'Khách');
    assert.equal(await owner.evaluate(() => Object.keys(sessionStorage).some(k => k.startsWith('oidc.'))), false);
    assert.deepEqual(sent, { sessions: 1, uploads: 1, submits: 1, asks: 2 });
    log('browser_verified', { sent, doc: doc.id });
  } finally {
    await browser.close();
  }
}

if (process.argv[1]?.endsWith('ss1_isolated_browser.mjs')) {
  try {
    let input = '';
    for await (const chunk of process.stdin) input += chunk;
    await run(JSON.parse(input));
  } catch {
    // Playwright errors can contain credentials or signed URLs.
    process.exitCode = 1;
  }
}
