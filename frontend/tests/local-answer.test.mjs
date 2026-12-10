import test from 'node:test';
import assert from 'node:assert/strict';
import { extractAnswer } from '../src/local-answer.js';

const deadline = 'Fictional repair requests can be submitted within 17 calendar days after fictional delivery.';
const irrelevant = 'Refund requests must be made within 30 days of purchase.';
const question = 'Trong bao nhiêu ngày kể từ lúc giao hàng có thể gửi yêu cầu sửa chữa?';
const payload = {question, source_scope:'documents', document_ids:['approved-pdf']};
const page = (doc_id, n, page_count, chunks) => ({doc_id, page:n, page_count, chunks, title:doc_id, extraction_version:'v1'});

test('answers in the requested PDF scope using an exact excerpt and the actual matching page', async () => {
  const calls = [];
  const result = await extractAnswer(async path => {
    calls.push(path);
    return path.endsWith('=1') ? page('approved-pdf',1,2,[irrelevant]) : page('approved-pdf',2,2,[deadline]);
  }, payload, {recentDocuments:[{doc_id:'unselected',status:'processed'}]});
  assert.deepEqual(calls,['/documents/approved-pdf/text?page=1','/documents/approved-pdf/text?page=2&extraction_version=v1']);
  assert.equal(result.answer,deadline);
  assert.equal(result.citations.length,1);
  assert.equal(result.citations[0].page,2);
  assert.equal(result.citations[0].excerpt,deadline);
  assert.equal(result.grounded,true);
});

test('a refund question does not match an unrelated repair passage just because both mention a request', async () => {
  const result = await extractAnswer(async () => page('approved-pdf',1,1,[deadline]),
    {...payload,question:'How can I submit a refund request?'});
  assert.equal(result.grounded,false);
  assert.deepEqual(result.citations,[]);
});

test('the selected policy version is read by effective date without reading private documents', async () => {
  const calls = [];
  const result = await extractAnswer(async path => {
    calls.push(path);
    return {policy_id:'repair', title:'Điều kiện sửa chữa', version_id:'v1', content_checksum:'pinned-checksum',
      content:'Yêu cầu sửa chữa trong 10 ngày sau khi giao hàng.'};
  }, {...payload, source_scope:'policies', document_ids:[], policy_id:'repair', effective_on:'2026-10-03'});
  assert.deepEqual(calls,['/policies/repair?effective_on=2026-10-03']);
  assert.equal(result.citations[0].policy_version_id,'v1');
  assert.equal(result.citations[0].source_checksum,'pinned-checksum');
  assert.equal(result.source_effective_on,'2026-10-03');
});

test('combined scope reads published policies and ready PDFs and labels the resulting sources', async () => {
  const calls = [];
  const result = await extractAnswer(async path => {
    calls.push(path);
    if (path.startsWith('/policies?')) {
      return {policies:[{policy_id:'published',current_version_id:'p1',title:'Điều khoản A',content:'Yêu cầu sửa chữa sau khi giao hàng phải kèm giấy bảo hành.'}]};
    }
    return page('approved-pdf',1,1,[deadline]);
  }, {...payload, source_scope:'all', document_ids:[]}, {recentDocuments:[
    {doc_id:'approved-pdf',status:'processed'},{doc_id:'pending',status:'pending'},
  ]});
  assert.deepEqual(calls,['/policies?browse=true&limit=30','/documents/approved-pdf/text?page=1']);
  assert.ok(result.citations.some(citation => citation.policy_id === 'published'));
  assert.ok(result.citations.some(citation => citation.doc_id === 'approved-pdf'));
});

test('reports incomplete source coverage when recent PDF page cap is reached', async () => {
  let documentReads = 0;
  const result = await extractAnswer(async path => {
    if (path.startsWith('/policies')) return {policies:[]};
    documentReads++;
    return page('approved-pdf', Number(new URL('http://localhost' + path).searchParams.get('page')), 31, []);
  }, {...payload, source_scope:'all', document_ids:[]}, {recentDocuments:[{doc_id:'approved-pdf',status:'processed'}]});
  assert.equal(documentReads,30);
  assert.equal(result.partial_sources,true);
  assert.equal(result.grounded,false);
});

test('follows the approved API authorization errors rather than reading a different source', async () => {
  await assert.rejects(extractAnswer(async () => {
    throw Object.assign(new Error('Denied'), {status:403});
  }, payload), {status:403});
});



test('the local reader skips an incomplete page and a page returned under a different version', async () => {
  const calls = [];
  const result = await extractAnswer(async path => {
    calls.push(path);
    if (path.endsWith('=1')) return {...page('approved-pdf',1,2,[deadline]), truncated:true};
    return {...page('approved-pdf',2,2,[deadline]), extraction_version:'different'};
  }, payload);
  assert.equal(calls[1], '/documents/approved-pdf/text?page=2&extraction_version=v1');
  assert.equal(result.partial_sources,true);
  assert.equal(result.grounded,false);
  assert.deepEqual(result.citations,[]);
});
