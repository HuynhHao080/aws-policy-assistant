import{test}from'node:test';
import assert from'node:assert/strict';
import{readFile}from'node:fs/promises';
import{fileURLToPath}from'node:url';
import path from'node:path';
import{build}from'esbuild';
import{JSDOM,VirtualConsole}from'jsdom';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'..');
const html=await readFile(path.join(root,'index.html'),'utf8');
const mockAuth=`export const Log={NONE:0,setLevel(){}};export class WebStorageStateStore{};export class UserManager{constructor(){this.events={addUserLoaded:fn=>window.__loadUser=user=>{window.__fixtureUser=user;fn(user);},addAccessTokenExpired:fn=>window.__expire=fn};}async getUser(){return window.__fixtureUser;}async signinSilent(){window.__renewAttempted=true;throw new Error('Renewal refused');}async signinRedirectCallback(){if(window.__callbackFailed)throw new Error('Expired callback');return window.__fixtureUser;}async removeUser(){window.__fixtureUser=null;}async revokeTokens(){}stopSilentRenew(){}async signinRedirect(options){window.__signInRequested=true;window.__signInOptions=options;}}`;
const built=await build({absWorkingDir:root,entryPoints:['src/main.js'],bundle:true,write:false,format:'iife',loader:{'.css':'empty'},plugins:[{name:'unit-auth-only',setup(b){b.onResolve({filter:/^oidc-client-ts$/},()=>({path:'unit-auth',namespace:'unit'}));b.onLoad({filter:/.*/,namespace:'unit'},()=>({contents:mockAuth,loader:'js'}));}}]});
const script=built.outputFiles[0].text;
const json=(body,status=200)=>({ok:status>=200&&status<300,status,json:async()=>body});
async function until(check){for(let i=0;i<120;i++){if(check())return;await new Promise(r=>setTimeout(r,2));}throw new Error('Timed out waiting for synthetic DOM state');}
const staffPermissions=['operations.read','policy.read','policy.edit','policy.publish','policy.review','support.read','support.edit','shop.read','shop.edit','shop.publish','quality.read','audit.read'];
const dashboardFixture={
 observed_at:'2026-11-16T12:00:00+00:00',window:{start_at:'2026-11-10T00:00:00+00:00'},
 catalogue:{total:12,published:8,draft:5,partial:true},
 documents:{active_total:3,completed_total:6,statuses:{pending:2,processing:1,ocr_pending:0,processed:5,failed:1},
  duration:{mean_seconds:30,median_seconds:20,sample_count:5},partial_statuses:['failed'],
  timeline:[{day:'2026-11-16',processed:5,failed:1}],failure_categories:{invalid_pdf:1},last_completion_at:null},
 ai:{month:'2026-11',saved_answers:4,average_response_ms:320,daily_limit_per_user:20,
  quota_reservations:[{month:'2026-10',count:null},{month:'2026-11',count:8}],model_id:'global.anthropic.claude-haiku-5-5'},
 health:{api:'responding',queue_depth:null,bedrock:null},retryable_failed_jobs:null,
};
async function fixture(t,{admin=false,permissions=admin?staffPermissions:[],guest=false,bootRejected=false,expired=false,view='assistant',callback=null,aiAvailable=true,override=()=>undefined,confirm=()=>false}={}){
 const errors=[];const vc=new VirtualConsole();vc.on('jsdomError',e=>errors.push(e.message));
 const dom=new JSDOM(html,{url:'https://ui.fixture.invalid/'+(callback?'?code=synthetic&state=synthetic':'')+'#'+view,runScripts:'outside-only',virtualConsole:vc});t.after(()=>dom.window.close());
 const w=dom.window;w.__fixtureUser=guest?null:{id_token:'unit-fixture-not-a-jwt',expired,profile:{sub:'synthetic-user'}};w.__callbackFailed=callback==='failed';if(callback&&w.__fixtureUser)w.__fixtureUser.state=callback;w.confirm=confirm;w.prompt=()=>null;w.scrollTo=options=>{w.__lastScroll=options;};
 w.HTMLDialogElement.prototype.showModal=function(){this.setAttribute('open','');};w.HTMLDialogElement.prototype.close=function(){this.removeAttribute('open');};
 const timer=w.setTimeout.bind(w);w.setTimeout=(fn,ms,...args)=>timer(fn,ms===2500?0:ms,...args);
 const calls=[];w.fetch=async(url,options={})=>{
  if(url==='./config.json')return json({apiBase:'https://api.fixture.invalid',clientId:'unit',userPoolId:'unit',region:'ap-southeast-1',authDomain:'https://auth.fixture.invalid'});
  const u=new URL(url);const key=u.pathname;calls.push({key,url:String(url),options});
  if(bootRejected&&key==='/me')return json({message:'Session rejected'},401);
  const custom=await override(key,options,w,u);if(custom!==undefined)return custom;
  if(key==='/me')return json({email:'unit@example.invalid',permissions,limits:{uploads_per_day:5,questions_per_day:20,tickets_per_day:5},ai_available:aiAvailable});
  if(key==='/shop')return json({configured:false,profile:null,published_at:null});
  if(key==='/documents')return json({documents:[],next_token:null});
  if(key==='/conversations')return json({conversations:[],next_token:null});
  if(key==='/policies')return json({policies:[],next_token:null});
  if(key==='/tickets'||key==='/admin/tickets')return json({tickets:[],next_token:null});
  if(key==='/admin/quality')return json({month:'2026-11',available_months:['2026-11','2026-10'],started_at:null,counts:{answers:0,grounded:0,refused:0,helpful:0,not_helpful:0,scope_all:0,scope_policies:0,scope_documents:0},citation_rate:null,helpful_rate:null,average_response_ms:null});
  if(key==='/admin/overview')return json({usage:{upload:0,question:0,ticket:0,request:1},limits:{uploads:300,questions:2000,tickets:200,requests:100000},model_configured:true,month:'2026-11'});
  if(key==='/admin/dashboard')return json(dashboardFixture);
  if(key==='/admin/policies')return json({policies:[],next_token:null});
  if(key==='/admin/audit')return json({events:[],next_token:null});
  if(key==='/admin/shop')return json({revision:null,current:null,draft:null,updated_at:null,published_at:null});
  throw new Error('Unexpected synthetic route '+key);
 };
 w.eval(script);await until(()=>guest?w.document.querySelector('#guest-welcome:not(.hidden)'):expired?w.__renewAttempted:bootRejected?calls.some(c=>c.key==='/me'):w.document.querySelector('#account-label').textContent==='unit@example.invalid');
 if(!guest&&!bootRejected&&!expired)await until(()=>calls.some(c=>c.key==='/shop'));await new Promise(r=>setTimeout(r,5));
 const $=id=>w.document.getElementById(id);return{w,$,calls,errors,click:id=>$(id).click(),nav:view=>w.document.querySelector(`nav [data-view="${view}"]`).click(),submit:id=>$(id).dispatchEvent(new w.Event('submit',{bubbles:true,cancelable:true}))};
}

test('guest welcome prevents private forms being interactive and directs sign-in without API calls',async t=>{const f=await fixture(t,{guest:true});assert.equal(f.$('guest-welcome').classList.contains('hidden'),false);assert.equal(f.$('question-form').hasAttribute('inert'),true);assert.equal(f.$('delete-account').disabled,true);f.click('guest-signin');await until(()=>f.w.__signInRequested);assert.equal(f.calls.length,0);assert.deepEqual(f.errors,[]);});
test('a rejected stored session returns to guest and can start sign-in again', async t => {
  const f = await fixture(t,{bootRejected:true,view:'documents'});
  await until(()=>f.$('notice').textContent.includes('hết hạn'));
  assert.equal(f.$('question-form').hasAttribute('inert'),true);
  assert.equal(f.w.__fixtureUser,null);
  f.click('guest-signin');
  await until(()=>f.w.__signInRequested);
  assert.deepEqual(f.calls.map(c=>c.key),['/me']);
});

test('a current API 401 clears signed-in data, unlike forbidden document access', async t => {
  let status=403;
  const f=await fixture(t,{view:'documents',override:key=>key==='/documents'?json({message:'Denied'},status):undefined});
  await until(()=>f.$('notice').textContent.includes('không có quyền'));
  assert.ok(f.w.__fixtureUser);
  status=401;
  f.click('refresh-documents');
  await until(()=>f.$('notice').textContent.includes('hết hạn'));
  assert.equal(f.w.__fixtureUser,null);
  assert.equal(f.$('question-form').hasAttribute('inert'),true);
  assert.equal(f.$('refresh-documents').disabled,true);
});

test('a denied old token does not clear a renewed session, and renewal cannot revive an expired session',async t=>{
  let release;
  let hold=false;
  const f=await fixture(t,{view:'documents',override:key=>{
    if(key==='/documents'&&hold)return new Promise(resolve=>{release=resolve;});
  }});
  await until(()=>f.calls.some(c=>c.key==='/documents'));
  hold=true;
  f.click('refresh-documents');
  await until(()=>release);
  const renewed={...f.w.__fixtureUser,id_token:'renewed-fixture'};
  f.w.__loadUser(renewed);
  release(json({message:'Old token rejected'},401));
  await until(()=>!f.$('refresh-documents').disabled);
  assert.equal(f.w.__fixtureUser,renewed);
  f.w.__expire();
  f.w.__loadUser(renewed);
  assert.equal(f.w.__fixtureUser,null);
  assert.equal(f.$('question-form').hasAttribute('inert'),true);
});

test('guest navigation is usable after a view request expires the session', async t=>{
  const f=await fixture(t,{view:'shop',override:key=>key==='/documents'?json({message:'Expired'},401):undefined});
  f.nav('documents');
  await until(()=>f.w.__fixtureUser===null);
  const tab=f.w.document.querySelector('nav [data-view="documents"]');
  await until(()=>!tab.disabled);
  f.nav('assistant');
  await until(()=>f.w.location.hash==='#assistant');
  f.nav('documents');
  await until(()=>f.w.location.hash==='#documents');
  assert.equal(f.$('refresh-documents').disabled,true);
});

test('expired startup state with refused renewal falls back to guest before a protected request',async t=>{
  const f=await fixture(t,{expired:true});
  await until(()=>f.w.__fixtureUser===null);
  assert.equal(f.calls.length,0);
  f.click('guest-signin');
  await until(()=>f.w.__signInRequested);
});
test('administrator tabs preserve form state and support keyboard navigation',async t=>{const f=await fixture(t,{admin:true,view:'admin'});await until(()=>f.calls.some(c=>c.key==='/admin/shop'));f.click('admin-tab-shop');assert.equal(f.$('admin-panel-shop').classList.contains('hidden'),false);const field=f.$('shop-shop_name');field.value='Unsent synthetic shop';field.dispatchEvent(new f.w.Event('input',{bubbles:true}));f.click('admin-tab-support');f.click('admin-tab-shop');assert.equal(field.value,'Unsent synthetic shop');f.$('admin-tab-shop').dispatchEvent(new f.w.KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}));assert.equal(f.$('admin-tab-quality').getAttribute('aria-selected'),'true');assert.deepEqual(f.errors,[]);});
test('customer cannot open administrator workspace via a direct hash',async t=>{const f=await fixture(t,{view:'admin'});await until(()=>f.$('view-label').textContent==='Tài khoản');assert.equal(f.w.location.hash,'#account');assert.equal(f.calls.some(c=>c.key.startsWith('/admin/')),false);});
test('support operators open the queue without fetching other administration areas', async t=>{
 const f=await fixture(t,{view:'admin',permissions:['support.read','support.edit']});
 await until(()=>f.calls.some(call=>call.key==='/admin/tickets'));
 assert.deepEqual(f.calls.filter(call=>call.key.startsWith('/admin/')).map(call=>call.key),['/admin/tickets']);
 assert.equal(f.$('admin-tab-support').getAttribute('aria-selected'),'true');
 for(const section of ['overview','policies','shop','quality','audit']){
  assert.equal(f.$('admin-tab-'+section).classList.contains('hidden'),true);
  assert.equal(f.$('admin-panel-'+section).classList.contains('hidden'),true);
 }
});
test('platform administrator sees usage without requesting enterprise analytics',async t=>{
 const f=await fixture(t,{view:'admin',permissions:['operations.read']});
 await until(()=>f.$('usage-overview').children.length>0);
 assert.equal(f.calls.some(call=>call.key==='/admin/dashboard'),false);
 assert.equal(f.$('intel-title').closest('section').classList.contains('hidden'),true);
});
test('organization dashboard shows bounded real values, handles failure, and refreshes the chosen UTC window',async t=>{
 let finish, count=0;
 const f=await fixture(t,{view:'admin',permissions:['operations.read','quality.read'],override:(key,options,w,url)=>{
  if(key!=='/admin/dashboard')return;
  count++;
  if(count===1)return new Promise(resolve=>{finish=resolve;});
  if(count===2)return json({message:'private upstream detail'},503);
  assert.equal(url.searchParams.get('days'),'14');
  return json(dashboardFixture);
 }});
 const dashboard=f.$('intel-title').closest('section');
 await until(()=>finish);
 assert.equal(dashboard.querySelector('[aria-busy]').getAttribute('aria-busy'),'true');
 finish(json(dashboardFixture));
 await until(()=>dashboard.querySelector('.intel-kpi'));
 assert.match(dashboard.textContent,/≥ 12/);
 assert.match(dashboard.textContent,/Chưa có dữ liệu/);
 assert.ok(dashboard.querySelector('meter'));
 assert.equal(f.calls.some(call=>call.key==='/admin/audit'),false);
 const range=dashboard.querySelector('select');
 range.value='14';
 range.dispatchEvent(new f.w.Event('change',{bubbles:true}));
 await until(()=>dashboard.textContent.includes('Chưa tải được dashboard'));
 assert.equal(dashboard.textContent.includes('private upstream detail'),false);
 f.click('refresh-admin');
 await until(()=>dashboard.querySelector('.intel-kpi'));
 assert.equal(dashboard.querySelector('[aria-busy]').getAttribute('aria-busy'),'false');
 assert.equal(count,3);
});
test('publishers can publish a saved draft with read-only fields and no audit request', async t=>{
 const fields={title:'Synthetic policy',category:'Support',content:'Synthetic content.',keywords:[]};
 const draft={policy_id:'AUTHZ',revision:'r1',publication_state:'draft',draft_state:'approved',draft:fields,current:null};
 const f=await fixture(t,{view:'admin',confirm:()=>true,permissions:['policy.read','policy.publish'],override:(key,options)=>{
  if(key==='/admin/policies')return json({policies:[{...draft,...fields}],next_token:null});
  if(key==='/admin/policies/AUTHZ'){
   if(options.method==='PATCH')return json({...draft,revision:'r2',publication_state:'published',current:fields,draft:null});
   return json(draft);
  }
 }});
 await until(()=>f.$('admin-policy-list').querySelector('button'));
 f.$('admin-policy-list').querySelector('button').click();
 await until(()=>!f.$('publish-policy').disabled);
 assert.equal(f.$('save-policy-draft').disabled,true);
 assert.equal(f.$('admin-policy-form').elements.title.readOnly,true);
 f.click('publish-policy');
 await until(()=>f.calls.some(call=>call.options.method==='PATCH'));
 await until(()=>f.$('notice').textContent.includes('Đã công bố'));
 assert.equal(f.calls.some(call=>call.key==='/admin/audit'),false);
});
for (const [label, body] of [['missing', {}], ['blank', {answer:'   '}]]) {
  test(`HTTP 200 with a ${label} answer retains the draft and clears busy state`, async t => {
    let respond;
    const f = await fixture(t, {
      override: key => key === '/ask' ? new Promise(resolve => { respond = resolve; }) : undefined,
    });
    const draft = '  Câu hỏi mẫu cần giữ lại  ';
    f.$('question').value = draft;
    f.submit('question-form');
    await until(() => respond);
    assert.equal(f.$('answer-area').getAttribute('aria-busy'), 'true');
    respond(json(body));

    await until(() => !f.$('ask-button').disabled);
    assert.equal(f.$('question').value, draft);
    assert.equal(f.$('answer-area').getAttribute('aria-busy'), 'false');
    assert.equal(f.$('ask-button').hasAttribute('aria-busy'), false);
    assert.match(f.$('answer-area').textContent, /Chưa nhận được câu trả lời/);
  });
}

test('invalid PDF-only question keeps the previous answer and draft without sending an AI request',async t=>{const f=await fixture(t);f.$('answer-area').textContent='Previous verified answer';f.$('question').value='Unsent question';f.$('source-scope').value='documents';f.submit('question-form');await until(()=>f.$('notice').textContent.includes('ít nhất'));assert.equal(f.$('answer-area').textContent,'Previous verified answer');assert.equal(f.$('question').value,'Unsent question');assert.equal(f.calls.some(c=>c.key==='/ask'),false);});
test('policy citations open full plaintext source in the current view',async t=>{const f=await fixture(t,{override:key=>key==='/ask'?json({answer:'Synthetic answer',grounded:true,source_scope:'policies',citations:[{source_id:'S1',title:'Synthetic policy',policy_id:'SYNTHETIC',policy_version_id:'exact',source_checksum:'sha',excerpt:'Source excerpt'}]}):key==='/policies/SYNTHETIC'?json({policy_id:'SYNTHETIC',version_id:'exact',version_number:1,content_checksum:'sha',title:'Synthetic policy',content:'<script>Plain text only</script>',category:'Test'}):undefined});f.$('question').value='Synthetic question';f.submit('question-form');await until(()=>f.$('answer-area').textContent.includes('Synthetic answer'));f.$('answer-area').querySelector('.citation-card').click();await until(()=>f.$('policy-dialog-content').textContent.includes('<script>Plain text only</script>'));assert.equal(f.$('policy-dialog').open,true);assert.ok(f.$('policy-dialog-content').textContent.includes('Source excerpt'));assert.equal(f.$('policy-dialog-content').querySelector('script'),null);assert.equal(f.$('answer-area').textContent.includes('Synthetic answer'),true);});
test('errors are visible inside an open support dialog and preserve the unsent reply',async t=>{const id='t-'+'0'.repeat(20)+'-'+'a'.repeat(32);const row={ticket_id:id,subject:'Synthetic ticket',status:'open',updated_at:'2026-11-04T00:00:00Z',message_count:1};const f=await fixture(t,{view:'support',override:(key,o)=>key==='/tickets'?json({tickets:[row],next_token:null}):key==='/tickets/'+id?(o.method==='PATCH'?json({message:'Synthetic conflict'},409):json({...row,revision:'v1',messages:[{role:'customer',body:'Test message',created_at:row.updated_at}],expires_at:2000000000})):undefined});await until(()=>f.$('ticket-list').querySelector('button'));f.$('ticket-list').querySelector('button').click();await until(()=>f.$('ticket-dialog').open);f.$('ticket-reply-message').value='Keep my reply';f.submit('ticket-reply-form');await until(()=>!f.$('ticket-dialog-notice').classList.contains('hidden'));assert.equal(f.$('ticket-dialog-notice').getAttribute('role'),'alert');assert.equal(f.$('ticket-reply-message').value,'Keep my reply');});
test('navigation maintains browser history and canceled logout preserves unsent work',async t=>{const f=await fixture(t);f.$('question').value='Unsent question';const length=f.w.history.length;f.nav('documents');await until(()=>f.w.location.hash==='#documents');assert.equal(f.w.history.length,length+1);f.w.history.back();await until(()=>f.w.location.hash==='#assistant'&&f.$('view-label').textContent==='Trợ lý chính sách');assert.equal(f.$('question').value,'Unsent question');f.click('auth-button');await new Promise(r=>setTimeout(r,5));assert.equal(f.$('account-label').textContent,'unit@example.invalid');assert.equal(f.$('question').value,'Unsent question');assert.equal(f.$('auth-button').disabled,false);});
test('a late document list cannot replace the latest refresh',async t=>{let first,reads=0;const f=await fixture(t,{override:key=>{if(key!=='/documents')return;reads++;if(reads===1)return new Promise(resolve=>first=resolve);return json({documents:[],next_token:null});}});await until(()=>first);f.nav('documents');await until(()=>reads===2);first(json({documents:[{doc_id:'old',title:'STALE PRIVATE TITLE',status:'processed'}],next_token:null}));await new Promise(r=>setTimeout(r,10));assert.equal(f.$('documents-list').textContent.includes('STALE PRIVATE TITLE'),false);});

test('failed PDF validation clears the loading claim and releases the upload control',async t=>{const f=await fixture(t,{view:'documents'});f.submit('upload-form');await until(()=>f.$('notice').textContent.includes('Chọn PDF'));assert.ok(f.$('upload-status').textContent.includes('Chưa xác nhận'));assert.equal(f.$('upload-button').disabled,false);assert.equal(f.$('upload-button').hasAttribute('aria-busy'),false);assert.equal(f.calls.some(c=>c.key==='/documents/upload-session'),false);});
test('PDF completion announces readiness after token-free storage upload',async t=>{const f=await fixture(t,{view:'documents',override:(key,o)=>key==='/documents/upload-session'?json({doc_id:'owned',s3_key:'quarantine/owned/document',upload_url:'https://storage.fixture.invalid/upload-object',upload_fields:{key:'quarantine/owned/document'}}):key==='/upload-object'?(assert.equal(o.headers?.Authorization,undefined),json({})):key==='/documents/submit'?json({doc_id:'owned',status:'pending'}):key==='/documents/owned/status'?json({title:'Synthetic PDF',status:'processed'}):undefined});Object.defineProperty(f.$('pdf-file'),'files',{configurable:true,value:[new f.w.File(['synthetic'],'test.pdf',{type:'application/pdf'})]});f.submit('upload-form');await until(()=>f.$('upload-status').textContent.includes('PDF đã sẵn sàng'));await until(()=>!f.$('upload-button').disabled);assert.ok(f.calls.some(c=>c.key==='/upload-object'));});
test('terminal processing failure is shown and manual refresh never submits a second time',async t=>{
  let failed=false;
  const f=await fixture(t,{view:'documents',override:(key)=>{
    if(key==='/documents/upload-session')return json({doc_id:'owned',s3_key:'quarantine/owned/document',upload_url:'https://storage.fixture.invalid/upload-object',upload_fields:{key:'quarantine/owned/document'}});
    if(key==='/upload-object')return json({});
    if(key==='/documents/submit')return json({doc_id:'owned',status:'pending'});
    if(key==='/documents/owned/status'){failed=true;return json({status:'failed',error_code:'ocr_no_text'});}
    if(key==='/documents'&&failed)return json({documents:[{doc_id:'owned',filename:'Scanned.pdf',status:'failed',error_code:'ocr_no_text'}]});
  }});
  Object.defineProperty(f.$('pdf-file'),'files',{value:[new f.w.File(['synthetic'],'test.pdf',{type:'application/pdf'})]});
  f.submit('upload-form');
  await until(()=>f.$('upload-status').textContent.includes('OCR không đọc được chữ'));
  await until(()=>f.$('documents-list').textContent.includes('Không xử lý được'));
  assert.doesNotMatch(f.$('documents-list').textContent,/Hỏi từ PDF này|Sẵn sàng/);
  const before=f.calls.filter(call=>call.key==='/documents').length;
  f.click('refresh-documents');
  await until(()=>f.calls.filter(call=>call.key==='/documents').length>before);
  assert.equal(f.calls.filter(call=>call.key==='/documents/submit').length,1);
});
for (const failingRefresh of [1, 2]) {
  test(`PDF status survives failed library refresh ${failingRefresh} after submit`, async t => {
    let submitted = false;
    let refreshes = 0;
    const f = await fixture(t, {view:'documents', override:(key, options) => {
      if (key === '/documents' && submitted && ++refreshes === failingRefresh) {
        return json({message:'Library temporarily unavailable'}, 503);
      }
      if (key === '/documents/upload-session') return json({
        doc_id:'owned', s3_key:'quarantine/owned/document',
        upload_url:'https://storage.fixture.invalid/upload-object',
        upload_fields:{key:'quarantine/owned/document'},
      });
      if (key === '/upload-object') return json({});
      if (key === '/documents/submit') {
        assert.deepEqual(JSON.parse(options.body), {doc_id:'owned', s3_key:'quarantine/owned/document'});
        submitted = true;
        return json({doc_id:'owned', status:'pending'});
      }
      if (key === '/documents/owned/status') return json({title:'Synthetic PDF', status:'processed'});
    }});
    Object.defineProperty(f.$('pdf-file'), 'files', {
      value:[new f.w.File(['synthetic'], 'test.pdf', {type:'application/pdf'})],
    });
    f.submit('upload-form');
    await until(() => submitted && !f.$('upload-button').disabled);
    assert.equal(f.calls.filter(call => call.key === '/documents/owned/status').length, 1);
    assert.equal(refreshes, 2);
    assert.match(f.$('upload-status').textContent, /PDF đã sẵn sàng/);
  });
}

test('PDF status arriving after session expiry does not restore a private filename',async t=>{let release;const f=await fixture(t,{view:'documents',override:key=>key==='/documents/upload-session'?json({doc_id:'owned',s3_key:'quarantine/owned/document',upload_url:'https://storage.fixture.invalid/upload-object',upload_fields:{key:'quarantine/owned/document'}}):key==='/upload-object'?json({}):key==='/documents/submit'?json({doc_id:'owned',status:'pending'}):key==='/documents/owned/status'?new Promise(resolve=>release=resolve):undefined});Object.defineProperty(f.$('pdf-file'),'files',{configurable:true,value:[new f.w.File(['synthetic'],'test.pdf',{type:'application/pdf'})]});f.submit('upload-form');await until(()=>release);f.$('policy-keyword').value='PRIVATE SEARCH';f.$('admin-ticket-order').value='PRIVATE ORDER';f.w.__expire();release(json({title:'PRIVATE SYNTHETIC FILENAME',status:'processed'}));await new Promise(r=>setTimeout(r,15));assert.equal(f.$('upload-status').textContent,'');assert.equal(f.$('policy-keyword').value,'');assert.equal(f.$('admin-ticket-order').value,'');assert.equal(f.$('document-count').textContent,'—');assert.equal(f.w.document.body.textContent.includes('PRIVATE SYNTHETIC FILENAME'),false);assert.equal(f.$('question-form').hasAttribute('inert'),true);});

test('unsaved administrator edits cancel page navigation without losing the form',async t=>{const f=await fixture(t,{admin:true,view:'admin'});await until(()=>f.calls.some(c=>c.key==='/admin/shop'));f.click('admin-tab-shop');f.$('shop-shop_name').value='Keep this draft';f.$('shop-shop_name').dispatchEvent(new f.w.Event('input',{bubbles:true}));f.nav('documents');await new Promise(r=>setTimeout(r,5));assert.equal(f.w.location.hash,'#admin');assert.equal(f.$('view-label').textContent,'Quản trị');assert.equal(f.$('shop-shop_name').value,'Keep this draft');});

test('answer feedback sends only structured fields and preserves revision across changes',async t=>{const id='2026-11-04T00:00:00+00:00#feedback';const sent=[];const f=await fixture(t,{override:(key,o)=>key==='/ask'?json({conversation_id:id,quality_version:1,quality_month:'2026-11',answer:'Synthetic answer',grounded:false,citations:[]}):key.endsWith('/feedback')?(sent.push(JSON.parse(o.body)),json({conversation_id:id,quality_month:'2026-11',feedback:{...JSON.parse(o.body),revision:'v'+sent.length,updated_at:'2026-11-04T00:00:0'+sent.length+'Z'}})):undefined});f.$('question').value='PRIVATE SYNTHETIC QUESTION';f.submit('question-form');await until(()=>f.$('answer-area').querySelector('.answer-feedback'));const box=f.$('answer-area').querySelector('.answer-feedback');box.querySelector('button').click();await until(()=>box.textContent.includes('Đã ghi nhận: hữu ích'));const buttons=box.querySelectorAll('button');buttons[1].click();box.querySelector('select').value='unclear';buttons[3].click();await until(()=>sent.length===2);assert.deepEqual(sent[0],{rating:'helpful',reason:null,expected_revision:null});assert.equal(sent[1].expected_revision,'v1');assert.equal(JSON.stringify(sent).includes('PRIVATE'),false);});
test('quality dashboard shows measured counts and changes the cohort month',async t=>{const f=await fixture(t,{admin:true,view:'admin',override:(key,o,w,u)=>key==='/admin/quality'?json({month:u.searchParams.get('month')||'2026-11',available_months:['2026-11','2026-10'],started_at:'2026-11-04T00:00:00Z',counts:{answers:4,grounded:3,refused:1,helpful:2,not_helpful:1,scope_all:2,scope_policies:1,scope_documents:1},citation_rate:75,helpful_rate:66.7,average_response_ms:1200}):undefined});await until(()=>f.$('quality-overview').textContent.includes('75%'));f.click('admin-tab-quality');assert.equal(f.$('admin-panel-quality').classList.contains('hidden'),false);assert.equal(f.$('export-quality').disabled,false);f.$('quality-month').value='2026-10';f.$('quality-month').dispatchEvent(new f.w.Event('change'));await until(()=>f.calls.some(c=>c.url.endsWith('?month=2026-10')));assert.equal(f.$('quality-month').value,'2026-10');});
test('policy validity fields load the saved window and reject an inverted draft locally',async t=>{
 const fields={title:'Synthetic refund',category:'Support',content:'DEMO refund policy',keywords:[],effective_from:'2026-11-06',effective_until:'2026-11-10'};
 const record={policy_id:'SYNTHETIC',revision:'rev-1',publication_state:'published',validity_state:'upcoming',current:fields,draft:null};
 const f=await fixture(t,{admin:true,view:'admin',override:(key,options)=>key==='/admin/policies'?json({policies:[{...record,...fields}],next_token:null}):key==='/admin/policies/SYNTHETIC'?json(record):undefined});
 await until(()=>f.$('admin-policy-list').querySelector('button'));
 assert.match(f.$('admin-policy-list').textContent,/Chưa tới ngày/);
 f.$('admin-policy-list').querySelector('button').click();await until(()=>f.$('policy-effective-from').value==='2026-11-06');
 assert.match(f.$('policy-window-preview').textContent,/UTC\+7/);
 f.$('policy-effective-until').value='2026-11-05';f.$('policy-effective-until').dispatchEvent(new f.w.Event('input',{bubbles:true}));
 assert.match(f.$('policy-window-preview').textContent,/không được trước/);
 f.submit('admin-policy-form');await until(()=>f.$('notice').textContent.includes('không được trước'));
 assert.equal(f.calls.some(c=>c.options.method==='PATCH'),false);assert.deepEqual(f.errors,[]);
});
test('admin validity filter is sent explicitly without discarding the open draft',async t=>{
 const f=await fixture(t,{admin:true,view:'admin'});await until(()=>f.calls.some(c=>c.key==='/admin/policies'));
 f.$('admin-policy-form').elements.title.value='Unsent policy';f.$('admin-policy-form').elements.title.dispatchEvent(new f.w.Event('input',{bubbles:true}));
 f.$('admin-policy-validity').value='expired';f.submit('admin-policy-search');
 await until(()=>f.calls.some(c=>c.url.includes('validity=expired')));
 assert.equal(f.$('admin-policy-form').elements.title.value,'Unsent policy');assert.deepEqual(f.errors,[]);
});
test('a corrupt imported policy window remains editable for repair',async t=>{
 const fields={title:'Synthetic legacy import',category:'Support',content:'DEMO policy',keywords:[],effective_until:'invalid'};
 const record={policy_id:'SYNTHETIC',revision:'rev-1',publication_state:'published',validity_state:'invalid',current:fields,draft:null};
 const f=await fixture(t,{admin:true,view:'admin',override:key=>key==='/admin/policies'?json({policies:[{...record,...fields}],next_token:null}):key==='/admin/policies/SYNTHETIC'?json(record):undefined});
 await until(()=>f.$('admin-policy-list').querySelector('button'));f.$('admin-policy-list').querySelector('button').click();
 await until(()=>f.$('admin-policy-form').elements.title.value===fields.title);
 assert.match(f.$('policy-live-validity').textContent,/không hợp lệ/);assert.equal(f.$('policy-effective-until').value,'');assert.deepEqual(f.errors,[]);
});
test('staff note save preserves a public draft and public reply preserves a private note draft',async t=>{
 const id='t-'+'0'.repeat(20)+'-'+'b'.repeat(32),route='/admin/tickets/customer/'+id;
 let record={ticket_id:id,owner_id:'customer',subject:'Synthetic case',status:'open',revision:'v1',updated_at:'2026-11-05T00:00:00Z',expires_at:2000000000,message_count:1,messages:[{role:'customer',body:'Shared request',created_at:'2026-11-05T00:00:00Z'}],assignment:'mine',assigned_to:'synthetic-user',internal_notes:[],internal_note_count:0,assignment_events:[]};
 const f=await fixture(t,{admin:true,view:'admin',override:(key,o)=>{
  if(key==='/admin/tickets')return json({tickets:[record],next_token:null});
  if(key===route){if(o.method==='PATCH'){const body=JSON.parse(o.body);if(body.action==='note')record={...record,revision:'v2',internal_notes:[{author:'synthetic-user',body:body.note,created_at:record.updated_at}],internal_note_count:1};else record={...record,revision:'v3',status:body.status};}return json(record);}
 }});
 await until(()=>f.$('admin-ticket-list').querySelector('button'));f.$('admin-ticket-list').querySelector('button').click();await until(()=>f.$('ticket-dialog').open);
 f.$('ticket-reply-message').value='Unsent public reply';f.$('ticket-note-text').value='PRIVATE INTERNAL NOTE';f.submit('ticket-note-form');
 await until(()=>f.$('ticket-internal-notes').textContent.includes('PRIVATE INTERNAL NOTE'));
 assert.equal(f.$('ticket-reply-message').value,'Unsent public reply');assert.equal(f.$('ticket-note-text').value,'');assert.equal(f.$('ticket-thread').textContent.includes('PRIVATE INTERNAL NOTE'),false);
 f.$('ticket-note-text').value='Unsent second internal note';f.submit('ticket-reply-form');await until(()=>f.calls.filter(c=>c.key===route&&c.options.method==='PATCH').length===2&&!f.$('send-ticket-reply').disabled);
 assert.equal(f.$('ticket-note-text').value,'Unsent second internal note');assert.equal(f.$('ticket-reply-message').value,'');assert.deepEqual(f.errors,[]);
});
test('private ticket drafts guard close/reload and session expiry clears internal content',async t=>{
 const id='t-'+'0'.repeat(20)+'-'+'c'.repeat(32),record={ticket_id:id,owner_id:'customer',subject:'Synthetic case',status:'open',revision:'v1',updated_at:'2026-11-05T00:00:00Z',expires_at:2000000000,message_count:1,messages:[],assignment:'mine',assigned_to:'synthetic-user',internal_notes:[{author:'synthetic-user',body:'PRIVATE STORED NOTE',created_at:'2026-11-05T00:00:00Z'}],internal_note_count:1,assignment_events:[]};
 const f=await fixture(t,{admin:true,view:'admin',override:key=>key==='/admin/tickets'?json({tickets:[record],next_token:null}):key==='/admin/tickets/customer/'+id?json(record):undefined});
 await until(()=>f.$('admin-ticket-list').querySelector('button'));f.$('admin-ticket-list').querySelector('button').click();await until(()=>f.$('ticket-dialog').open);
 f.$('ticket-note-text').value='UNSENT PRIVATE NOTE';f.click('close-ticket-dialog');assert.equal(f.$('ticket-dialog').open,true);
 const before=f.calls.length;f.click('reload-ticket');await new Promise(r=>setTimeout(r,5));assert.equal(f.calls.length,before);
 f.w.__expire();await until(()=>!f.$('ticket-dialog').open);
 assert.equal(f.$('ticket-note-text').value,'');assert.equal(f.$('ticket-internal-notes').textContent,'');assert.equal(f.$('ticket-assignment-label').textContent,'');assert.deepEqual(f.errors,[]);
});
test('assignment queue filter is explicit and does not discard an unsent internal note',async t=>{
 const f=await fixture(t,{admin:true,view:'admin'});await until(()=>f.calls.some(c=>c.key==='/admin/tickets'));
 f.$('ticket-note-text').value='Unsent staff draft';f.$('admin-ticket-assignee').value='mine';f.$('admin-ticket-assignee').dispatchEvent(new f.w.Event('change',{bubbles:true}));
 await until(()=>f.calls.some(c=>c.key==='/admin/tickets'&&c.url.includes('assignee=mine')));
 assert.equal(f.$('ticket-note-text').value,'Unsent staff draft');assert.deepEqual(f.errors,[]);
});
test('customer dialog has no staff note or assignment controls',async t=>{
 const id='t-'+'0'.repeat(20)+'-'+'d'.repeat(32),record={ticket_id:id,subject:'Customer request',status:'open',revision:'v1',updated_at:'2026-11-05T00:00:00Z',expires_at:2000000000,message_count:1,messages:[]};
 const f=await fixture(t,{view:'support',override:key=>key==='/tickets'?json({tickets:[record],next_token:null}):key==='/tickets/'+id?json(record):undefined});
 await until(()=>f.$('ticket-list').querySelector('button'));f.$('ticket-list').querySelector('button').click();await until(()=>f.$('ticket-dialog').open);
 assert.equal(f.$('ticket-staff-controls').classList.contains('hidden'),true);assert.equal(f.$('ticket-note-fields').disabled,true);assert.equal(f.$('claim-ticket').disabled,true);assert.equal(f.$('ticket-internal-notes').textContent,'');assert.deepEqual(f.errors,[]);
});

test('history keeps the original excerpt when its policy expires', async t => {
  const f = await fixture(t, {
    view: 'history',
    override: key => {
      if (key === '/conversations') return json({
        conversations: [{
          conversation_id: 'archived-policy-answer',
          created_at: '2026-11-04T00:00:00Z',
          question: 'Chính sách lúc đó là gì?',
          answer: 'Trả lời từ bản cũ',
          grounded: true,
          citations: [{source_id: 'S1', policy_id: 'ARCHIVED', title: 'Bảo hành', excerpt: 'Đoạn trích lúc hỏi'}],
        }],
      });
      if (key === '/policies/ARCHIVED') return json({message: 'Not found'}, 404);
    },
  });
  await until(() => f.$('history-list').querySelector('.citation-card'));
  f.$('history-list').querySelector('.citation-card').click();
  await until(() => f.$('policy-dialog-content').textContent.includes('không ghi mã phiên bản'));
  assert.equal(f.calls.some(call=>call.key==='/policies/ARCHIVED'),false);
  assert.equal(f.$('policy-dialog').open, true);
  assert.equal(f.$('policy-dialog-content').querySelector('blockquote').textContent, 'Đoạn trích lúc hỏi');
});

test('a citation refuses a successful response for a different policy version',async t=>{
  const f=await fixture(t,{override:(key,options,w,url)=>{
    if(key==='/ask')return json({answer:'Original answer',grounded:true,citations:[{
      source_id:'S1',policy_id:'RETURNS',policy_version_id:'original',source_checksum:'sha-original',
      title:'Đổi trả',excerpt:'Saved quotation',
    }]});
    if(key==='/policies/RETURNS'){
      assert.equal(url.searchParams.get('version_id'),'original');
      return json({policy_id:'RETURNS',version_id:'replacement',content_checksum:'sha-replacement',content:'Replacement text'});
    }
  }});
  f.$('question').value='What was the original policy?';
  f.submit('question-form');
  await until(()=>f.$('answer-area').querySelector('.citation-card'));
  f.$('answer-area').querySelector('.citation-card').click();
  const content=f.$('policy-dialog-content');
  await until(()=>content.textContent.includes('Không xác minh được phiên bản'));
  assert.match(content.textContent,/Saved quotation/);
  assert.doesNotMatch(content.textContent,/Replacement text/);
});

test('historical lookup carries the explicit business date into the question',async t=>{
  let payload;
  const policy={policy_id:'RETURNS',title:'Returns',category:'Support',content:'Current policy'};
  const f=await fixture(t,{view:'policy/RETURNS',override:(key,options,w,url)=>{
    if(key==='/policies/RETURNS'){
      const day=url.searchParams.get('effective_on');
      return json(day?{...policy,version_id:'earlier',version_number:1,content:'Historical policy'}:policy);
    }
    if(key==='/ask'){
      payload=JSON.parse(options.body);
      return json({answer:'Historical answer',citations:[],source_policy_id:'RETURNS',source_effective_on:payload.effective_on});
    }
  }});
  const panel=f.$('policy-dialog-content');
  await until(()=>panel.querySelector('input[type=date]'));
  const day=panel.querySelector('input[type=date]');
  day.value='2026-04-10';
  day.form.dispatchEvent(new f.w.Event('submit',{bubbles:true,cancelable:true}));
  await until(()=>panel.textContent.includes('Historical policy'));
  [...panel.querySelectorAll('button')].find(button=>button.textContent==='Hỏi theo ngày này').click();
  await until(()=>f.w.document.querySelector('.followup-context:not(.hidden)')?.textContent.includes('2026-04-10'));
  f.$('question').value='What applied then?';
  f.submit('question-form');
  await until(()=>payload);
  assert.equal(payload.source_scope,'policies');
  assert.equal(payload.policy_id,'RETURNS');
  assert.equal(payload.effective_on,'2026-04-10');
});

test('policy approver scans a saved draft and records a reasoned human decision',async t=>{
  const fields={title:'Synthetic draft',category:'Rules',content:'Limit: 10 %'};
  const record={policy_id:'CONFLICT',revision:'draft-rev',publication_state:'draft',
    draft_version_id:'draft-v1',draft:fields,current:null};
  const row={id:'finding-a',kind:'numeric',status:'pending',overlap_from:'2026-11-16',
    draft:{policy_id:'CONFLICT',version_id:'draft-v1',title:'Draft',line:1,excerpt:'Limit: 10 %'},
    published:{policy_id:'LIVE',version_id:'live-v1',checksum:'pinned-checksum',title:'Published',line:2,excerpt:'Limit: 20 %'}};
  let decision,attempts=0;
  const f=await fixture(t,{view:'admin',permissions:['policy.read','policy.review','policy.conflict.read','policy.conflict.review'],
    override:(path,options,window,url)=>{
      if(path==='/admin/policies')return json({policies:[{...record,...fields}],next_token:null});
      if(path==='/admin/policies/CONFLICT')return json(record);
      if(path==='/admin/policies/LIVE'&&url.searchParams.get('version_id')==='live-v1')return json({policy_id:'LIVE',version_id:'live-v1',
        content_checksum:'pinned-checksum',title:'Published snapshot',content:'Conditions\nLimit: 20 %'});
      if(path==='/admin/policies/CONFLICT/conflicts'){
        if(options.method==='POST'){
          assert.deepEqual(JSON.parse(options.body),{expected_revision:'draft-rev'});
          return json({draft_version_id:'draft-v1',revision:'run-a',checked_policies:1,findings:[row]});
        }
        if(options.method==='PATCH'){
          decision=JSON.parse(options.body);
          if(++attempts===1)return json({message:'Conflict'},409);
          return json({draft_version_id:'draft-v1',revision:'run-b',checked_policies:1,
            findings:[{...row,status:'confirmed',review:{reason:decision.reason}}]});
        }
      }
    }});
  await until(()=>f.$('admin-policy-list').querySelector('button'));
  f.$('admin-policy-list').querySelector('button').click();
  const visibleButton=label=>[...f.w.document.querySelectorAll('button')].find(button=>
    button.textContent===label&&!button.disabled&&!button.closest('.hidden'));
  await until(()=>visibleButton('Quét xung đột'));
  visibleButton('Quét xung đột').click();
  await until(()=>visibleButton('Xác nhận xung đột'));
  visibleButton('Mở phiên bản đối chiếu').click();
  await until(()=>f.$('policy-dialog-content').textContent.includes('Published snapshot'));
  assert.match(f.$('policy-dialog-content').textContent,/Dòng 2 trong phiên bản live-v1/);
  f.$('policy-dialog').close();
  const article=visibleButton('Xác nhận xung đột').closest('article');
  article.querySelector('textarea').value='Checked exact policy evidence';
  visibleButton('Xác nhận xung đột').click();
  await until(()=>f.w.document.body.textContent.includes('Chứng cứ hoặc hồ sơ đã thay đổi'));
  assert.equal(article.querySelector('textarea').value,'Checked exact policy evidence');
  visibleButton('Xác nhận xung đột').click();
  await until(()=>f.w.document.body.textContent.includes('Đã xác nhận'));
  assert.deepEqual(decision,{finding_id:'finding-a',expected_revision:'run-a',decision:'confirm',reason:'Checked exact policy evidence'});
});

test('analysis workspace renders persisted progress and a cited operational report', async t => {
  const id='a'.repeat(32);
  const version='v000000000001-'+'b'.repeat(32);
  const stages=['REQUESTED','AUTHORIZED','RETRIEVING','ANALYZING','VERIFYING','REPORTING','COMPLETED'];
  const row=stage=>({execution_id:id,state:stages[stage],revision:'r'+stage,resumable:stage<6,in_flight:false,
    started_at:'2026-11-16T00:00:00Z',policy_id:'POL-FIXTURE',draft_version_id:version,
    steps:Array.from({length:stage},(_,i)=>({state:stages[i],agents:['supervisor'],attempt:1,outcome:'succeeded'})),
    ...(stage===6?{report_ref:'/admin/analysis/'+id+'/report'}:{})});
  const ref={policy_id:'POL-PUBLISHED',scope:'published',line:2,version_id:version};
  let release, attempt=0;
  const original={...ref,excerpt:'Thời hạn hiện tại'};
  const finding={id:'c'.repeat(32),kind:'numeric',status:'pending',draft:{...ref,scope:'draft',policy_id:'POL-FIXTURE'},
    published:ref,risk:{severity:'medium',processes:['refunds']}};
  const f=await fixture(t,{view:'admin',permissions:['analysis.run','compliance.queue','compliance.read','compliance.create'],override:(key,options)=>{
    if(key==='/admin/analysis'){
      if(options.method==='POST'){
        const data=JSON.parse(options.body);
        assert.equal(data.workflow,'draft_impact');
        assert.equal(data.policy_id,'POL-FIXTURE');
        assert.match(data.idempotency_key,/^[a-z0-9-]{36}$/);
        assert.equal(data.classify,false);
        return json(row(0));
      }
      return json({executions:attempt===6?[row(attempt)]:[],next_token:null,classification_available:false});
    }
    if(key==='/admin/analysis/'+id+'/advance'){
      assert.deepEqual(JSON.parse(options.body),{expected_revision:'r'+attempt});
      attempt++;
      if(attempt===1)return new Promise(resolve=>{release=()=>resolve(json(row(1)));});
      return json(row(attempt));
    }
    if(key==='/admin/analysis/'+id+'/report'){
      return json({execution_id:id,report:{effective_on:'2026-11-16',sources:[ref],risk_counts:{high:0,medium:1,low:0},
        findings:[finding]}});
    }
    if(key==='/admin/compliance/cases'){
      if(options.method!=='POST')return json({cases:[],next_token:null});
      assert.deepEqual(JSON.parse(options.body),{source:'analysis',execution_id:id,finding_id:finding.id});
      return json({case_id:finding.id,state:'OPEN',policy_id:'POL-FIXTURE',reviewer:null,revision:'case-r1',
        finding:{draft:{...original,policy_id:'POL-FIXTURE'},published:original},tasks:[],viewer:{}});
    }
  }});
  const panel=f.$('admin-panel-analysis');
  await until(()=>f.calls.some(call=>call.key==='/admin/analysis'));
  panel.querySelector('input').value='POL-FIXTURE';
  panel.querySelector('form').dispatchEvent(new f.w.Event('submit',{bubbles:true,cancelable:true}));
  await until(()=>release);
  assert.match(panel.textContent,/Kiểm tra yêu cầu/);
  assert.equal(panel.querySelector('progress').value,0);
  release();
  await until(()=>panel.textContent.includes('Báo cáo tác động'));
  assert.equal(panel.querySelector('progress').value,6);
  assert.match(panel.textContent,/Chờ người duyệt/);
  assert.match(panel.textContent,/Bản công bố · POL-PUBLISHED · dòng 2/);
  assert.match(panel.textContent,/Quy trình liên quan · Hoàn tiền/);
  assert.equal(attempt,6);
  [...panel.querySelectorAll('button')].find(btn=>btn.textContent==='Mở hồ sơ tuân thủ').click();
  await until(()=>f.$('admin-panel-compliance').textContent.includes('Hồ sơ · POL-FIXTURE'));
  assert.equal(f.$('admin-tab-compliance').getAttribute('aria-selected'),'true');
});

test('compliance reviewer claims an unassigned case and records a reasoned decision', async t => {
  const id='e'.repeat(32);
  const ref={policy_id:'POL-CASE',version_id:'v-fixture',line:1,excerpt:'Giới hạn 30 ngày'};
  const actions=[];
  let row={case_id:id,state:'OPEN',kind:'numeric',policy_id:'POL-CASE',revision:'r0',reviewer:null,
    finding:{draft:ref,published:{...ref,policy_id:'POL-LIVE'}},tasks:[],
    viewer:{can_claim_review:true,reviewer:false}};
  const f=await fixture(t,{view:'admin',permissions:['compliance.queue','compliance.read','compliance.review'],override:(key,options)=>{
    if(key==='/admin/compliance/cases')return json({cases:[row],next_token:null});
    if(key==='/admin/compliance/cases/'+id){
      if(options.method==='PATCH'){
        const data=JSON.parse(options.body);
        actions.push(data);
        assert.equal(data.expected_revision,row.revision);
        if(data.action==='claim_review')row={...row,state:'IN_REVIEW',revision:'r1',reviewer:'synthetic-user',
          viewer:{can_claim_review:false,reviewer:true}};
        if(data.action==='decide')row={...row,state:'REMEDIATING',revision:'r2',decision:{outcome:data.decision,reason:data.reason}};
      }
      return json(row);
    }
  }});
  const panel=f.$('admin-panel-compliance');
  const find=label=>[...panel.querySelectorAll('button')].find(btn=>btn.textContent===label);
  await until(()=>find('POL-CASE · Ngưỡng định lượng · Chờ phân công'));
  find('POL-CASE · Ngưỡng định lượng · Chờ phân công').click();
  await until(()=>find('Nhận thẩm định'));
  find('Nhận thẩm định').click();
  await until(()=>find('Xác nhận phát hiện'));
  const form=find('Xác nhận phát hiện').closest('form');
  form.querySelector('textarea').value='Đã xác minh chênh lệch.';
  form.dispatchEvent(new f.w.Event('submit',{bubbles:true,cancelable:true}));
  await until(()=>find('Tạo việc khắc phục'));
  assert.deepEqual(actions,[{action:'claim_review',expected_revision:'r0'},
    {action:'decide',expected_revision:'r1',decision:'confirm',reason:'Đã xác minh chênh lệch.'}]);
});

test('compliance auditor opens only the redacted case event report',async t=>{
  const id='f'.repeat(32);
  const row={case_id:id,state:'RESOLVED',kind:'numeric',policy_id:'POL-AUDIT'};
  const f=await fixture(t,{view:'admin',permissions:['compliance.queue','compliance.audit'],override:(key)=>{
    if(key==='/admin/compliance/cases')return json({cases:[row],next_token:null});
    if(key==='/admin/compliance/cases/'+id+'/audit')return json({case:row,evidence:[],remediation:[],next_token:null,
      events:[{event_id:'000000000001',action:'opened',at:'2026-11-17T00:00:00Z',actor:'fixture-editor'}]});
  }});
  const panel=f.$('admin-panel-compliance');
  await until(()=>[...panel.querySelectorAll('button')].some(btn=>btn.textContent.startsWith('POL-AUDIT')));
  [...panel.querySelectorAll('button')].find(btn=>btn.textContent.startsWith('POL-AUDIT')).click();
  await until(()=>panel.textContent.includes('Báo cáo kiểm toán · POL-AUDIT'));
  assert.match(panel.textContent,/Mở hồ sơ/);
  assert.equal(f.calls.some(call=>call.key==='/admin/compliance/cases/'+id),false);
});

test('compliance manager sees partial backlog and reassigns only an eligible reviewer',async t=>{
  const id='a'.repeat(32), root='/admin/compliance/cases', path=root+'/'+id+'/operations';
  let selected={case_id:id,state:'IN_REVIEW',kind:'numeric',policy_id:'OPS-CASE',revision:'r1',reviewer:'old-reviewer'};
  const calls=[];
  const f=await fixture(t,{view:'admin',permissions:['compliance.queue','compliance.operate','compliance.reassign'],
    override:(key,options)=>{
      if(key===root)return json({cases:[selected],next_token:null});
      if(key==='/admin/compliance/operations')return json({coverage:{complete:false,evaluated:1,limit:50,deadline_data_complete:false},
        open:1,awaiting_assignment:0,awaiting_review:1,overdue_cases:1,overdue_tasks:0,missing_deadlines:1,
        average_resolution_hours:null,by_severity:{medium:1},by_owner:{'old-reviewer':1},aging_days:{'2–6':1},
        retention:{active:1},escalations:[],open_escalations:0});
      if(key===path){
        if(options.method==='POST'){
          const body=JSON.parse(options.body); calls.push(body);
          return json({eligibility:body.reviewer==='rejected'?'role_missing':'eligible'});
        }
        if(options.method==='PATCH'){
          const body=JSON.parse(options.body);calls.push(body);
          assert.equal(body.expected_revision,'r1');
          selected={...selected,revision:'r2',reviewer:body.reviewer};
        }
        return json({case:selected,severity:'medium',deadlines:{age_days:5,overdue:true,tasks:[]},escalations:[],
          retention:{status:'active',class_eligible_at:{cases:null}}});
      }
      if(key===path+'/history')return json({events:[{action:'reassign',actor:'manager',at:'2026-11-17T00:00:00Z',
        previous_reviewer:'old-reviewer',new_reviewer:selected.reviewer,reason:'Bàn giao ca'}],next_token:null});
    }});
  const panel=f.$('admin-panel-compliance');
  const find=label=>[...panel.querySelectorAll('button')].find(button=>button.textContent===label);
  await until(()=>panel.textContent.includes('Số liệu một phần')&&find('OPS-CASE · Ngưỡng định lượng · Đang thẩm định'));
  find('OPS-CASE · Ngưỡng định lượng · Đang thẩm định').click();
  await until(()=>find('Kiểm tra điều kiện người duyệt'));
  const input=panel.querySelector('input');
  function enter(value){input.value=value;input.dispatchEvent(new f.w.Event('input'));}
  enter('rejected');
  find('Kiểm tra điều kiện người duyệt').click();
  await until(()=>panel.textContent.includes('thiếu nhóm Policy Approver'));
  const form=find('Lưu chuyển giao').closest('form');
  form.querySelector('textarea').value='Bàn giao ca';
  form.dispatchEvent(new f.w.Event('submit',{bubbles:true,cancelable:true}));
  assert.equal(calls.length,1);
  enter('new-reviewer');
  find('Kiểm tra điều kiện người duyệt').click();
  await until(()=>panel.textContent.includes('Đủ điều kiện trong Cognito'));
  form.dispatchEvent(new f.w.Event('submit',{bubbles:true,cancelable:true}));
  await until(()=>panel.textContent.includes('OPS-CASE · new-reviewer'));
  assert.deepEqual(calls.at(-1),{action:'reassign',expected_revision:'r1',reviewer:'new-reviewer',reason:'Bàn giao ca'});
  find('Xem lịch sử vận hành').click();
  await until(()=>panel.textContent.includes('old-reviewer → new-reviewer'));
  assert.equal(f.calls.some(call=>call.key===root+'/'+id),false);
});

test('compliance auditor sets a legal hold with the current case revision',async t=>{
  const id='b'.repeat(32), root='/admin/compliance/cases', detail=root+'/'+id;
  const row={case_id:id,state:'DISMISSED',policy_id:'OPS-HOLD',kind:'date',revision:'r1'};
  let held=false;
  const f=await fixture(t,{view:'admin',permissions:['compliance.queue','compliance.operate','compliance.retention','compliance.audit'],
    override:(key,options)=>{
      if(key===root)return json({cases:[row],next_token:null});
      if(key===detail+'/audit')return json({case:row,evidence:[],remediation:[],events:[],next_token:null});
      if(key===detail+'/operations'){
        if(options.method==='PATCH'){
          assert.deepEqual(JSON.parse(options.body),{action:'set_hold',expected_revision:'r1',reason:'Bảo toàn chứng cứ'});
          held=true;
        }
        return json({case:row,severity:'none',deadlines:{age_days:null,overdue:false,tasks:[]},escalations:[],
          retention:{status:held?'held':'eligible',legal_hold:held?{at:'2026-11-17T00:00:00Z'}:null,class_eligible_at:{}}});
      }
    }});
  const panel=f.$('admin-panel-compliance');
  const find=label=>[...panel.querySelectorAll('button')].find(button=>button.textContent===label);
  await until(()=>find('OPS-HOLD · Mốc ngày · Đã bác bỏ'));
  find('OPS-HOLD · Mốc ngày · Đã bác bỏ').click();
  await until(()=>find('Đặt bảo lưu'));
  const form=find('Đặt bảo lưu').closest('form');
  form.querySelector('textarea').value='Bảo toàn chứng cứ';
  form.dispatchEvent(new f.w.Event('submit',{bubbles:true,cancelable:true}));
  await until(()=>panel.textContent.includes('Đang bảo lưu'));
  assert.equal(find('Đánh dấu lưu trữ'),undefined);
});

test('selecting another analysis cannot cancel the previous execution while loading', async t => {
  const first = {execution_id:'a'.repeat(32), state:'REQUESTED', revision:'r0', resumable:true,
    in_flight:false, policy_id:'POL-A', draft_version_id:'saved-draft', steps:[], warnings:[]};
  const second = {...first, execution_id:'b'.repeat(32), policy_id:'POL-B'};
  let release;
  const f = await fixture(t, {view:'admin', permissions:['analysis.run'], override:key => {
    if (key === '/admin/analysis') return json({
      executions:[first, second], classification_available:false, next_token:null,
    });
    if (key === '/admin/analysis/' + first.execution_id) return json(first);
    if (key === '/admin/analysis/' + second.execution_id) return new Promise(resolve => { release = resolve; });
    if (key.endsWith('/cancel')) {
      const execution = key.includes(second.execution_id) ? second : first;
      return json({...execution, state:'CANCELLED', resumable:false});
    }
  }});
  const panel = f.$('admin-panel-analysis');
  const findButton = label => [...panel.querySelectorAll('button')].find(btn => btn.textContent.startsWith(label));
  await until(() => findButton('POL-A'));
  findButton('POL-A').click();
  const cancel = findButton('Hủy lần phân tích');
  await until(() => !cancel.disabled && panel.querySelector('.policy-badge')?.textContent.startsWith('POL-A'));
  findButton('POL-B').click();
  await until(() => release);
  cancel.click();
  await new Promise(resolve => setTimeout(resolve, 0));
  release(json(second));

  assert.deepEqual(f.calls.filter(call => call.key.endsWith('/cancel')), []);
  await until(() => !cancel.disabled && panel.querySelector('.policy-badge')?.textContent.startsWith('POL-B'));
  cancel.click();
  await until(() => panel.querySelector('.policy-badge')?.textContent.includes('Đã hủy'));
  assert.deepEqual(f.calls.filter(call => call.key.endsWith('/cancel')).map(call => call.key),
    ['/admin/analysis/' + second.execution_id + '/cancel']);
});

test('analysis cancellation fences an in-flight step and exposes only server state', async t => {
  const id='c'.repeat(32);
  let release;
  const initial={execution_id:id,state:'REQUESTED',revision:'r0',resumable:true,in_flight:false,
    policy_id:'POL-CANCEL',draft_version_id:'saved-draft',steps:[],warnings:[]};
  const f=await fixture(t,{view:'admin',permissions:['analysis.run'],override:(key,options)=>{
    if(key==='/admin/analysis')return options.method==='POST'?json(initial):
      json({executions:[],classification_available:false,next_token:null});
    if(key.endsWith('/advance'))return new Promise(resolve=>{release=resolve;});
    if(key.endsWith('/cancel'))return json({...initial,state:'CANCELLED',resumable:false});
  }});
  const panel=f.$('admin-panel-analysis'), form=panel.querySelector('form');
  await until(()=>f.calls.some(call=>call.key==='/admin/analysis'));
  form.querySelector('input').value='POL-CANCEL';
  form.dispatchEvent(new f.w.Event('submit',{bubbles:true,cancelable:true}));
  await until(()=>release);
  [...panel.querySelectorAll('button')].find(btn=>btn.textContent==='Hủy lần phân tích').click();
  await until(()=>panel.textContent.includes('Đã hủy'));
  release(json({...initial,state:'AUTHORIZED',revision:'r1'}));
  await new Promise(resolve=>setTimeout(resolve,15));
  assert.match(panel.textContent,/Đã hủy/);
  assert.equal(f.calls.filter(call=>call.key.endsWith('/advance')).length,1);
  assert.equal(form.querySelector('[type="submit"]').disabled,false);
});

test('PDF citation displays its page and excerpt even when the original PDF is unavailable', async t => {
  const f = await fixture(t, {
    override: key => {
      if (key === '/ask') return json({
        answer: 'Synthetic PDF answer',
        grounded: true,
        citations: [{source_id: 'S1', doc_id: 'owned', document_source_version:'s3-pin', title: 'Hướng dẫn', page: 3, excerpt: 'Nội dung trang 3'}],
      });
      if (key === '/documents/owned/download') return json({message: 'Not found'}, 404);
    },
  });
  f.$('question').value = 'Tìm thông tin trong PDF';
  f.submit('question-form');
  await until(() => f.$('answer-area').querySelector('.citation-card'));
  f.$('answer-area').querySelector('.citation-card').click();
  await until(() => f.$('policy-dialog').open);
  assert.match(f.$('policy-dialog-title').textContent, /Trang 3/);
  assert.equal(f.calls.some(call => call.key.endsWith('/download')), false);
  [...f.$('policy-dialog-content').querySelectorAll('button')].find(b => b.textContent === 'Tải PDF gốc').click();
  await until(() => f.$('policy-dialog-content').textContent.includes('không còn truy cập'));
  assert.equal(f.$('policy-dialog-content').querySelector('blockquote').textContent, 'Nội dung trang 3');
});

test('an answer arriving late preserves the next question being composed', async t => {
  let respond;
  const f = await fixture(t, {
    override: key => key === '/ask' ? new Promise(resolve => { respond = resolve; }) : undefined,
  });
  f.$('question').value = 'Câu đầu tiên';
  f.submit('question-form');
  await until(() => respond);
  f.$('question').value = 'Câu đang soạn';
  f.$('question').dispatchEvent(new f.w.Event('input', {bubbles: true}));
  respond(json({answer: 'Trả lời câu đầu', grounded: false, citations: []}));
  await until(() => f.$('answer-area').textContent.includes('Trả lời câu đầu'));
  assert.equal(f.$('question').value, 'Câu đang soạn');
  assert.match(f.$('question-count').textContent, /^13 /);
});

test('recovering an uploaded PDF reuses its existing ID and asks from that PDF only', async t => {
  let uploaded = false;
  let submits = 0;
  let question;
  const document = {doc_id:'owned', title:'Synthetic PDF', s3_key:'quarantine/owned/document'};
  const f = await fixture(t, {
    view: 'documents',
    override: (key, options) => {
      if (key === '/documents') return json({documents: uploaded ? [
        {...document, status: submits > 1 ? 'processed' : 'awaiting_upload'},
        {doc_id:'other', title:'Other PDF', status:'processed'},
      ] : [], next_token:null});
      if (key === '/documents/upload-session') return json({
        ...document, upload_url:'https://storage.fixture.invalid/upload-object',
        upload_fields:{key:document.s3_key},
      });
      if (key === '/upload-object') { uploaded = true; return json({}); }
      if (key === '/documents/submit') {
        assert.deepEqual(JSON.parse(options.body), {doc_id:'owned', s3_key:document.s3_key});
        return ++submits === 1 ? json({message:'Transient failure'}, 503) : json({doc_id:'owned',status:'pending'});
      }
      if (key === '/documents/owned/status') return json({...document,status:'processed'});
      if (key === '/ask') {
        question = JSON.parse(options.body);
        return json({answer:'Synthetic answer', citations:[], grounded:false});
      }
    },
  });
  Object.defineProperty(f.$('pdf-file'), 'files', {configurable:true, value:[new f.w.File(['synthetic'],'test.pdf',{type:'application/pdf'})]});
  f.submit('upload-form');
  const findButton = label => [...f.$('documents-list').querySelectorAll('button')].find(b => b.textContent === label);
  await until(() => findButton('Gửi xử lý'));
  assert.match(f.$('upload-status').textContent, /Tệp đã tải lên/);
  findButton('Gửi xử lý').click();
  await until(() => f.$('upload-status').textContent.includes('PDF đã sẵn sàng'));
  const row = [...f.$('documents-list').rows].find(row => row.textContent.includes('Synthetic PDF'));
  [...row.querySelectorAll('button')].find(b => b.textContent === 'Hỏi từ PDF này').click();
  await until(() => f.$('source-scope').value === 'documents');
  f.$('question').value = 'Tìm quy định trong PDF';
  f.submit('question-form');
  await until(() => question);
  assert.deepEqual(question.document_ids, ['owned']);
  assert.equal(question.source_scope, 'documents');
  assert.equal(f.calls.filter(c => c.key === '/upload-object').length, 1);
});

test('history can compare a shop policy and a PDF excerpt without new API calls', async t => {
  const f = await fixture(t, {
    view:'history',
    override:key => key === '/policies/RETURNS' ? json({policy_id:'RETURNS', title:'Đổi trả', content:'Chính sách mới'}) : key === '/conversations' ? json({conversations:[{
      conversation_id:'comparison',
      created_at:'2026-11-04T00:00:00Z',
      question:'Thời hạn là bao lâu?',
      answer:'Nguồn ghi hai mốc khác nhau.',
      grounded:true,
      citations:[
        {source_id:'S1', policy_id:'RETURNS', title:'Đổi trả', excerpt:'7 ngày kể từ ngày nhận'},
        {source_id:'S2', doc_id:'owned', title:'Tài liệu khách', page:2, excerpt:'14 ngày kể từ ngày mua'},
      ],
    }]}) : undefined,
  });
  const compare = () => [...f.$('history-list').querySelectorAll('button')].find(b => b.textContent === 'Đối chiếu 2 nguồn');
  await until(compare);
  const calls = f.calls.length;
  compare().click();
  await until(() => f.$('policy-dialog').open);
  const excerpts = [...f.$('policy-dialog-content').querySelectorAll('blockquote')].map(b => b.textContent);
  assert.deepEqual(excerpts,['7 ngày kể từ ngày nhận','14 ngày kể từ ngày mua']);
  assert.match(f.$('policy-dialog-content').textContent, /PDF cá nhân.*Trang 2/);
  assert.equal(f.calls.length,calls);
  const content = f.$('policy-dialog-content');
  content.querySelector('button').click();
  await until(() => content.textContent.includes('không ghi mã phiên bản'));
  assert.match(content.textContent, /7 ngày kể từ ngày nhận/);
  content.querySelector('button').click();
  await until(() => content.querySelectorAll('blockquote').length === 2);
  assert.equal(f.w.document.activeElement.getAttribute('aria-label'), 'Mở nguồn S1 · Đổi trả');
  assert.equal(f.calls.length, calls);
});

test('staff can view a selected historical snapshot alongside the current publication',async t=>{
  const prior={policy_id:'HISTORY',version_id:'prior',version_number:1,publication_state:'superseded',title:'Old policy',content_checksum:'previous-sha'};
  const current={policy_id:'HISTORY',revision:'r2',current_version_id:'new',publication_state:'published',title:'Current policy',
    current:{title:'Current policy',content:'Newer rule',category:'Support'}};
  const f=await fixture(t,{view:'admin',permissions:['policy.read'],override:(key,options,w,url)=>{
    if(key==='/admin/policies')return json({policies:[current],next_token:null});
    if(key==='/admin/policies/HISTORY'){
      if(url.searchParams.has('history'))return json({versions:[prior],next_token:null});
      if(url.searchParams.get('version_id')==='prior')return json({...prior,category:'Support',content:'Earlier rule'});
      return json(current);
    }
  }});
  await until(()=>f.$('admin-policy-list').querySelector('button'));
  f.$('admin-policy-list').querySelector('button').click();
  const history=()=>[...f.$('admin-policy-form').querySelectorAll('button')].find(b=>b.textContent==='Lịch sử phiên bản'&&!b.disabled);
  await until(history);
  history().click();
  const content=f.$('policy-dialog-content');
  await until(()=>content.querySelector('button'));
  content.querySelector('button').click();
  await until(()=>content.textContent.includes('Earlier rule'));
  assert.match(content.textContent,/Newer rule/);
  assert.equal(f.calls.some(call=>call.url.endsWith('?version_id=prior')),true);
});

test('history filters paginated records by Vietnamese text and reuses a question without submitting', async t => {
  const first = {conversation_id:'shipping', created_at:'2026-11-10T00:00:00Z', question:'Giao hàng khi nào?', answer:'Xem lịch giao hàng.', grounded:false};
  const second = {conversation_id:'warranty', created_at:'2026-11-09T00:00:00Z', question:'Bảo hành củ sạc bao lâu?', answer:'Mười hai tháng.', grounded:true,
    citations:[{source_id:'S1', policy_id:'WARRANTY', title:'Chính sách phụ kiện', excerpt:'Bảo hành 12 tháng'}]};
  const f = await fixture(t, {
    view:'history',
    override:(key, options, window, url) => {
      if (key === '/conversations') return json(url.searchParams.has('next_token')
        ? {conversations:[second],next_token:null}
        : {conversations:[first],next_token:'older'});
    },
  });
  await until(() => f.$('history-list').querySelector('details'));
  f.$('history-filter').value = 'bao hanh';
  f.$('history-filter').dispatchEvent(new f.w.Event('input', {bubbles:true}));
  assert.match(f.$('history-results').textContent, /^0 \/ 1/);
  f.click('more-history');
  await until(() => f.$('history-list').querySelector('[data-conversation-id="warranty"]'));
  assert.match(f.$('history-results').textContent, /^1 \/ 2/);
  const filter = f.$('history-source-filter');
  filter.value = 'unanswered';
  filter.dispatchEvent(new f.w.Event('change'));
  assert.match(f.$('history-results').textContent, /^0 \/ 2/);
  filter.value = 'grounded';
  filter.dispatchEvent(new f.w.Event('change'));
  const record = f.$('history-list').querySelector('[data-conversation-id="warranty"]');
  assert.equal(record.hidden, false);
  record.open = true;
  const reuse = [...record.querySelectorAll('button')].find(b => b.textContent === 'Dùng lại câu hỏi');
  f.$('question').value = 'Giữ câu đang soạn';
  reuse.click();
  await until(() => !reuse.disabled);
  assert.equal(f.$('question').value, 'Giữ câu đang soạn');
  f.$('question').value = '';
  reuse.click();
  await until(() => f.$('question').value === second.question);
  assert.equal(f.w.location.hash, '#assistant');
  assert.equal(f.calls.some(call => call.key === '/ask'), false);
});

test('copy answer writes only displayed text and citations to the clipboard', async t => {
  const f = await fixture(t, {
    override:key => key === '/ask' ? json({
      answer:'Bảo hành 12 tháng.',
      grounded:true,
      citations:[{source_id:'S1',doc_id:'private-id',page:4,title:'Hướng dẫn',excerpt:'Thời hạn 12 tháng'}],
    }) : undefined,
  });
  let copied;
  Object.defineProperty(f.w.navigator, 'clipboard', {value:{writeText:async value => { copied=value; }}});
  f.$('question').value = 'Câu hỏi riêng của tôi';
  f.submit('question-form');
  const copy = () => [...f.$('answer-area').querySelectorAll('button')].find(b => b.textContent === 'Sao chép câu trả lời');
  await until(copy);
  copy().click();
  await until(() => copied);
  assert.equal(copied, 'Bảo hành 12 tháng.\n\nNguồn tham khảo\n\nS1 · Hướng dẫn — Trang 4\nThời hạn 12 tháng');
});

test('navigation disclosure closes on Escape and after choosing a page', async t => {
  const f = await fixture(t);
  const toggle = f.$('nav-toggle');
  const navigation = f.$('main-navigation');
  f.click('nav-toggle');
  assert.equal(toggle.getAttribute('aria-expanded'), 'true');
  const history = navigation.querySelector('[data-view="history"]');
  history.dispatchEvent(new f.w.KeyboardEvent('keydown', {key:'Escape',bubbles:true,cancelable:true}));
  assert.equal(toggle.getAttribute('aria-expanded'), 'false');
  assert.equal(f.w.document.activeElement, toggle);
  f.click('nav-toggle');
  f.nav('history');
  await until(() => f.w.location.hash === '#history');
  assert.equal(toggle.getAttribute('aria-expanded'), 'false');
  assert.equal(history.getAttribute('aria-current'), 'page');
  assert.equal(f.w.document.activeElement.textContent, 'Lịch sử hỏi đáp.');
});

test('PDF library filters rows and the reader pages through safe text', async t => {
  const f = await fixture(t, {
    view:'documents',
    override:(key, options, window, url) => {
      if (key === '/documents') return json({documents:[
        {doc_id:'owned', title:'Bảo hành củ sạc', status:'processed',page_count:2},
        {doc_id:'working', title:'Đổi trả', status:'pending'},
      ],next_token:null});
      if (key === '/documents/owned/text') {
        const page = Number(url.searchParams.get('page'));
        return json({doc_id:'owned',title:'Bảo hành củ sạc',page,page_count:2,chunks:page === 1 ? ['Bảo hành <script>plain</script>'] : [],truncated:false});
      }
    },
  });
  await until(() => f.$('documents-list').querySelector('[data-document-id="owned"]'));
  f.$('document-filter').value = 'bao hanh';
  f.$('document-filter').dispatchEvent(new f.w.Event('input', {bubbles:true}));
  assert.match(f.$('document-results').textContent, /^1 \/ 2/);
  assert.equal(f.$('documents-list').querySelector('[data-document-id="working"]').hidden,true);
  [...f.$('documents-list').querySelectorAll('button')].find(b => b.textContent === 'Xem văn bản').click();
  await until(() => f.$('document-page-number').textContent === 'Trang 1 / 2');
  assert.equal(f.$('document-text-content').textContent, 'Bảo hành <script>plain</script>');
  assert.equal(f.$('document-text-content').querySelector('script'), null);
  f.$('document-text-find').value = 'bao hanh';
  f.$('document-text-find').dispatchEvent(new f.w.Event('input', {bubbles:true}));
  assert.equal(f.$('document-text-content').querySelector('mark').textContent, 'Bảo hành');
  assert.match(f.$('document-text-matches').textContent, /^1 kết quả/);
  let download;
  f.w.URL.createObjectURL = () => 'blob:synthetic';
  f.w.URL.revokeObjectURL = () => {};
  f.w.HTMLAnchorElement.prototype.click = function () { download = this.download; };
  f.click('download-document-page');
  assert.equal(download, 'policy-assistant-trang-1.txt');
  assert.equal(f.$('previous-document-page').disabled, true);
  f.click('next-document-page');
  await until(() => f.$('document-page-number').textContent === 'Trang 2 / 2');
  assert.equal(f.$('copy-document-page').disabled, true);
  assert.equal(f.$('download-document-page').disabled, true);
  assert.equal(f.$('next-document-page').disabled, true);
  assert.match(f.$('document-text-status').textContent, /không có văn bản/);
  f.$('document-page-input').value = '1';
  f.submit('jump-document-page');
  await until(() => f.$('document-page-number').textContent === 'Trang 1 / 2');
});

test('PDF page response cannot restore private text after session expiry', async t => {
  let respond;
  const f = await fixture(t, {
    view:'documents',
    override:key => {
      if (key === '/documents') return json({documents:[{doc_id:'owned',title:'Test PDF',status:'processed'}]});
      if (key === '/documents/owned/text') return new Promise(resolve => { respond = resolve; });
    },
  });
  const open = () => [...f.$('documents-list').querySelectorAll('button')].find(b => b.textContent === 'Xem văn bản');
  await until(open);
  open().click();
  await until(() => respond);
  f.w.__expire();
  respond(json({doc_id:'owned',page:1,page_count:1,chunks:['PRIVATE EXTRACT'],truncated:false}));
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(f.$('document-text-dialog').open,false);
  assert.equal(f.$('document-text-content').textContent,'');
  assert.equal(f.$('copy-document-page').disabled,true);
});

test('policy search saves only a shortcut and opens the latest published text', async t => {
  const original = {policy_id:'WARRANTY',title:'Bảo hành phụ kiện',category:'Bảo hành',content:'A'.repeat(350)};
  const f = await fixture(t, {
    view:'policies',
    override:key => {
      if (key === '/policies') return json({policies:[original],next_token:null});
      if (key === '/policies/WARRANTY') return json({...original,content:'Nội dung công bố mới'});
    },
  });
  f.$('policy-keyword').value = 'bảo hành';
  f.submit('policy-form');
  await until(() => f.$('policy-results').querySelector('.policy-directory-card'));
  assert.equal(f.$('policy-results').textContent.includes(original.content), false);
  f.$('policy-results').querySelector('[data-saved-policy]').click();
  assert.equal(f.$('saved-policy-count').textContent, '1');
  assert.deepEqual(JSON.parse(f.w.localStorage.getItem('policy-assistant:saved-policies:synthetic-user')),
    [{policy_id:'WARRANTY',title:'Bảo hành phụ kiện'}]);
  f.click('saved-policies');
  [...f.$('policy-results').querySelectorAll('button')].find(b => b.textContent === 'Đọc chính sách').click();
  await until(() => f.$('policy-dialog-content').textContent.includes('Nội dung công bố mới'));
  let copied;
  Object.defineProperty(f.w.navigator, 'clipboard', {value:{writeText:async value => { copied=value; }}});
  [...f.$('policy-dialog-content').querySelectorAll('button')].find(b => b.textContent === 'Sao chép liên kết').click();
  await until(() => copied);
  assert.equal(copied, 'https://ui.fixture.invalid/#policy/WARRANTY');
  f.w.__expire();
  assert.equal(f.$('saved-policy-count').textContent,'0');
  assert.equal(f.$('policy-dialog-content').textContent,'');
});

test('a shared policy route opens the correct published policy', async t => {
  const f = await fixture(t, {
    view:'policy/RETURNS',
    override:key => key === '/policies/RETURNS'
      ? json({policy_id:'RETURNS',title:'Đổi trả',content:'Chính sách đang công bố.'}) : undefined,
  });
  await until(() => f.$('policy-dialog-content').textContent.includes('Chính sách đang công bố.'));
  assert.equal(f.w.location.hash, '#policy/RETURNS');
  assert.equal(f.$('policy-dialog').open, true);
  assert.equal(f.$('view-label').textContent, 'Chính sách chung');
});


test('a guest can carry a shared policy through sign-in', async t => {
  const f = await fixture(t, {guest:true,view:'policy/RETURNS'});
  await until(() => f.$('policy-library-status').textContent.includes('Đăng nhập'));
  f.click('guest-signin');
  await until(() => f.w.__signInRequested);
  assert.equal(f.w.__signInOptions.state.policy, 'RETURNS');
  assert.equal(f.calls.length, 0);
});

test('follow-up attaches the selected question and retains the chosen source scope', async t => {
  const sent = [];
  const f = await fixture(t, {override: (key, options) => {
    if (key !== '/ask') return undefined;
    sent.push(JSON.parse(options.body));
    return json({conversation_id: 'prior-' + sent.length, answer: 'Synthetic answer', citations: []});
  }});
  const field = f.$('question');
  field.value = 'Củ sạc bảo hành bao lâu?';
  f.submit('question-form');
  const followup = () => [...f.$('answer-area').querySelectorAll('button')].find(button => button.textContent === 'Hỏi tiếp');
  await until(followup);
  field.value = 'Còn phí gửi thì sao?';
  followup().click();
  await until(() => f.$('question-form').querySelector('.followup-context:not(.hidden)'));
  assert.equal(field.value, 'Còn phí gửi thì sao?');
  assert.equal(sent.length, 1);
  f.$('source-scope').value = 'policies';
  f.submit('question-form');
  await until(() => sent.length === 2 && field.value === '');
  assert.equal(sent[1].context_conversation_id, 'prior-1');
  assert.equal(sent[1].source_scope, 'policies');
  assert.ok(f.$('question-form').querySelector('.followup-context.hidden'));
  followup().click();
  const context = f.$('question-form').querySelector('.followup-context:not(.hidden)');
  assert.ok(context);
  context.querySelector('button').click();
  field.value = 'Một chủ đề khác';
  f.submit('question-form');
  await until(() => sent.length === 3);
  assert.equal(Object.hasOwn(sent[2], 'context_conversation_id'), false);
});

test('answer export includes only the question, response and displayed citation data', async t => {
  const f = await fixture(t, {override:key => key === '/ask' ? json({
    answer:'Có 7 ngày.', source_scope:'policies', grounded:true, owner_id:'private-owner',
    citations:[{source_id:'S1', title:'Đổi trả', excerpt:'7 ngày kể từ ngày nhận', policy_id:'RETURN'}],
  }) : undefined});
  let blob, filename;
  f.w.URL.createObjectURL = value => { blob = value; return 'blob:answer'; };
  f.w.URL.revokeObjectURL = () => {};
  f.w.HTMLAnchorElement.prototype.click = function () { filename = this.download; };
  f.$('question').value = 'Đổi hàng trong bao lâu?';
  f.submit('question-form');
  const action = () => [...f.$('answer-area').querySelectorAll('button')].find(b => b.textContent === 'Tải câu trả lời (.txt)');
  await until(action);
  action().click();
  await until(() => filename);
  assert.equal(filename, 'policy-assistant-cau-tra-loi.txt');
  const content = await new Promise(resolve => {
    const reader = new f.w.FileReader();
    reader.onload = () => resolve(reader.result);
    reader.readAsText(blob);
  });
  assert.match(content, /Đổi hàng trong bao lâu/);
  assert.match(content, /Có 7 ngày/);
  assert.match(content, /chỉ chính sách chung/);
  assert.match(content, /S1 · Đổi trả/);
  assert.match(content, /7 ngày kể từ ngày nhận/);
  assert.doesNotMatch(content, /private-owner/);
});

test('support handoff preserves ticket fields and requires an explicit action to add the answer', async t => {
  const f = await fixture(t, {override:key => key === '/ask' ? json({
    answer:'Cần nhân viên xác nhận.', citations:[{source_id:'S1',title:'Policy',excerpt:'PRIVATE EXCERPT'}],
  }) : undefined});
  f.$('new-ticket-order').value = 'ORDER-123';
  f.$('new-ticket-subject').value = 'Đơn hàng của tôi';
  f.$('ticket-consent').checked = true;
  f.$('question').value = 'Tôi có thể đổi hàng không?';
  f.submit('question-form');
  const handoff = () => [...f.$('answer-area').querySelectorAll('button')].find(button => button.textContent === 'Nhờ nhân viên hỗ trợ');
  await until(handoff);
  handoff().click();
  const field = f.$('new-ticket-message');
  await until(() => field.value.includes('đổi hàng'));
  assert.equal(f.$('new-ticket-order').value, 'ORDER-123');
  assert.equal(f.$('new-ticket-subject').value, 'Đơn hàng của tôi');
  assert.equal(f.$('ticket-consent').checked, false);
  assert.equal(field.value, 'Tôi có thể đổi hàng không?');
  const attach = field.nextElementSibling;
  f.$('ticket-consent').checked = true;
  attach.click();
  assert.match(field.value, /Cần nhân viên xác nhận/);
  assert.doesNotMatch(field.value, /PRIVATE EXCERPT/);
  assert.equal(f.$('ticket-consent').checked, false);
  assert.equal(attach.classList.contains('hidden'), true);
  assert.equal(f.calls.some(c => c.key === '/tickets' && c.options.method === 'POST'), false);
});

test('staff can prioritize the oldest unanswered requests among loaded rows', async t => {
  const rows = [
    {subject:'Recent customer', customer_waiting_since:'2026-11-09T00:00:00Z'},
    {subject:'Already answered', customer_waiting_since:null},
    {subject:'Older customer', customer_waiting_since:'2026-11-01T00:00:00Z'},
  ].map((row, i) => ({...row,ticket_id:'ticket-'+i,status:'open',updated_at:'2026-11-10T00:00:00Z',message_count:1}));
  const f = await fixture(t, {admin:true, view:'admin', override:key => key === '/admin/tickets' ? json({tickets:rows}) : undefined});
  const list = f.$('admin-ticket-list');
  await until(() => list.querySelectorAll('article').length === 3);
  const filter = list.previousElementSibling.previousElementSibling.querySelector('input');
  filter.click();
  assert.deepEqual([...list.querySelectorAll('strong')].map(item => item.textContent), ['Older customer','Recent customer']);
  assert.match(list.previousElementSibling.textContent, /2\/3/);
  assert.equal(f.calls.filter(c => c.key === '/admin/tickets').length, 1);
  f.w.__expire();
  assert.equal(filter.checked, false);
  assert.equal(list.textContent, '');
});

test('customer can find staff replies in reverse reply order across loaded pages', async t => {
  const row = (subject, status, reply = null) => ({
    ticket_id:subject, subject, status, updated_at:'2026-11-10T00:00:00Z', last_staff_reply_at:reply, message_count:1,
  });
  const f = await fixture(t, {view:'support', override:(key, options, window, url) => {
    if (key !== '/tickets') return undefined;
    return url.searchParams.has('next_token')
      ? json({tickets:[row('Newer reply','resolved','2026-11-09T00:00:00Z')]})
      : json({tickets:[row('Still open','open'),row('Older reply','resolved','2026-11-05T00:00:00Z')],next_token:'next'});
  }});
  const list = f.$('ticket-list');
  await until(() => list.querySelectorAll('article').length === 2);
  const filter = list.previousElementSibling.previousElementSibling.querySelector('select');
  filter.value = 'replied';
  filter.dispatchEvent(new f.w.Event('change'));
  const subjects = () => [...list.querySelectorAll('strong')].map(node => node.textContent);
  assert.deepEqual(subjects(), ['Older reply']);
  f.click('more-tickets');
  await until(() => subjects().length === 2);
  assert.deepEqual(subjects(), ['Newer reply','Older reply']);
  assert.match(list.textContent, /Nhân viên phản hồi lúc/);
  f.w.__expire();
  assert.equal(filter.value, 'all');
  assert.equal(list.textContent, '');
});

test('administrator can preview the previous publication and restore it as a draft', async t => {
  const prior = {title:'Old policy', category:'Support', content:'Old terms'};
  const current = {title:'Current policy', category:'Support', content:'Current terms'};
  const record = {policy_id:'ROLLBACK', revision:'current-rev', publication_state:'published', current,
    previous_publication:{snapshot:prior, published_at:'2026-11-09T00:00:00Z'}};
  const f = await fixture(t, {admin:true, view:'admin', confirm:()=>true, override:(key, options) => {
    if (key === '/admin/policies') return json({policies:[{...record, title:current.title}]});
    if (key === '/admin/policies/ROLLBACK') return json(options.method === 'PATCH' ? {...record, draft:prior, revision:'restored'} : record);
  }});
  await until(() => f.$('admin-policy-list').querySelector('button'));
  f.$('admin-policy-list').querySelector('button').click();
  const restore = f.$('restore-policy');
  await until(() => !restore.disabled);
  assert.match(restore.parentElement.textContent, /Old terms/);
  restore.parentElement.open = true;
  restore.click();
  await until(() => f.$('admin-policy-form').elements.content.value === prior.content);
  const call = f.calls.find(c => c.key === '/admin/policies/ROLLBACK' && c.options.method === 'PATCH');
  assert.deepEqual(JSON.parse(call.options.body), {action:'restore_previous', expected_revision:'current-rev'});
  assert.equal(f.$('policy-live-content').textContent, current.content);
  assert.equal(restore.disabled, true);
  f.w.__expire();
  assert.doesNotMatch(restore.parentElement.textContent, /Old terms/);
});

for (const mode of ['live','demo']) {
  test(`shop contact links are available only for a published live profile (${mode})`, async t => {
    const f = await fixture(t, {view:'shop', override:key => key === '/shop' ? json({
      configured:true, published_at:'2026-11-09T00:00:00Z',
      profile:{shop_name:'Synthetic shop',mode,support_email:'help+shop@example.invalid',support_phone:'+84 (900) 123-456'},
    }) : undefined});
    const card = f.$('shop-profile');
    await until(() => card.querySelector('h2'));
    assert.match(card.textContent, /Công bố lúc/);
    const links = [...card.querySelectorAll('a')].map(link => link.getAttribute('href'));
    assert.deepEqual(links, mode === 'live' ? ['mailto:help%2Bshop@example.invalid','tel:+84900123456'] : []);
    card.querySelector('button').click();
    await until(() => f.w.location.hash === '#support');
  });
}

test('shop editor names the missing fields in a saved live draft', async t => {
  const f = await fixture(t, {view:'admin', admin:true, override:key => key === '/admin/shop' ? json({
    current:null, draft:{shop_name:'Synthetic shop', mode:'live', support_email:'help@example.invalid'}, revision:'v1',
  }) : undefined});
  const status = f.$('shop-editor-status').nextElementSibling;
  await until(() => status.textContent.includes('giờ hỗ trợ'));
  assert.match(status.textContent, /hướng dẫn tiếp nhận đổi trả/);
  assert.doesNotMatch(status.textContent, /email hoặc số điện thoại/);
  assert.equal(f.$('publish-shop').disabled, true);
});

test('asking from a published policy pins only that source and can be cleared', async t => {
  const sent = [];
  const policy = {policy_id:'EXACT', title:'Chính sách đổi trả', content:'Điều kiện đổi trả.'};
  const f = await fixture(t, {view:'policy/EXACT', override:(key, options) => {
    if (key === '/policies/EXACT') return json(policy);
    if (key === '/ask') {
      sent.push(JSON.parse(options.body));
      return json({answer:'Synthetic answer',citations:[],source_policy_id:sent.at(-1).policy_id,source_policy_title:policy.title});
    }
  }});
  const action = () => [...f.$('policy-dialog-content').querySelectorAll('button')].find(b => b.textContent === 'Hỏi từ chính sách này');
  await until(action);
  f.$('question').value = 'Tôi có thể đổi hàng không?';
  action().click();
  await until(() => f.$('source-scope').disabled);
  assert.equal(f.$('question').value, 'Tôi có thể đổi hàng không?');
  assert.equal(sent.length, 0);
  f.submit('question-form');
  await until(() => f.$('answer-area').textContent.includes('Synthetic answer'));
  assert.deepEqual(sent[0], {question:'Tôi có thể đổi hàng không?',document_ids:[],source_scope:'policies',policy_id:'EXACT'});
  assert.match(f.$('answer-area').textContent, /Nguồn: Chính sách đổi trả/);
  [...f.$('question-form').querySelectorAll('button')].find(b => b.textContent === 'Bỏ chọn chính sách').click();
  assert.equal(f.$('source-scope').disabled, false);
  f.$('question').value = 'Một câu hỏi khác';
  f.submit('question-form');
  await until(() => sent.length === 2);
  assert.equal(Object.hasOwn(sent[1], 'policy_id'), false);
});

test('answer parts show what is missing and open the source for the supported claim', async t => {
  const f = await fixture(t, {override:key => key === '/ask' ? json({
    answer:'Fallback', grounded:true,
    answer_parts:[
      {text:'Củ sạc bảo hành 12 tháng.',status:'supported',source_ids:['S1']},
      {text:'Chưa có mức phí gửi bảo hành.',status:'missing',source_ids:[]},
    ],
    citations:[{source_id:'S1', title:'Bảo hành', doc_id:'doc1', page:2, excerpt:'Củ sạc: 12 tháng.'}],
  }) : undefined});
  f.$('question').value = 'Bảo hành bao lâu và phí gửi thế nào?';
  f.submit('question-form');
  const area = f.$('answer-area');
  await until(() => area.querySelectorAll('.answer-part').length === 2);
  assert.match(area.textContent, /Có nguồn cho một phần câu hỏi/);
  assert.match(area.textContent, /Cần thêm thông tin/);
  assert.doesNotMatch(area.textContent, /Fallback/);
  assert.equal(area.querySelectorAll('.answer-part')[1].querySelector('button'), null);
  area.querySelector('.answer-part button').click();
  assert.match(f.$('policy-dialog-content').textContent, /Củ sạc: 12 tháng/);
});


test('sign-in returns to the requested app view and removes the callback query', async t => {
  const guest = await fixture(t, {guest:true,view:'support'});
  guest.click('guest-signin');
  await until(() => guest.w.__signInRequested);
  assert.equal(guest.w.__signInOptions.state.view, 'support');

  const returned = await fixture(t, {callback:{view:'support'}});
  await until(() => returned.calls.some(call => call.key === '/tickets'));
  assert.equal(returned.w.location.hash, '#support');
  assert.equal(returned.w.location.search, '');
});

test('expired sign-in callback returns to a usable guest view', async t => {
  const f = await fixture(t, {guest:true,callback:'failed'});
  await until(() => f.$('notice').textContent.includes('xác thực đã hết hạn'));
  assert.equal(f.w.location.search, '');
  assert.equal(f.w.location.hash, '#assistant');
  assert.equal(f.$('question-form').hasAttribute('inert'), true);
  f.click('guest-signin');
  await until(() => f.w.__signInRequested);
  assert.deepEqual(f.calls, []);
});
test('mobile source picker moves the existing controls and restores them on close', async t => {
  const f = await fixture(t);
  f.w.matchMedia = () => ({matches:true});
  const panel = f.$('source-panel');
  const home = panel.parentElement;
  f.click('choose-source');
  const dialog = f.$('source-picker-dialog');
  assert.ok(dialog.open);
  assert.ok(dialog.contains(panel));
  f.$('source-scope').value = 'policies';
  dialog.querySelector('button').click();
  dialog.dispatchEvent(new f.w.Event('close'));
  assert.equal(panel.parentElement, home);
  assert.equal(f.$('source-scope').value, 'policies');
  assert.equal(f.w.document.activeElement, f.$('choose-source'));
});

test('composer shortcut sends once and editing restores the submitted scope', async t => {
  const sent = [];
  const f = await fixture(t, {override:(key, options) => {
    if (key !== '/ask') return undefined;
    sent.push(JSON.parse(options.body));
    return json({answer:'Synthetic response', grounded:false, citations:[]});
  }});
  const question = f.$('question');
  question.value = 'Thời hạn bảo hành?';
  question.dispatchEvent(new f.w.Event('input'));
  f.$('source-scope').value = 'policies';
  question.dispatchEvent(new f.w.KeyboardEvent('keydown', {key:'Enter',ctrlKey:true,isComposing:true,cancelable:true}));
  assert.equal(sent.length, 0);
  question.dispatchEvent(new f.w.KeyboardEvent('keydown', {key:'Enter',ctrlKey:true,cancelable:true}));
  const edit = () => [...f.$('answer-area').querySelectorAll('button')].find(b => b.textContent === 'Sửa câu hỏi');
  await until(edit);
  assert.equal(sent.length, 1);
  f.$('source-scope').value = 'all';
  edit().click();
  assert.equal(question.value, 'Thời hạn bảo hành?');
  assert.equal(f.$('source-scope').value, 'policies');
  assert.equal(sent.length, 1);
  f.click('clear-question');
  assert.equal(question.value, '');
  assert.ok(f.$('clear-question').disabled);
  assert.equal(f.w.document.activeElement, question);
});

test('policy catalogue opens without a keyword and reset returns to browsing', async t => {
  const f = await fixture(t, {view:'policies', override:(key, options, window, url) => {
    if (key !== '/policies') return undefined;
    const keyword = url.searchParams.get('keyword');
    return json({policies:[{policy_id:'CATALOG',title:keyword ? 'Filtered' : 'Catalogue',content:'Example'}]});
  }});
  const results = f.$('policy-results');
  await until(() => results.textContent.includes('Catalogue'));
  assert.match(f.calls.find(c => c.key === '/policies').url, /browse=true/);
  f.$('policy-keyword').value = 'refund';
  f.submit('policy-form');
  await until(() => results.textContent.includes('Filtered'));
  f.click('clear-policy-search');
  await until(() => results.textContent.includes('Catalogue'));
  assert.equal(f.$('policy-keyword').value, '');
});

test('policy review compares saved draft evidence without publishing', async t => {
  const record = {policy_id:'FIN', revision:'v1', publication_state:'draft', draft:{title:'Finance', category:'Internal', content:'Thời hạn hoàn ứng: 14 ngày'}};
  const f = await fixture(t, {admin:true, view:'admin', override:(key, options, window, url) => {
    if (key === '/admin/policies') return json({policies:[{policy_id:'FIN',title:'Finance'}]});
    if (key === '/admin/policies/FIN') return json(url.searchParams.has('review') ? {
      revision:'v1', draft_deadlines:1, checked_policies:1, truncated:false,
      findings:[{label:'thời hạn hoàn ứng', draft:{line:1,excerpt:'14 ngày'},
        published:{policy_id:'HR',title:'Nhân sự',line:2,excerpt:'7 ngày'},overlap_from:'2026-11-01'}],
    } : record);
  }});
  await until(() => f.$('admin-policy-list').querySelector('button'));
  f.$('admin-policy-list').querySelector('button').click();
  const control = f.$('review-policy-deadlines');
  await until(() => !control.disabled);
  control.click();
  await until(() => control.parentElement.textContent.includes('14 ngày'));
  assert.match(control.parentElement.textContent, /7 ngày/);
  assert.equal(f.calls.some(call => call.options.method === 'PATCH'), false);
});


test('session with Bedrock off answers from a real-format PDF response and keeps a local history entry', async t => {
 const sentence='Fictional repair requests can be submitted within 17 calendar days after fictional delivery.';
 const doc={doc_id:'approved-pdf',title:'Repair policy',status:'processed',page_count:1};
 const f=await fixture(t,{aiAvailable:false, permissions:['answers.ask'], confirm:()=>true, override:(key,opts)=>{
   if(key==='/documents')return json({documents:[doc],next_token:null});
   if(key==='/documents/approved-pdf/text')return json({doc_id:doc.doc_id,page:1,page_count:1,chunks:[sentence],title:doc.title,extraction_version:'v1'});
   if(key==='/ask')throw new Error('Must not send the question to R3 in extractive mode');
 }});
 await until(()=>f.$('source-selector').querySelector('input'));
 f.$('source-scope').value='documents';
 f.$('source-selector').querySelector('input').click();
 f.$('question').value='Bao nhiêu ngày để gửi yêu cầu sửa chữa sau khi giao hàng?';
 f.submit('question-form');
 await until(()=>f.$('answer-area').textContent.includes('17 calendar days'));
 assert.match(f.$('answer-area').textContent,/Trích từ nguồn/);
 assert.equal(f.$('answer-mode-note').classList.contains('hidden'),false);
 assert.equal(f.calls.filter(call=>call.key==='/ask').length,0);
 f.$('answer-area').querySelector('.citation-card').click();
 assert.match(f.$('policy-dialog-content').textContent,/17 calendar days/);
 const button=[...f.$('policy-dialog-content').querySelectorAll('button')].find(control=>control.textContent==='Xem văn bản trang');
 button.click();
 await until(()=>f.$('document-text-content').textContent.includes('17 calendar days'));
 assert.equal(f.$('document-citation-preview').querySelector('mark').textContent, sentence);
 assert.equal(f.$('document-text-full-page').open, false);
 assert.equal(f.$('document-text-content').querySelector('mark').textContent, sentence);
 f.$('document-text-dialog').close();
 f.nav('history');
 await until(()=>f.$('history-list').textContent.includes('17 calendar days'));
 const remove=[...f.$('history-list').querySelectorAll('button')].find(control=>control.textContent==='Xóa cuộc hỏi đáp');
 remove.click();
 await until(()=>!f.$('history-list').textContent.includes('17 calendar days'));
 assert.equal(f.calls.some(call=>call.options.method==='DELETE'),false);
});

test('a stale Bedrock status switches to source extraction only for the explicit disabled response', async t => {
 const f=await fixture(t,{permissions:['answers.ask'],override:(key)=>{
   if(key==='/ask')return json({message:'AI inference is disabled'},503);
   if(key==='/policies')return json({policies:[{policy_id:'repair',current_version_id:'v1',title:'Sửa chữa',content:'Yêu cầu sửa chữa có thể gửi trong 17 ngày kể từ khi giao hàng.'}],next_token:null});
 }});
 f.$('source-scope').value='policies';
 f.$('question').value='Bao nhiêu ngày để gửi yêu cầu sửa chữa sau khi giao hàng?';
 f.submit('question-form');
 await until(()=>f.$('answer-area').textContent.includes('17 ngày'));
 assert.equal(f.calls.filter(call=>call.key==='/ask').length,1);
 assert.ok(f.calls.some(call=>call.key==='/policies'));
});


test('user can opt into cited excerpts without invoking the configured model', async t => {
  const f = await fixture(t, {
    permissions: ['answers.ask'],
    override: key => key === '/policies' ? json({
      policies: [{
        policy_id: 'repair',
        current_version_id: 'v1',
        title: 'Sửa chữa',
        content: 'Yêu cầu sửa chữa có thể gửi trong 17 ngày kể từ khi giao hàng.',
      }],
      next_token: null,
    }) : undefined,
  });
  assert.equal(f.$('answer-source-only').disabled, false);
  f.$('answer-source-only').click();
  f.$('source-scope').value = 'policies';
  f.$('question').value = 'Bao nhiêu ngày để gửi yêu cầu sửa chữa sau khi giao hàng?';
  f.submit('question-form');
  await until(() => f.$('answer-area').textContent.includes('17 ngày'));
  assert.equal(f.calls.some(call => call.key === '/ask'), false);
  assert.ok(f.$('answer-area').querySelector('.citation-card'));
});


test('a pinned AI citation highlights the exact passage across PDF line wrapping', async t => {
  const excerpt = 'Từ ngày thứ 61 bảo hành theo chính sách của hãng.';
  const wrapped = 'Từ ngày thứ 61\nbảo hành theo chính sách của hãng.';
  const f = await fixture(t, {
    override: (key, options, window, url) => {
      if (key === '/ask') return json({
        answer: 'Áp dụng bảo hành của hãng.', grounded: true, model_id:'expected-model',
        citations: [{source_id:'S1', doc_id:'owned', page:2, title:'Chính sách',
          excerpt: 'Giữ điều kiện đổi máy. ' + excerpt + ' Nhóm hàng khác áp dụng điều khoản riêng.',
          document_extraction_version:'extraction-a'}],
      });
      if (key === '/documents/owned/text') {
        assert.equal(url.searchParams.get('extraction_version'),'extraction-a');
        const page = Number(url.searchParams.get('page'));
        return json({doc_id:'owned',page,page_count:3,extraction_version:'extraction-a',
          chunks: page === 2 ? ['Điều khoản mở đầu. Giữ điều kiện đổi máy. ' + wrapped + ' Nhóm hàng khác áp dụng điều khoản riêng. Các điều khoản còn lại.'] : ['Trang tiếp theo.']});
      }
    },
  });
  f.$('question').value = 'Từ ngày thứ 61 hãng bảo hành thế nào?';
  f.submit('question-form');
  await until(() => f.$('answer-area').querySelector('.citation-card'));
  assert.match(f.$('answer-area').querySelector('.answer-label').textContent,/^AI · /);
  f.$('answer-area').querySelector('.citation-card').click();
  [...f.$('policy-dialog-content').querySelectorAll('button')].find(button => button.textContent === 'Xem văn bản trang').click();
  await until(() => f.$('document-page-number').textContent === 'Trang 2 / 3');
  const preview = f.$('document-citation-preview');
  assert.equal(preview.querySelector('h3').textContent,'Câu chứa mốc được hỏi');
  assert.equal(preview.querySelector('mark').textContent, wrapped);
  assert.equal(preview.querySelector('details').open, false);
  assert.match(preview.querySelector('details').textContent,/Nhóm hàng khác áp dụng điều khoản riêng/);
  assert.equal(f.$('document-text-full-page').open, false);
  const pageMark = f.$('document-text-content').querySelector('mark');
  assert.equal(pageMark.textContent, wrapped);
  assert.match(pageMark.parentElement.textContent,/Các điều khoản còn lại/);
  f.click('next-document-page');
  await until(() => f.$('document-page-number').textContent === 'Trang 3 / 3');
  assert.equal(f.$('document-text-full-page').open,true);
  assert.equal(f.$('document-citation-preview').classList.contains('hidden'),true);
});


test('a PDF citation preserves the full excerpt when the question has more than one time marker', async t => {
 const excerpt='Từ ngày thứ 30 áp dụng điều kiện A. Từ ngày thứ 61 áp dụng điều kiện B.';
 const f=await fixture(t,{override:key=>{
   if(key==='/ask')return json({answer:'Điều kiện thay đổi theo thời gian.',grounded:true,
     citations:[{source_id:'S1',doc_id:'owned',page:1,title:'Chính sách',excerpt,document_extraction_version:'pin'}]});
   if(key==='/documents/owned/text')return json({doc_id:'owned',page:1,page_count:1,extraction_version:'pin',chunks:[excerpt]});
 }});
 f.$('question').value='Từ ngày thứ 30 tới ngày thứ 61 có thay đổi gì?';
 f.submit('question-form');
 await until(()=>f.$('answer-area').querySelector('.citation-card'));
 f.$('answer-area').querySelector('.citation-card').click();
 [...f.$('policy-dialog-content').querySelectorAll('button')].find(button=>button.textContent==='Xem văn bản trang').click();
 await until(()=>f.$('document-citation-preview').querySelector('mark'));
 assert.equal(f.$('document-citation-preview').querySelector('mark').textContent,excerpt);
 assert.equal(f.$('document-citation-preview').querySelector('details'),null);
});
