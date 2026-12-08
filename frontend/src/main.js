import './app.css';
import './workspace.css';
import {FeedbackStore,feedbackReasons} from './feedback.js';
import {LatestTask,pollDocument} from './ui-flow.js';
import {ShopEditor,shopFields} from './shop-editor.js';
import { UserManager, WebStorageStateStore, Log } from 'oidc-client-ts';
import { createApi, submitPdf, uploadPdf, statusText, pdfErrorText } from './api.js';
import { PolicyEditor, policyStates, validityStates, validityText } from './policy-editor.js';
import { SavedPolicies, policyLinkRoute } from './policy-library.js';
import { SupportClient, supportStates, supportCategories, supportPriorities, questionPayload } from './support-client.js';
import { createIntelligenceDashboard } from './dashboard.js';
import { createConflictReview } from './conflict-review.js';
import { createAnalysisWorkspace } from './analysis-workspace.js';
import { createComplianceWorkspace } from './compliance-workspace.js';
import { extractAnswer } from './local-answer.js';

Log.setLevel(Log.NONE);
const $ = id => document.getElementById(id);
const keepSeparate=document.createElement('input');
keepSeparate.type='checkbox';
const keepSeparateLabel=document.createElement('label');
keepSeparateLabel.className='consent-line';
keepSeparateLabel.append(keepSeparate,'Giữ thành tài liệu riêng dù trùng nội dung');
$('pdf-file').after(keepSeparateLabel);
const state = { user:null, profile:null, localAnswers:[], docs:[], docToken:null, historyToken:null, policyToken:null, policyKeyword:'', auditToken:null, selected:new Set(), cache:new Map(), view:'assistant' };
let manager, api, config;
const latestTasks=new LatestTask();
const intelligence=createIntelligenceDashboard(()=>loadIntelligence());
$('usage-overview').before(intelligence.root);
const savedPolicies = new SavedPolicies({
  getItem: key => localStorage.getItem(key),
  setItem: (key, value) => localStorage.setItem(key, value),
  removeItem: key => localStorage.removeItem(key),
});
let policyLibraryMode = 'browse';
const feedbackStore=new FeedbackStore((path,options)=>{needApi();return api(path,options);});
let qualityReport=null;
let documentPreview = null;
let sessionEpoch=0, signingOut=false;
let adminPolicyToken=null,adminPolicyKeyword='',adminListEpoch=0;
let ticketToken=null,adminTicketToken=null,ticketListEpoch=0,adminTicketListEpoch=0;
const adminQueueRows = new Map();
const customerTicketRows = new Map();
const shopEditor=new ShopEditor((path,options)=>{needApi();return api(path,options);},renderShopControls);
const supportClient=new SupportClient((path,options)=>{needApi();return api(path,options);},renderSupportControls);
const policyEditor=new PolicyEditor((path,options)=>{needApi();return api(path,options);},renderPolicyEditorStatus);
const labels = {assistant:'Trợ lý chính sách',documents:'Tài liệu của tôi',policies:'Chính sách chung',history:'Lịch sử hỏi đáp',support:'Yêu cầu hỗ trợ',shop:'Thông tin shop',admin:'Quản trị',account:'Tài khoản'};
function node(tag, content, className) { const element=document.createElement(tag); if(content!==undefined) element.textContent=content; if(className) element.className=className; return element; }
const analysisWorkspace = createAnalysisWorkspace({
  node, request:(path,options)=>{needApi();return api(path,options);}, allowed:()=>can('analysis.run'),
  canCreateCase:()=>can('compliance.create'),
  createCase:reference=>complianceWorkspace.create(reference),
});
const analysisTab = node('button','Phân tích');
analysisTab.id='admin-tab-analysis';
analysisTab.type='button';
analysisTab.dataset.adminTarget='analysis';
analysisTab.setAttribute('role','tab');
analysisTab.setAttribute('aria-controls','admin-panel-analysis');
analysisTab.setAttribute('aria-selected','false');
analysisTab.tabIndex=-1;
document.querySelector('.admin-tabs').append(analysisTab);
const analysisPanel=node('section',undefined,'hidden');
analysisPanel.id='admin-panel-analysis';
analysisPanel.dataset.adminPanel='analysis';
analysisPanel.setAttribute('role','tabpanel');
analysisPanel.setAttribute('aria-labelledby',analysisTab.id);
analysisPanel.append(node('h2','Phân tích chính sách'),analysisWorkspace.root);
$('admin-panel-audit').after(analysisPanel);
const complianceWorkspace = createComplianceWorkspace({
  node, button, request:(path,options)=>{needApi();return api(path,options);},
  can, onOpen:()=>adminSection('compliance',true),
});
const complianceTab=node('button','Tuân thủ','hidden');
complianceTab.id='admin-tab-compliance';
complianceTab.type='button';
complianceTab.dataset.adminTarget='compliance';
complianceTab.setAttribute('role','tab');
complianceTab.setAttribute('aria-controls','admin-panel-compliance');
complianceTab.setAttribute('aria-selected','false');
complianceTab.tabIndex=-1;
document.querySelector('.admin-tabs').append(complianceTab);
const compliancePanel=node('section',undefined,'hidden');
compliancePanel.id='admin-panel-compliance';
compliancePanel.dataset.adminPanel='compliance';
compliancePanel.setAttribute('role','tabpanel');
compliancePanel.setAttribute('aria-labelledby',complianceTab.id);
compliancePanel.append(node('h2','Hồ sơ tuân thủ'),complianceWorkspace.root);
analysisPanel.after(compliancePanel);
function noticeAt(target,message,error=false){target.replaceChildren(node('span',message,'notice-message'));const close=node('button','×','notice-dismiss');close.type='button';close.setAttribute('aria-label','Ẩn thông báo');close.onclick=()=>target.classList.add('hidden');target.append(close);target.className=`notice${error?' error':''}`;target.setAttribute('role',error?'alert':'status');}
function notify(message,error=false){if($('ticket-dialog').open){noticeAt($('ticket-dialog-notice'),message,error);return;}noticeAt($('notice'),message,error);}
function fail(error){const message=error.status===401?'Phiên đăng nhập đã hết hạn hoặc bạn chưa đăng nhập. Hãy đăng nhập để tiếp tục.':error.status===403?'Tài khoản này không có quyền thực hiện thao tác.':error.status===429?'Đã đạt hạn mức sử dụng trong ngày hoặc tháng. Hãy kiểm tra hạn mức và thử lại sau.':error instanceof TypeError&&/fetch|network/i.test(error.message)?'Kết nối bị gián đoạn. Hãy kiểm tra trạng thái trước khi gửi lại để tránh tạo trùng dữ liệu.':error.message||'Chưa thể hoàn tất. Vui lòng thử lại.';notify(message,true);}
function button(label,action,className='text-button') { const item=node('button',label,className);item.type='button';item.addEventListener('click',()=>guard(item,action));return item; }
async function guard(control,action) { if(control?.disabled)return;const epoch=sessionEpoch; if(control){control.disabled=true;control.setAttribute('aria-busy','true');}try{return await action();}catch(error){fail(error);}finally{if(control){if(epoch===sessionEpoch||control.matches('[data-view],#auth-button'))control.disabled=false;control.removeAttribute('aria-busy');}if(control?.closest('#admin-policy-form')||['new-policy','restore-policy','review-policy-deadlines'].includes(control?.id))renderPolicyEditorStatus();if(control?.closest('#ticket-dialog'))renderSupportControls();if(control?.closest('#shop-form')||control?.id==='reload-shop')renderShopControls();} }
function needApi() { if(!api)throw new Error('Dịch vụ chưa được kết nối.');if(!state.user)throw Object.assign(new Error('Vui lòng đăng nhập.'),{status:401}); }
const adminPermissions = {
  overview:'operations.read', policies:'policy.read', support:'support.read',
  shop:'shop.read', quality:'quality.read', audit:'audit.read', analysis:'analysis.run', compliance:'compliance.queue',
};
function can(permission) {
  return Array.isArray(state.profile?.permissions) && state.profile.permissions.includes(permission);
}
function adminViews() {
  return Object.keys(adminPermissions).filter(key=>can(adminPermissions[key]));
}
function canReadIntelligence() {
  return can('operations.read')&&can('quality.read');
}
function renderAdminAccess() {
  const views=adminViews();
  $('admin-nav').classList.toggle('hidden',!views.length);
  intelligence.root.classList.toggle('hidden',!canReadIntelligence());
  document.querySelectorAll('[data-admin-target]').forEach(control=>{
    control.classList.toggle('hidden',!views.includes(control.dataset.adminTarget));
  });
  const selected=document.querySelector('.admin-tabs [aria-selected="true"]')?.dataset.adminTarget;
  adminSection(views.includes(selected)?selected:views[0]);
  renderPolicyEditorStatus();
  renderShopControls();
}
function signedIn() {
  savedPolicies.selectAccount(state.user?.profile?.sub);
  $('saved-policy-count').textContent = savedPolicies.items.length;
  $('guest-welcome').classList.toggle('hidden',Boolean(state.user));
  $('history-toolbar').classList.toggle('hidden', !state.user);
  $('document-toolbar').classList.toggle('hidden', !state.user);
  document.querySelectorAll('form').forEach(form=>{if(state.user)form.removeAttribute('inert');else form.setAttribute('inert','');});
  document.querySelectorAll('[data-auth-control]').forEach(control=>{control.disabled=!state.user;});
  document.querySelector('.danger-zone').classList.toggle('hidden',!state.user);

  $('support-limit-note').textContent=`Chỉ chia sẻ thông tin bạn nhập. PDF và lịch sử hỏi đáp không tự đính kèm. Không gửi email tự động; xem phản hồi tại mục này. Tối đa ${state.profile?.limits?.tickets_per_day??5} yêu cầu/ngày UTC, 20 tin nhắn/yêu cầu; lưu tối đa 90 ngày từ khi tạo.`;
  $('account-label').textContent=state.profile?.email||'Khách';$('avatar').textContent=(state.profile?.email||'P')[0].toUpperCase();$('auth-button').textContent=state.user?'Đăng xuất':'Đăng nhập / Đăng ký';
  renderAdminAccess();
  $('profile-info').replaceChildren();
  if(state.profile){
    const limits = state.profile.limits;
    const stats = node('dl', undefined, 'account-stats');
    for (const [label, value] of [
      ['Lượt tải PDF', limits.uploads_per_day],
      ['Câu hỏi', limits.questions_per_day],
      ['Yêu cầu hỗ trợ', limits.tickets_per_day ?? 5],
    ]) {
      const stat = node('div');
      stat.append(node('dt', label), node('dd', String(value)));
      stats.append(stat);
    }
    $('profile-info').append(node('p', state.profile.email, 'profile-email'), node('p', 'Hạn mức mỗi ngày (UTC)', 'small muted'), stats);
  }
  const sourceOnly = $('answer-source-only');
  sourceOnly.disabled = state.profile?.ai_available === false;
  if (sourceOnly.disabled) sourceOnly.checked = true;
  $('answer-mode-note').classList.toggle('hidden', !state.user || !sourceOnly.checked);
}
let followupContext = null;
const followupBox = node('div', undefined, 'followup-context hidden');
const followupLabel = node('span');
followupLabel.setAttribute('role', 'status');
followupBox.append(followupLabel, button('Bỏ câu hỏi trước', () => {
  setFollowupContext(null);
  $('question').focus();
}, 'secondary'));
$('question').before(followupBox);

let pinnedPolicy = null;
const pinnedPolicyBox = node('div', undefined, 'followup-context hidden');
const pinnedPolicyLabel = node('span');
pinnedPolicyLabel.setAttribute('role', 'status');
pinnedPolicyBox.append(pinnedPolicyLabel, button('Bỏ chọn chính sách', () => {
  setPinnedPolicy(null);
  $('source-scope').focus();
}, 'secondary'));
$('question').before(pinnedPolicyBox);

function setPinnedPolicy(policy) {
  pinnedPolicy = policy;
  pinnedPolicyLabel.textContent = policy ? `Chỉ tra cứu trong ${policy.title}${policy.effectiveOn ? ' · ngày ' + policy.effectiveOn + ' (UTC+7)' : ''}` : '';
  pinnedPolicyBox.classList.toggle('hidden', !policy);
  $('source-scope').disabled = Boolean(policy);
  renderSources();
}

async function askFromPolicy(policy, effectiveOn = null) {
  const epoch = sessionEpoch;
  if (!await navigate('assistant', {focus:true}) || !state.user || epoch !== sessionEpoch || state.view !== 'assistant') return;
  setFollowupContext(null);
  setPinnedPolicy({id:policy.policy_id, title:policy.title, effectiveOn});
  $('question').focus();
}

function setFollowupContext(context) {
  followupContext = context;
  followupLabel.textContent = context ? `Hỏi tiếp về: ${context.question.slice(0, 120)}${context.question.length > 120 ? '…' : ''}` : '';
  followupBox.classList.toggle('hidden', !context);
}

async function startFollowup(question, result) {
  const epoch = sessionEpoch;
  if (state.view !== 'assistant' && !await navigate('assistant', {focus:true})) return;
  if (!state.user || epoch !== sessionEpoch) return;
  setPinnedPolicy(result.source_policy_id ? {id:result.source_policy_id, title:result.source_policy_title || result.source_policy_id, effectiveOn:result.source_effective_on} : null);
  if (result.local_answer) {
    $('answer-source-only').checked = true;
    $('answer-mode-note').classList.remove('hidden');
    $('source-scope').value = result.source_scope;
    state.selected.clear();
    for (const id of result.source_document_ids) state.selected.add(id);
    renderSources();
  }
  setFollowupContext({question, conversationId:result.conversation_id, local:result.local_answer === true});
  $('question').focus();
}

function clearPrivateState() {
  keepSeparate.checked=false;
  if (sourceDialog.open) sourceDialog.close();
  setFollowupContext(null);
  setPinnedPolicy(null);
  policyLibraryMode = 'browse';
  $('browse-policies').setAttribute('aria-pressed', 'true');
  $('saved-policies').setAttribute('aria-pressed', 'false');
  $('policy-library-status').textContent = '';
  $('document-filter').value = '';
  $('document-status-filter').value = 'all';
  $('document-results').textContent = '';
  $('document-text-dialog').close();
  clearDocumentPreview();
  $('history-filter').value = '';
  $('history-source-filter').value = 'all';
  $('history-results').textContent = '';
  feedbackStore.clear();qualityReport=null;$('quality-overview').replaceChildren();$('quality-feedback').replaceChildren();$('quality-month').replaceChildren();$('export-quality').disabled=true;
  latestTasks.clear();state.policyToken=null;state.policyKeyword='';state.auditToken=null;$('document-count').textContent='—';$('policy-keyword').value='';$('ticket-lookup-form').reset();$('admin-ticket-category').value='';$('admin-ticket-priority').value='';$('admin-ticket-filter').value='open';$('admin-ticket-assignee').value='all';for(const id of ['more-documents','more-sources','more-history','more-policies','more-tickets','more-admin-tickets','more-audit'])$(id).classList.add('hidden');$('answer-area').setAttribute('aria-busy','false');$('question-count').textContent='0 / 2.000 ký tự';$('policy-dialog').close();$('policy-dialog-content').replaceChildren();
  shopEditor.clear();fillShopEditor(null);$('shop-profile').replaceChildren(node('p','Đăng nhập để xem thông tin shop.'));$('shop-context').classList.add('hidden');
  supportClient.clear();resetAdminQueue();customerTicketRows.clear();customerTicketFilter.value='all';customerTicketStatus.textContent='';ticketToken=null;adminTicketToken=null;ticketListEpoch++;adminTicketListEpoch++;
  $('ticket-dialog').close();$('ticket-thread').replaceChildren();$('new-ticket-form').reset();setSupportAnswer('');$('ticket-reply-form').reset();$('ticket-note-form').reset();$('ticket-takeover-form').reset();$('ticket-internal-notes').replaceChildren();$('ticket-assignment-history').replaceChildren();$('ticket-assignment-label').textContent='';$('ticket-note-count').textContent='';$('ticket-staff-controls').classList.add('hidden');
  policyEditor.clear();adminPolicyToken=null;adminPolicyKeyword='';adminListEpoch++;
  $('answer-source-only').checked = false;
  sessionEpoch++;state.user=null;state.profile=null;state.localAnswers=[];state.docs=[];state.selected.clear();state.cache.clear();state.docToken=null;state.historyToken=null;
  for(const id of ['answer-area','history-list','documents-list','source-selector','audit-list','usage-overview','policy-results','admin-policy-list','ticket-list','admin-ticket-list'])$(id).replaceChildren();
  intelligence.clear();
  analysisWorkspace.clear();
  complianceWorkspace.clear();
  $('question').value='';updateQuestionControls();$('pdf-file').value='';$('upload-status').textContent='';$('delete-confirmation').value='';fillPolicyEditor(null);$('admin-policy-keyword').value='';$('more-admin-policies').classList.add('hidden');
  $('notice').classList.add('hidden');signedIn();
}
function expireSession() {
  manager.stopSilentRenew();
  clearPrivateState();
  manager.removeUser().catch(()=>{});
  notify('Phiên đăng nhập hết hạn. Hãy đăng nhập lại.',true);
}
async function apiToken() {
  if (!state.user?.expired) return state.user?.id_token;
  const epoch = sessionEpoch;
  try {
    const user = await manager.signinSilent();
    if (epoch !== sessionEpoch) return null;
    state.user = user;
    return user?.id_token;
  } catch {
    if (epoch === sessionEpoch && state.user?.expired) expireSession();
    return null;
  }
}
async function navigate(view,{historyMode='push',focus=false}={}) {
  const linkedPolicy = policyLinkRoute(view);
  if (linkedPolicy) view = 'policies';
  if(!Object.hasOwn(labels,view))view='assistant';
  if(view==='admin'&&!adminViews().length){view='account';notify('Quản trị chỉ dành cho tài khoản được cấp quyền.',true);}
  if(state.view==='admin'&&view!=='admin'&&(policyEditor.dirty||shopEditor.dirty)&&!confirm('Rời trang khi có thay đổi chưa lưu?'))return false;
  if(state.view!==view&&(state.view==='support'||$('ticket-dialog').open)&&supportUnsaved()&&!confirm('Rời trang khi nội dung hỗ trợ chưa được gửi?'))return false;
  state.view=view;
  if (sourceDialog.open) sourceDialog.close();
  if ($('policy-dialog').open) $('policy-dialog').close();
  setNavigationOpen(false);
  document.querySelectorAll('[data-panel]').forEach(panel=>panel.classList.toggle('hidden',panel.dataset.panel!==view));
  document.querySelectorAll('nav [data-view]').forEach(control=>{const active=control.dataset.view===view;control.classList.toggle('active',active);if(active)control.setAttribute('aria-current','page');else control.removeAttribute('aria-current');});
  $('view-label').textContent=labels[view];
  const hash = linkedPolicy ? `#policy/${linkedPolicy}` : `#${view}`;
  if (location.hash !== hash) history[historyMode === 'push' ? 'pushState' : 'replaceState'](null, '', hash);
  if(focus){const heading=document.querySelector(`[data-panel="${view}"] h1`);heading?.setAttribute('tabindex','-1');heading?.focus({preventScroll:true});window.scrollTo({top:0,left:0,behavior:'auto'});}
  if (!state.user) {
    if (linkedPolicy) $('policy-library-status').textContent = 'Đăng nhập để mở chính sách từ liên kết này.';
    return true;
  }
  if (linkedPolicy) await openLibraryPolicy(linkedPolicy);
  else if (view === 'policies' && policyLibraryMode === 'browse') await searchPolicies();
  if(view==='documents'||view==='assistant')await loadDocs(false);
  if(view==='history')await loadHistory(false);
  if(view==='support')await loadTickets();
  if(view==='shop')await loadShopProfile();
  if(view==='admin')await loadAdmin();
  return true;
}
function setNavigationOpen(open) {
  const toggle = $('nav-toggle');
  toggle.setAttribute('aria-expanded', String(open));
  toggle.textContent = open ? 'Đóng menu' : 'Menu';
}

$('nav-toggle').addEventListener('click', () => {
  setNavigationOpen($('nav-toggle').getAttribute('aria-expanded') !== 'true');
});
document.querySelector('.sidebar').addEventListener('keydown', event => {
  if (event.key !== 'Escape' || $('nav-toggle').getAttribute('aria-expanded') !== 'true') return;
  event.preventDefault();
  setNavigationOpen(false);
  $('nav-toggle').focus();
});
window.addEventListener('hashchange',()=>guard(null,async()=>{if(!await navigate(location.hash.slice(1),{historyMode:'none',focus:true}))history.replaceState(null,'',`#${state.view}`);}));
function renderSources() {
  $('source-selector').replaceChildren();
  const visible=new Map(state.docs.map(d=>[d.doc_id,d]));for(const id of state.selected)if(state.cache.has(id))visible.set(id,state.cache.get(id));const ready=[...visible.values()].filter(d=>d.status==='processed');
  for(const doc of ready){const label=node('label',undefined,'source-option');const check=node('input');check.type='checkbox';check.disabled=Boolean(pinnedPolicy)||$('source-scope').value==='policies';check.checked=state.selected.has(doc.doc_id);check.addEventListener('change',()=>{if(check.checked&&state.selected.size>=10){check.checked=false;notify('Chọn tối đa 10 tài liệu.',true);return;}check.checked?state.selected.add(doc.doc_id):state.selected.delete(doc.doc_id);updateScopeLabel();});const name=node('span',doc.title||doc.filename);name.append(node('small',`${doc.page_count||'—'} trang · Sẵn sàng`));label.append(check,name);$('source-selector').append(label);}
  if(!ready.length)$('source-selector').append(node('p','Chưa có PDF đã xử lý. Tải tài liệu có văn bản để bắt đầu.','empty-small'));updateScopeLabel();
}
async function loadDocs(more=false) {
  needApi();const isCurrent=latestTasks.begin('documents');const result=await api(`/documents?limit=20${more&&state.docToken?`&next_token=${encodeURIComponent(state.docToken)}`:''}`);
  if(!isCurrent())return;
  state.docs=more?[...new Map([...state.docs,...result.documents].map(doc => [doc.doc_id,doc])).values()]:result.documents;state.docToken=result.next_token;
  $('more-documents').classList.toggle('hidden',!state.docToken);$('more-sources').classList.toggle('hidden',!state.docToken);$('document-count').textContent=`${state.docs.length}${state.docToken?'+':''}`;
  $('documents-list').replaceChildren();
  for(const doc of state.docs){state.cache.set(doc.doc_id,doc);if(doc.status!=='processed')state.selected.delete(doc.doc_id);}
  for(const doc of state.docs){const tr=node('tr');tr.dataset.documentId=doc.doc_id;const name=node('td');name.append(node('div',doc.title||doc.filename||'Tài liệu','doc-title'),node('small',doc.created_at?new Date(doc.created_at).toLocaleDateString('vi-VN'):''));const status=node('td');status.append(node('span',statusText[doc.status]||doc.status,`badge ${doc.status}`));if(doc.error_code)status.append(node('span',pdfErrorText[doc.error_code] || 'Hãy làm mới trạng thái hoặc kiểm tra lại tệp.', 'error-code'));const actions=node('td',undefined,'document-actions');
    if (doc.status === 'processed') {
      actions.append(button('Hỏi từ PDF này', async () => {
        const epoch = sessionEpoch;
        if (!await navigate('assistant', {focus:true}) || epoch !== sessionEpoch) return;
        const selected = state.cache.get(doc.doc_id);
        if (selected?.status !== 'processed') throw new Error('PDF chưa sẵn sàng. Hãy làm mới thư viện.');
        setPinnedPolicy(null);
        state.selected.clear();
        state.selected.add(doc.doc_id);
        $('source-scope').value = 'documents';
        renderSources();
        $('question').focus();
      }, 'secondary'), button('Xem văn bản', () => openDocumentText(doc.doc_id), 'secondary'), button('Tải PDF', () => download(doc.doc_id)));
    }
    if (doc.status === 'awaiting_upload') {
      actions.append(button('Gửi xử lý', async () => {
        await trackDocument(await submitPdf(api, doc.doc_id, doc.s3_key));
      }, 'secondary'));
    }
    if(doc.status!=='deleting')actions.append(button('Đổi tên',async()=>{const title=prompt('Tên tài liệu mới',doc.title||doc.filename);if(!title?.trim())return;await api(`/documents/${doc.doc_id}`,{method:'PATCH',body:{title}});await loadDocs();}),button('Xóa',async()=>{if(!confirm(`Xóa vĩnh viễn PDF “${doc.title||doc.filename}” và dữ liệu trích xuất?`))return;await api(`/documents/${doc.doc_id}`,{method:'DELETE'});state.selected.delete(doc.doc_id);state.cache.delete(doc.doc_id);notify('Đã tiếp nhận yêu cầu xóa tài liệu.');await loadDocs();}));
    const pages = node('td', String(doc.page_count || '—'), 'document-pages');
    pages.setAttribute('aria-label', doc.page_count ? `${doc.page_count} trang` : 'Chưa có số trang');
    tr.append(name,status,pages,actions);$('documents-list').append(tr);}
  if(!state.docs.length){const row=node('tr');const td=node('td',state.docToken?'Trang này chưa có tài liệu. Chọn Xem thêm để tiếp tục.':'Chưa có tài liệu. Tải PDF đầu tiên của bạn ở phía trên.','empty-small');td.colSpan=4;row.append(td);$('documents-list').append(row);}
  applyDocumentFilters();
  renderSources();
}
function applyDocumentFilters() {
  const query = historySearchText($('document-filter').value).trim();
  const filter = $('document-status-filter').value;
  const working = new Set(['awaiting_upload', 'pending', 'processing', 'ocr_pending']);
  const docs = new Map(state.docs.map(doc => [doc.doc_id, doc]));
  let visible = 0;
  for (const row of $('documents-list').querySelectorAll('[data-document-id]')) {
    const doc = docs.get(row.dataset.documentId);
    const statusMatches = filter === 'all' || (filter === 'working' ? working.has(doc.status) : doc.status === filter);
    const textMatches = historySearchText(`${doc.title || ''} ${doc.filename || ''}`).includes(query);
    row.hidden = !statusMatches || !textMatches;
    if (!row.hidden) visible++;
  }
  $('document-results').textContent = `${visible} / ${state.docs.length} PDF đã tải danh sách${state.docToken ? ' · Chọn Xem thêm để tìm tiếp.' : ''}`;
}

function clearDocumentPreview() {
  documentPreview = null;
  $('document-text-title').textContent = 'Văn bản PDF';
  $('document-page-number').textContent = '';
  $('document-text-status').textContent = '';
  $('document-text-content').replaceChildren();
  $('document-citation-preview').classList.add('hidden');
  $('document-citation-preview').replaceChildren();
  $('document-text-full-page').open = true;
  $('document-text-find-tools').classList.add('hidden');
  $('document-text-find').value = '';
  $('document-text-matches').textContent = '';
  $('retry-document-text').classList.add('hidden');
  $('jump-document-page').classList.add('hidden');
  $('document-page-input').value = '';
  for (const id of ['previous-document-page', 'next-document-page', 'copy-document-page', 'download-document-page']) $(id).disabled = true;
}

function pdfTextMatches(text, phrase, fold) {
  const query = fold(phrase).replace(/\s+/gu, ' ').trim();
  if (!query) return [];
  let normalized = '';
  const offsets = [];
  for (const part of text.matchAll(/\s+|\P{M}\p{M}*|\p{M}+/gu)) {
    const piece = /^\s/u.test(part[0]) ? ' ' : fold(part[0]);
    normalized += piece;
    for (let i = 0; i < piece.length; i++) {
      offsets.push([part.index, part.index + part[0].length]);
    }
  }
  const matches = [];
  for (let index = normalized.indexOf(query); index !== -1; index = normalized.indexOf(query, index + query.length)) {
    matches.push([offsets[index][0], offsets[index + query.length - 1][1]]);
  }
  return matches;
}

function renderDocumentText() {
  const query = $('document-text-find').value.trim();
  const citation = documentPreview?.citation;
  let matches = 0;
  const fragments = (documentPreview?.chunks || []).map((text, chunk) => {
    const paragraph = node('p', undefined, 'document-text-fragment');
    const ranges = query ? pdfTextMatches(text, query, historySearchText)
      : citation?.chunk === chunk ? [citation.range] : [];
    let previous = 0;
    for (const [start, end] of ranges) {
      const mark = node('mark', text.slice(start, end), query ? undefined : 'document-citation-mark');
      paragraph.append(text.slice(previous, start), mark);
      previous = end;
    }
    if (query) matches += ranges.length;
    paragraph.append(text.slice(previous));
    return paragraph;
  });
  $('document-text-content').replaceChildren(...fragments);
  $('document-text-matches').textContent = query ? String(matches) + ' kết quả trong các đoạn hiển thị' : '';
}

function pdfCitationFocus(passage, question) {
  const markers = value => historySearchText(value).replace(/\s+/gu, ' ').match(/\b(?:ngay|tuan|thang|nam) thu \d{1,4}\b/gu) || [];
  const references = new Set(markers(question));
  if (references.size !== 1 || typeof Intl.Segmenter !== 'function') return null;
  const [reference] = references;
  if (markers(passage).filter(marker => marker === reference).length !== 1) return null;
  const compact = passage.replace(/\s+/gu, ' ').trim();
  const sentences = new Intl.Segmenter('vi', {granularity:'sentence'}).segment(compact);
  for (const {segment} of sentences) {
    const sentence = segment.trim();
    if (!markers(sentence).includes(reference)) continue;
    if (sentence.length > 240 || !/[.!?]$/u.test(sentence)) return null;
    const [match] = pdfTextMatches(passage, sentence, value => value.normalize('NFC'));
    return match || null;
  }
  return null;
}

function showPdfCitation(chunks, citedSource) {
  const excerpt = citedSource?.excerpt;
  if (typeof excerpt !== 'string' || !excerpt.trim()) return null;
  for (const [chunk, text] of chunks.entries()) {
    const [excerptRange] = pdfTextMatches(text, excerpt, value => value.normalize('NFC'));
    if (!excerptRange) continue;
    const passage = text.slice(...excerptRange);
    const focused = pdfCitationFocus(passage, citedSource.question);
    const range = focused ? focused.map(offset => offset + excerptRange[0]) : excerptRange;
    const preview = $('document-citation-preview');
    const paragraph = node('p');
    paragraph.append(node('mark', text.slice(...range), 'document-citation-mark'));
    const shorter = range[0] !== excerptRange[0] || range[1] !== excerptRange[1];
    preview.append(node('h3', shorter ? 'Câu chứa mốc được hỏi' : 'Đoạn được trích dẫn'), paragraph);
    if (shorter) {
      const details = node('details', undefined, 'document-citation-context');
      details.append(node('summary', 'Toàn bộ đoạn trích'), node('p', passage));
      preview.append(details);
    }
    preview.classList.remove('hidden');
    $('document-text-full-page').open = false;
    return {chunk, range};
  }
  return null;
}

async function openDocumentText(docId, page = 1, evidenceVersion = null, citedSource = null) {
  const dialog = $('document-text-dialog');
  const isCurrent = latestTasks.begin('document-preview');
  const search = !citedSource && documentPreview?.docId === docId ? $('document-text-find').value : '';
  clearDocumentPreview();
  documentPreview = {docId, page, evidenceVersion, citedSource};
  $('document-text-find').value = search;
  $('document-page-number').textContent = `Trang ${page}`;
  $('document-text-status').textContent = 'Đang tải văn bản…';
  if (!dialog.open) dialog.showModal();
  try {
    const pin = evidenceVersion ? '&extraction_version=' + encodeURIComponent(evidenceVersion) : '';
    const data = await api(`/documents/${encodeURIComponent(docId)}/text?page=${page}${pin}`);
    if (!isCurrent() || !dialog.open) return;
    if (evidenceVersion && data.extraction_version !== evidenceVersion) throw Object.assign(new Error('Phiên bản nguồn không khớp.'), {status:404});
    if (data.doc_id !== docId || data.page !== page || !Number.isInteger(data.page_count)
      || data.page_count < page || data.page_count > 100 || !Array.isArray(data.chunks)
      || data.chunks.some(chunk => typeof chunk !== 'string')) {
      throw new Error('Dữ liệu văn bản không hợp lệ.');
    }
    const citation = showPdfCitation(data.chunks, citedSource);
    documentPreview = {docId, page, evidenceVersion, citedSource, citation, chunks:data.chunks};
    $('document-text-title').textContent = data.title || 'Văn bản PDF';
    $('document-page-number').textContent = `Trang ${page} / ${data.page_count}`;
    $('document-text-status').textContent = data.truncated
      ? 'Văn bản dài. Hiển thị tối đa 20.000 ký tự của trang.'
      : data.chunks.length ? 'Các đoạn trích của trang' : 'Trang này không có văn bản trích xuất.';
    if (citedSource && !citation && data.chunks.length) {
      $('document-text-status').append(' · Chưa khớp nguyên văn đoạn trích trên trang này.');
    }
    $('document-text-find-tools').classList.toggle('hidden', !data.chunks.length);
    renderDocumentText();
    $('previous-document-page').disabled = page <= 1;
    $('next-document-page').disabled = page >= data.page_count;
    $('copy-document-page').disabled = !data.chunks.length;
    $('download-document-page').disabled = !data.chunks.length;
    $('document-page-input').max = data.page_count;
    $('document-page-input').value = page;
    $('jump-document-page').classList.toggle('hidden', data.page_count <= 1);
  } catch (error) {
    if (!isCurrent() || !dialog.open) return;
    $('document-text-status').textContent = [403,404,409,410].includes(error.status)
      ? 'Văn bản PDF hiện không còn truy cập được.'
      : 'Chưa tải được văn bản trang này.';
    $('retry-document-text').classList.toggle('hidden', [403,404,409,410].includes(error.status));
  }
}

$('document-filter').addEventListener('input', applyDocumentFilters);
$('document-status-filter').addEventListener('change', applyDocumentFilters);
$('document-text-find').addEventListener('input', renderDocumentText);
$('close-document-text').onclick = () => $('document-text-dialog').close();
$('document-text-dialog').addEventListener('close', () => {
  if (!$('document-text-dialog').open) {
    latestTasks.begin('document-preview');
    clearDocumentPreview();
  }
});
$('previous-document-page').onclick = () => openDocumentText(documentPreview.docId, documentPreview.page - 1, documentPreview.evidenceVersion);
$('next-document-page').onclick = () => openDocumentText(documentPreview.docId, documentPreview.page + 1, documentPreview.evidenceVersion);
$('retry-document-text').onclick = () => openDocumentText(documentPreview.docId, documentPreview.page, documentPreview.evidenceVersion, documentPreview.citedSource);
$('jump-document-page').onsubmit = event => {
  event.preventDefault();
  const input = $('document-page-input');
  const page = input.valueAsNumber;
  if (!documentPreview?.chunks || !input.reportValidity() || page === documentPreview.page) return;
  openDocumentText(documentPreview.docId, page, documentPreview.evidenceVersion);
};
$('copy-document-page').onclick = async () => {
  const preview = documentPreview;
  if (!preview?.chunks?.length) return;
  const control = $('copy-document-page');
  control.disabled = true;
  try {
    await navigator.clipboard.writeText(preview.chunks.join('\n\n'));
    if (documentPreview === preview) $('document-text-status').textContent = 'Đã sao chép văn bản trang.';
  } catch {
    if (documentPreview === preview) $('document-text-status').textContent = 'Bạn có thể chọn văn bản để sao chép thủ công.';
  } finally {
    if (documentPreview === preview) control.disabled = false;
  }
};
$('download-document-page').onclick = () => {
  const preview = documentPreview;
  if (!preview?.chunks?.length) return;
  const url = URL.createObjectURL(new Blob([preview.chunks.join('\n\n')], {type:'text/plain;charset=utf-8'}));
  const link = node('a');
  link.href = url;
  link.download = `policy-assistant-trang-${preview.page}.txt`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
async function trackDocument(docId) {
  const isCurrent = latestTasks.begin('document-processing');
  const status = $('upload-status');
  status.textContent = 'Đã gửi xử lý. Đang kiểm tra trạng thái PDF…';
  try {
    try { await loadDocs(); } catch { /* Status polling can still succeed. */ }
    const doc = await pollDocument(api, docId, {
      isCurrent,
      onStatus: item => {
        status.textContent = `${item.title || 'Tài liệu'} · ${statusText[item.status] || item.status}`;
      },
    });
    if (!isCurrent()) return;
    if (doc?.status === 'processed') status.textContent = 'PDF đã sẵn sàng. Chọn Hỏi từ PDF này trong thư viện.';
    else if (doc?.status === 'failed') status.textContent = pdfErrorText[doc.error_code] || 'PDF chưa xử lý được. Kiểm tra lỗi trong thư viện.';
    else if (doc?.status !== 'deleted') status.textContent = 'PDF vẫn đang xử lý. Dùng Làm mới để kiểm tra tiếp.';
    try { await loadDocs(); } catch { /* Keep the confirmed PDF status visible. */ }
  } catch (error) {
    if (!isCurrent()) return;
    status.textContent = 'Đã gửi xử lý. Hãy làm mới thư viện để kiểm tra trạng thái.';
    throw error;
  }
}
async function download(docId, isCurrent = () => true, evidenceVersion = null) {
  const pin = evidenceVersion ? '?source_version=' + encodeURIComponent(evidenceVersion) : '';
  const data = await api(`/documents/${encodeURIComponent(docId)}/download${pin}`);
  if (!isCurrent()) return;
  if (evidenceVersion && data.source_version !== evidenceVersion) throw Object.assign(new Error('Phiên bản nguồn không khớp.'), {status:404});
  const url = new URL(data.download_url);
  if (url.protocol !== 'https:') throw new Error('Đường dẫn tải không hợp lệ.');
  const anchor = node('a');
  anchor.href = url.href;
  anchor.rel = 'noopener noreferrer';
  anchor.download = 'policy-document.pdf';
  anchor.click();
}
function citationTitle(source) {
  return `${source.source_id} · ${source.title}${source.page ? ` — Trang ${source.page}` : ''}`;
}

const sourceScopeLabels = {
  all: 'chính sách chung + PDF cá nhân',
  policies: 'chỉ chính sách chung',
  documents: 'chỉ PDF đã chọn',
};

function citationValidity(source) {
  return source.effective_from || source.effective_until ? validityText(source) : '';
}

function answerScopeLabel(result) {
  if (result.source_policy_id) return (result.source_policy_title || result.source_policy_id) +
    (result.source_effective_on ? ' · ' + result.source_effective_on + ' (UTC+7)' : '');
  return sourceScopeLabels[result.source_scope] || sourceScopeLabels.all;
}

const answerPartLabels = {
  supported: 'Có nguồn',
  missing: 'Cần thêm thông tin',
  conflicting: 'Nguồn có khác biệt',
};

function answerWithSourceLabels(result) {
  if (!result.answer_parts?.length) return result.answer;
  return result.answer_parts.map(part => [
    answerPartLabels[part.status],
    part.text,
    part.source_ids.length ? `Nguồn ${part.source_ids.join(', ')}` : '',
  ].filter(Boolean).join('\n')).join('\n\n');
}

function renderAnswerParts(parts, sources, question) {
  const byId = new Map(sources.map(source => [source.source_id, source]));
  const list = node('ul', undefined, 'answer-parts');
  for (const part of parts) {
    const item = node('li', undefined, 'answer-part');
    item.dataset.status = part.status;
    item.append(node('strong', answerPartLabels[part.status], 'part-status'), node('p', part.text, 'answer-text'));
    const links = node('div', undefined, 'part-citations');
    for (const sourceId of part.source_ids) {
      const source = byId.get(sourceId);
      if (!source) continue;
      const action = button(sourceId, () => openCitation(source, question), 'secondary');
      action.setAttribute('aria-label', `Xem nguồn ${citationTitle(source)}`);
      links.append(action);
    }
    if (links.childElementCount) item.append(links);
    list.append(item);
  }
  return list;
}

function downloadAnswer(question, result, sources) {
  const citations = sources.map(source => [
    citationTitle(source),
    citationValidity(source),
    source.excerpt,
  ].filter(Boolean).join('\n'));
  const content = [
    'Policy Assistant',
    'Câu hỏi\n' + question,
    'Câu trả lời\n' + answerWithSourceLabels(result),
    'Phạm vi nguồn: ' + answerScopeLabel(result),
    ...(citations.length ? ['Đoạn trích tại thời điểm trả lời', ...citations] : ['Chưa đủ nguồn tham khảo']),
  ].join('\n\n');
  const url = URL.createObjectURL(new Blob([content], {type:'text/plain;charset=utf-8'}));
  const link = node('a');
  link.href = url;
  link.download = 'policy-assistant-cau-tra-loi.txt';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function compareCitations(sources, question, returnSource) {
  const dialog = $('policy-dialog');
  $('policy-dialog-title').textContent = 'Đối chiếu nguồn tham khảo';
  const cards = sources.map(source => {
    const card = node('article', undefined, 'comparison-source');
    const kind = source.doc_id ? 'PDF cá nhân' : 'Chính sách chung';
    card.append(node('p', kind, 'small muted'), node('h3', citationTitle(source)));
    const validity = citationValidity(source);
    if (validity) card.append(node('p', validity, 'small muted'));
    card.append(node('blockquote', source.excerpt || 'Đoạn trích chưa có trong lịch sử này.', 'citation-excerpt'));
    if (source.doc_id || source.policy_id) {
      const action = button('Mở nguồn', () => openCitation(source, question, () => compareCitations(sources, question, source)), 'secondary');
      action.setAttribute('aria-label', 'Mở nguồn ' + citationTitle(source));
      card.append(action);
    }
    return card;
  });
  $('policy-dialog-content').replaceChildren(...cards);
  if (!dialog.open) dialog.showModal();
  if (returnSource) cards[sources.indexOf(returnSource)]?.querySelector('button')?.focus();
}

async function openCitation(source, question, back) {
  const dialog = $('policy-dialog');
  const content = $('policy-dialog-content');
  const current = node('section');
  const quote = node('blockquote', source.excerpt || 'Đoạn trích chưa có trong lịch sử này.', 'citation-excerpt');
  $('policy-dialog-title').textContent = citationTitle(source);
  content.replaceChildren(node('h3', 'Đoạn trích dùng để trả lời'));
  const validity = citationValidity(source);
  if (validity) content.append(node('p', validity, 'small muted'));
  content.append(quote, current);
  const backButton = back && button('Về phần đối chiếu', back, 'secondary');
  if (backButton) content.prepend(backButton);
  if (!dialog.open) dialog.showModal();
  backButton?.focus();

  const epoch = sessionEpoch;
  const isCurrent = () => epoch === sessionEpoch && dialog.open && content.contains(current);
  if (source.doc_id) {
    const citedSource = {excerpt:source.excerpt, question};
    if (source.local_read && !source.document_extraction_version) {
      current.append(button('Mở trang PDF hiện tại', () => {
        dialog.close();
        return openDocumentText(source.doc_id, source.page, null, citedSource);
      }, 'secondary'));
      return;
    }
    if (!source.document_source_version && !source.document_extraction_version) {
      current.append(node('p', 'Lịch sử này không ghi phiên bản PDF. Đoạn trích đã lưu vẫn hiển thị.', 'small muted'));
      return;
    }
    const status = node('p', '', 'small muted');
    status.setAttribute('role', 'status');
    const action = button('Tải PDF gốc', async () => {
      status.textContent = 'Đang lấy liên kết tải PDF…';
      try {
        await download(source.doc_id, isCurrent, source.document_source_version);
        if (isCurrent()) status.textContent = 'Đã mở liên kết tải PDF.';
      } catch (error) {
        if (!isCurrent()) return;
        status.textContent = [403, 404].includes(error.status)
          ? 'PDF gốc không còn truy cập được.'
          : 'Chưa tải được PDF. Bạn có thể thử lại.';
      }
    }, 'secondary');
    if (source.document_extraction_version && Number.isInteger(source.page) && source.page >= 1 && source.page <= 100) {
      current.append(button('Xem văn bản trang', () => {
        dialog.close();
        return openDocumentText(source.doc_id, source.page, source.document_extraction_version, citedSource);
      }, 'secondary'));
    }
    if (source.document_source_version) current.append(action);
    current.append(status);
    return;
  }
  if (!source.policy_id) return;

  if (source.local_read && (!source.policy_version_id || !source.source_checksum)) {
    if (!source.source_effective_on) {
      current.append(button('Mở chính sách hiện tại', () => openLibraryPolicy(source.policy_id), 'secondary'));
    }
    return;
  }
  if (!source.policy_version_id || !source.source_checksum) {
    current.append(node('p', 'Lịch sử này không ghi mã phiên bản. Đoạn trích đã lưu vẫn hiển thị.', 'small muted'));
    return;
  }
  const status = node('p', 'Đang tải phiên bản đã trích dẫn…', 'small muted');
  status.setAttribute('role', 'status');
  current.append(node('h3', 'Phiên bản đã trích dẫn'), status);
  try {
    const policy = await api(`/policies/${encodeURIComponent(source.policy_id)}?version_id=${encodeURIComponent(source.policy_version_id)}`);
    if (!isCurrent()) return;
    if (policy.policy_id !== source.policy_id || policy.version_id !== source.policy_version_id || policy.content_checksum !== source.source_checksum) {
      status.textContent = 'Không xác minh được phiên bản trích dẫn. Đoạn trích đã lưu vẫn hiển thị.';
      return;
    }
    status.textContent = 'Phiên bản '+policy.version_number;
    showPolicy(policy, current);
  } catch (error) {
    if (!isCurrent()) return;
    status.textContent = [403,404,410].includes(error.status)
      ? 'Phiên bản trích dẫn không còn truy cập được. Đoạn trích đã lưu vẫn hiển thị.'
      : 'Chưa tải được phiên bản trích dẫn. Mở lại nguồn để thử lại.';
  }
}
function renderAnswer(question, result, target = $('answer-area'), inHistory = false, submitted = null) {
  if (!inHistory) {
    target.replaceChildren(node('div', question, 'question-bubble'));
  }
  const parts = result.answer_parts;
  const sources = result.citations || [];
  const label = result.grounded
    ? result.local_answer ? 'Trích từ nguồn' : parts?.some(part => part.status === 'missing') ? 'Có nguồn cho một phần câu hỏi' : 'Có nguồn tham khảo'
    : 'Chưa đủ thông tin';
  target.append(node('div', result.model_id ? 'AI · ' + label : label, 'answer-label'),
    parts?.length ? renderAnswerParts(parts, sources, question) : node('p', result.answer, 'answer-text'),
    node('small', 'Nguồn: ' + answerScopeLabel(result), 'small muted'));
  if (result.partial_sources) {
    target.append(node('p', 'Mới đọc được một phần nguồn. Chọn ít tài liệu hơn để tra cứu kỹ hơn.', 'small muted'));
  }
  if (sources.length) {
    const references = node('section', undefined, 'answer-references');
    references.append(node('h3', `Đoạn trích tham khảo (${sources.length})`));
    for (const source of sources) {
      const card = button('', () => openCitation(source, question), 'citation-card');
      card.append(node('strong', citationTitle(source)), node('span', '↗', 'citation-arrow'));
      card.lastElementChild.setAttribute('aria-hidden', 'true');
      references.append(card);
    }
    target.append(references);
  }
  if (!result.local_answer) renderFeedback(result,target);
  const actions = node('div', undefined, 'answer-actions');
  if (submitted) actions.append(button('Sửa câu hỏi', () => {
    const field = $('question');
    if (field.value.trim() && field.value !== question && !confirm('Thay nội dung câu hỏi đang soạn?')) return;
    $('source-scope').value = submitted.scope;
    state.selected.clear();
    for (const id of submitted.documentIds) state.selected.add(id);
    setPinnedPolicy(submitted.policy);
    setFollowupContext(submitted.context);
    field.value = question;
    updateQuestionControls();
    field.focus();
  }, 'secondary'));
  if (result.conversation_id) actions.append(button('Hỏi tiếp', () => startFollowup(question, result), 'secondary'));
  if (sources.length > 1) actions.append(button(`Đối chiếu ${sources.length} nguồn`, () => compareCitations(sources, question), 'secondary'));
  actions.append(button('Sao chép câu trả lời', async () => {
    if (!navigator.clipboard?.writeText) throw new Error('Trình duyệt chưa cấp quyền sao chép. Bạn có thể chọn và sao chép văn bản.');
    const epoch = sessionEpoch;
    const citations = sources.map(source => `${citationTitle(source)}\n${source.excerpt || ''}`);
    await navigator.clipboard.writeText([answerWithSourceLabels(result), ...(citations.length ? ['Nguồn tham khảo', ...citations] : [])].join('\n\n'));
    if (epoch === sessionEpoch) notify(citations.length ? 'Đã sao chép câu trả lời và các nguồn đi kèm.' : 'Đã sao chép câu trả lời.');
  }, 'secondary'));
  actions.append(button('Tải câu trả lời (.txt)', () => downloadAnswer(question, result, sources), 'secondary'));
  actions.append(button('Nhờ nhân viên hỗ trợ', () => prepareSupportDraft(question, result.answer)));
  target.append(actions);
  target.scrollTop = 0;
}
function renderFeedback(answer,target){
  const saved=feedbackStore.register(answer);if(!saved)return;
  const box=node('div',undefined,'answer-feedback'),heading=node('strong','Câu trả lời này có hữu ích?');
  const controls=node('div',undefined,'actions'),status=node('p','','small muted');status.setAttribute('role','status');
  const up=node('button','Hữu ích','secondary'),down=node('button','Chưa hữu ích','secondary'),clear=node('button','Rút đánh giá','text-button');
  const reasons=node('select');reasons.setAttribute('aria-label','Lý do đánh giá chưa hữu ích');reasons.append(new Option('Chọn lý do',''));for(const [key,label]of Object.entries(feedbackReasons))reasons.append(new Option(label,key));
  const send=node('button','Gửi đánh giá','secondary');const reasonRow=node('div',undefined,'feedback-reason hidden');reasonRow.append(reasons,send);
  for(const control of [up,down,clear,send])control.type='button';controls.append(up,down,clear);box.append(heading,controls,reasonRow,status);target.append(box);
  function render(){status.setAttribute('role','status');const value=feedbackStore.records.get(saved.conversation_id)?.feedback||{};up.setAttribute('aria-pressed',String(value.rating==='helpful'));down.setAttribute('aria-pressed',String(value.rating==='not_helpful'));clear.classList.toggle('hidden',!value.rating);status.textContent=value.rating==='helpful'?'Đã ghi nhận: hữu ích.':value.rating==='not_helpful'?`Đã ghi nhận: ${feedbackReasons[value.reason]||'chưa hữu ích'}.`:'Chỉ chia sẻ đánh giá có cấu trúc; không gửi thêm câu hỏi hoặc PDF cho quản trị.';}
  async function submit(rating,reason=null){const epoch=sessionEpoch;for(const c of [up,down,clear,send,reasons])c.disabled=true;status.textContent='Đang ghi nhận đánh giá…';try{await feedbackStore.update(saved.conversation_id,rating,reason);if(epoch!==sessionEpoch)return;reasonRow.classList.add('hidden');render();}catch(error){if(epoch!==sessionEpoch)return;status.textContent=error.status===429?'Đã hết hạn mức thay đổi phản hồi. Hãy thử lại sau.':error.message;status.setAttribute('role','alert');}finally{if(epoch===sessionEpoch)for(const c of [up,down,clear,send,reasons])c.disabled=false;}}
  up.onclick=()=>submit('helpful');down.onclick=()=>{reasonRow.classList.remove('hidden');reasons.value=feedbackStore.records.get(saved.conversation_id)?.feedback?.reason||'';reasons.focus();};clear.onclick=()=>submit(null);send.onclick=()=>{if(!reasons.value){status.textContent='Chọn lý do trước khi gửi đánh giá.';return;}submit('not_helpful',reasons.value);};render();
}
async function loadQuality(){
  needApi();const isCurrent=latestTasks.begin('quality');const month=$('quality-month').value;
  const report=await api(`/admin/quality${month?`?month=${encodeURIComponent(month)}`:''}`);if(!isCurrent())return;qualityReport=report;
  $('quality-month').replaceChildren();for(const value of report.available_months)$('quality-month').append(new Option(value,value,value===report.month,value===report.month));
  $('quality-overview').replaceChildren();for(const [label,value,note]of [['Câu trả lời đã lưu',report.counts.answers,'Từ khi bật theo dõi'],['Có nguồn trích dẫn',report.citation_rate===null?'—':`${report.citation_rate}%`,'Không phải điểm chính xác'],['Thời gian xử lý TB',report.average_response_ms===null?'—':`${(report.average_response_ms/1000).toFixed(2)} s`,'Trước bước lưu, phía máy chủ'],['Phản hồi hữu ích',report.helpful_rate===null?'—':`${report.helpful_rate}%`,`${report.counts.helpful+report.counts.not_helpful} đánh giá hiện ghi nhận`]]){const card=node('div',undefined,'usage-card');card.append(node('span',label),node('strong',String(value)),node('span',note));$('quality-overview').append(card);}
  const detail=$('quality-feedback');detail.replaceChildren(node('h3','Phản hồi và phạm vi nguồn'));if(!report.started_at)detail.append(node('p','Chưa có dữ liệu trong tháng này. Số liệu sẽ xuất hiện sau câu trả lời mới; không tự phân tích lại lịch sử cũ.','empty-small'));
  const meter=node('meter');meter.min=0;meter.max=Math.max(1,report.counts.helpful+report.counts.not_helpful);meter.value=report.counts.helpful;meter.setAttribute('aria-label',`${report.counts.helpful} hữu ích, ${report.counts.not_helpful} chưa hữu ích`);detail.append(meter,node('p',`Hữu ích: ${report.counts.helpful} · Chưa hữu ích: ${report.counts.not_helpful} · Chưa đủ nguồn: ${report.counts.refused}`,'small'));
  for(const [key,label]of Object.entries(feedbackReasons))detail.append(node('p',`${label}: ${report.counts['reason_'+key]}`,'small'));
  detail.append(node('p',`Phạm vi kết hợp: ${report.counts.scope_all} · Chính sách: ${report.counts.scope_policies} · PDF đã chọn: ${report.counts.scope_documents}`,'small muted'));$('export-quality').disabled=false;
}
$('quality-month').onchange=()=>guard($('quality-month'),loadQuality);$('refresh-quality').onclick=()=>guard($('refresh-quality'),loadQuality);
$('export-quality').onclick=()=>guard($('export-quality'),()=>{if(!qualityReport)throw new Error('Tải báo cáo trước khi xuất.');const url=URL.createObjectURL(new Blob([JSON.stringify(qualityReport,null,2)],{type:'application/json'}));const link=node('a');link.href=url;link.download=`policy-assistant-quality-${qualityReport.month}.json`;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});
function showPolicy(policy,target) {const card=node('article',undefined,'policy-card');card.append(node('div',`${policy.policy_id} / ${policy.category||'Chính sách'}`,'policy-meta'),node('h2',policy.title));if(policy.effective_from||policy.effective_until)card.append(node('p',validityText(policy),'small muted'));card.append(node('p',policy.content));target.append(card);}
function policyActions(policy, open = true) {
  const actions = node('div', undefined, 'policy-library-actions');
  const status = node('p', '', 'small muted');
  status.setAttribute('role', 'status');
  if (open) actions.append(button('Đọc chính sách', () => openLibraryPolicy(policy.policy_id), 'secondary'));
  const save = button('', () => {
    try {
      savedPolicies.toggle(policy);
      refreshPolicyBookmarks();
      status.textContent = savedPolicies.has(policy.policy_id) ? 'Đã lưu trên thiết bị này.' : 'Đã bỏ lưu.';
    } catch (error) {
      status.textContent = error.name === 'QuotaExceededError' || error.name === 'SecurityError'
        ? 'Trình duyệt chưa cho phép lưu trên thiết bị.' : error.message;
    }
  }, 'secondary');
  save.dataset.savedPolicy = policy.policy_id;
  updatePolicyBookmark(save);
  actions.append(save, button('Sao chép liên kết', async () => {
    const href = `${location.origin}${location.pathname}#policy/${policy.policy_id}`;
    try {
      await navigator.clipboard.writeText(href);
      status.textContent = 'Đã sao chép liên kết.';
    } catch {
      status.replaceChildren(node('span', 'Liên kết để sao chép'), node('code', href));
    }
  }), status);
  return actions;
}

function updatePolicyBookmark(control) {
  const saved = savedPolicies.has(control.dataset.savedPolicy);
  control.textContent = saved ? 'Bỏ lưu' : 'Lưu chính sách';
  control.setAttribute('aria-pressed', String(saved));
}

function refreshPolicyBookmarks() {
  $('saved-policy-count').textContent = savedPolicies.items.length;
  document.querySelectorAll('[data-saved-policy]').forEach(updatePolicyBookmark);
  if (policyLibraryMode === 'saved') renderSavedPolicies();
}

function policyCard(policy) {
  const card = node('article', undefined, 'policy-card policy-directory-card');
  card.append(node('div', [policy.category, policy.policy_id].filter(Boolean).join(' · '), 'policy-meta'), node('h2', policy.title));
  if (policy.effective_from || policy.effective_until) card.append(node('p', validityText(policy), 'small muted'));
  if (policy.content) {
    const excerpt = policy.content.trim().replace(/\s+/g, ' ');
    card.append(node('p', excerpt.length > 240 ? excerpt.slice(0, 240) + '…' : excerpt));
  }
  card.append(policyActions(policy));
  return card;
}

async function openLibraryPolicy(id) {
  const dialog = $('policy-dialog');
  const content = $('policy-dialog-content');
  const panel = node('div');
  content.replaceChildren(panel);
  $('policy-dialog-title').textContent = 'Chính sách';
  panel.append(node('p', 'Đang tải chính sách…', 'loading-state'));
  if (!dialog.open) dialog.showModal();
  const isCurrent = latestTasks.begin('policy-detail');
  try {
    const policy = await api(`/policies/${encodeURIComponent(id)}`);
    if (!isCurrent() || !dialog.open || !content.contains(panel)) return;
    if (policy.policy_id !== id) throw new Error('Dữ liệu chính sách không hợp lệ.');
    $('policy-dialog-title').textContent = policy.title;
    panel.replaceChildren();
    showPolicy(policy, panel);
    panel.append(policyActions(policy, false), button('Hỏi từ chính sách này', () => askFromPolicy(policy), 'secondary'));
    const dateForm=node('form',undefined,'actions');
    const dateLabel=node('label','Tra phiên bản theo ngày hiệu lực (UTC+7)');
    const day=node('input');
    day.type='date';
    day.required=true;
    dateLabel.append(day);
    const find=node('button','Tra theo ngày','secondary');
    find.type='submit';
    const historical=node('section');
    const historicalStatus=node('p','','small muted');
    historicalStatus.setAttribute('role','status');
    dateForm.append(dateLabel,find);
    panel.append(dateForm,historicalStatus,historical);
    dateForm.addEventListener('submit',event=>{
      event.preventDefault();
      guard(find,async()=>{
        const effectiveOn=day.value;
        if(!effectiveOn)return;
        historical.replaceChildren();
        historicalStatus.textContent='Đang tra phiên bản…';
        try{
          const exact=await api('/policies/'+encodeURIComponent(id)+'?effective_on='+encodeURIComponent(effectiveOn));
          if(!isCurrent()||!dialog.open||!content.contains(panel))return;
          if(exact.policy_id!==id||!exact.version_id)throw new Error('Thiếu phiên bản.');
          historicalStatus.textContent='Phiên bản '+exact.version_number;
          showPolicy(exact,historical);
          historical.append(button('Hỏi theo ngày này',()=>askFromPolicy(exact,effectiveOn),'secondary'));
        }catch(error){
          if(!isCurrent()||!dialog.open||!content.contains(panel))return;
          historicalStatus.textContent=error.status===404?'Không có phiên bản được công bố phù hợp ngày này.':'Không tra được phiên bản. Kiểm tra ngày và thử lại.';
        }
      });
    });
  } catch (error) {
    if (!isCurrent() || !dialog.open || !content.contains(panel)) return;
    panel.replaceChildren(node('p', error.status === 404
      ? 'Chính sách hiện không còn được công bố hoặc đã hết hiệu lực.'
      : 'Chưa tải được chính sách. Mở lại để thử lại.', 'empty-small'));
    const bookmark = savedPolicies.items.find(item => item.policy_id === id);
    if (bookmark) panel.append(policyActions(bookmark, false));
  }
}

function renderSavedPolicies() {
  const query = historySearchText($('policy-keyword').value).trim();
  const matches = savedPolicies.items.filter(item => historySearchText(`${item.title} ${item.policy_id}`).includes(query));
  $('policy-results').replaceChildren(...matches.map(policyCard));
  $('policy-library-status').textContent = `${matches.length} / ${savedPolicies.items.length} chính sách lưu trên thiết bị này`;
  if (!matches.length) $('policy-results').append(node('p', savedPolicies.items.length ? 'Chưa tìm thấy mục đã lưu phù hợp.' : 'Bạn chưa lưu chính sách nào.', 'empty-small'));
}

function setPolicyLibraryMode(mode) {
  latestTasks.begin('policies');
  policyLibraryMode = mode;
  state.policyToken = null;
  $('browse-policies').setAttribute('aria-pressed', String(mode === 'browse'));
  $('saved-policies').setAttribute('aria-pressed', String(mode === 'saved'));
  $('more-policies').classList.add('hidden');
  if (mode === 'saved') renderSavedPolicies();
  else {
    $('policy-results').replaceChildren();
    return searchPolicies();
  }
}

async function searchPolicies(more = false) {
  needApi();
  if (policyLibraryMode === 'saved') {
    renderSavedPolicies();
    return;
  }
  const isCurrent = latestTasks.begin('policies');
  if (!more) {
    state.policyKeyword = $('policy-keyword').value.trim();
    state.policyToken = null;
    $('policy-results').replaceChildren();
    $('more-policies').classList.add('hidden');
  }
  if (more && !state.policyToken) return;
  $('policy-library-status').textContent = 'Đang tìm chính sách…';
  const cursor = state.policyToken ? `&next_token=${encodeURIComponent(state.policyToken)}` : '';
  try {
    const result = await api(`/policies?browse=true&keyword=${encodeURIComponent(state.policyKeyword)}&limit=10${cursor}`);
    if (!isCurrent()) return;
    $('policy-results').append(...result.policies.map(policyCard));
    state.policyToken = result.next_token;
    $('more-policies').classList.toggle('hidden', !state.policyToken);
    const count = $('policy-results').children.length;
    $('policy-library-status').textContent = count || state.policyToken
      ? `${count} chính sách đã tải${state.policyToken ? ' · Còn trang tiếp theo' : ''}`
      : state.policyKeyword ? 'Không tìm thấy chính sách phù hợp.' : 'Chưa có chính sách đang có hiệu lực.';

  } catch (error) {
    if (!isCurrent()) return;
    $('policy-library-status').textContent = 'Chưa tải được kết quả.';
    throw error;
  }
}

function historySearchText(value) {
  return String(value ?? '').toLowerCase().normalize('NFD').replace(/\p{M}/gu, '').replaceAll('đ', 'd');
}

function applyHistoryFilters() {
  const terms = historySearchText($('history-filter').value).trim().split(/\s+/).filter(Boolean);
  const source = $('history-source-filter').value;
  const cards = [...$('history-list').querySelectorAll('[data-conversation-id]')];
  let visible = 0;
  for (const card of cards) {
    const matches = (source === 'all' || card.dataset.source === source)
      && terms.every(term => card.dataset.search.includes(term));
    card.hidden = !matches;
    if (matches) visible++;
  }
  const pagination = state.historyToken ? ' · Có thể tải thêm để tìm trong các cuộc hỏi đáp cũ hơn.' : '';
  $('history-results').textContent = cards.length
    ? `${visible} / ${cards.length} cuộc đã tải${pagination}`
    : state.historyToken ? 'Trang này chưa có cuộc hỏi đáp còn lưu. Chọn Tải thêm để tiếp tục.' : 'Chưa có cuộc hỏi đáp nào.';
}

async function putQuestionInComposer(value) {
  const field = $('question');
  const draft = field.value;
  if (draft.trim() && draft !== value && !confirm('Thay câu hỏi đang soạn?')) return;
  const epoch = sessionEpoch;
  if (state.view !== 'assistant' && !await navigate('assistant', {focus:true})) return;
  if (!state.user || epoch !== sessionEpoch || field.value !== draft) return;
  setFollowupContext(null);
  field.value = value;
  field.dispatchEvent(new Event('input', {bubbles:true}));
  field.focus();
}

async function loadHistory(more = false) {
  needApi();
  const isCurrent = latestTasks.begin('history');
  const list = $('history-list');
  if (more && !state.historyToken) return;
  $('history-results').textContent = 'Đang tải lịch sử…';
  let result;
  try {
    result = await api(`/conversations${more ? `?next_token=${encodeURIComponent(state.historyToken)}` : ''}`);
  } catch (error) {
    if (!isCurrent()) return;
    if (more || !state.localAnswers.length) {
      applyHistoryFilters();
      throw error;
    }
    result = {conversations:[], next_token:null};
    notify('Chưa tải được lịch sử trên dịch vụ. Các câu trả lời trong phiên này vẫn hiển thị.', true);
  }
  if (!isCurrent()) return;
  if (!more) list.replaceChildren();
  const existing = new Set([...list.querySelectorAll('[data-conversation-id]')].map(card => card.dataset.conversationId));
  const items = more ? result.conversations
    : [...state.localAnswers, ...result.conversations].sort((a,b) => Date.parse(b.created_at) - Date.parse(a.created_at));
  for (const item of items) {
    if (existing.has(item.conversation_id)) continue;
    const card = node('details', undefined, 'history-card');
    card.dataset.conversationId = item.conversation_id;
    card.dataset.source = item.grounded ? 'grounded' : 'unanswered';
    card.dataset.search = historySearchText([item.question, item.answer, ...(item.citations || []).map(source => source.title)].join(' '));
    card.open = !list.children.length;
    const summary = node('summary');
    const date = node('time', new Date(item.created_at).toLocaleString('vi-VN'), 'small');
    date.dateTime = item.created_at;
    const meta = node('span', undefined, 'history-meta');
    meta.append(date, node('span', item.grounded ? 'Có nguồn' : 'Thiếu nguồn', 'history-source'));
    summary.append(node('strong', item.question), meta);
    const body = node('div', undefined, 'history-body');
    renderAnswer(item.question, item, body, true);
    body.querySelector('.answer-actions').append(
      button('Dùng lại câu hỏi', () => putQuestionInComposer(item.question), 'secondary'),
      button('Xóa cuộc hỏi đáp', async () => {
        if (!confirm('Xóa cuộc hỏi đáp này?')) return;
        if (item.local_answer) {
          state.localAnswers = state.localAnswers.filter(saved => saved.conversation_id !== item.conversation_id);
        } else {
          await api(`/conversations/${encodeURIComponent(item.conversation_id)}`, {method:'DELETE'});
        }
        if (followupContext?.conversationId === item.conversation_id) setFollowupContext(null);
        for (const row of list.querySelectorAll('[data-conversation-id]')) {
          if (row.dataset.conversationId === item.conversation_id) row.remove();
        }
        applyHistoryFilters();
      }),
    );
    card.append(summary, body);
    list.append(card);
    existing.add(item.conversation_id);
  }
  state.historyToken = result.next_token;
  $('more-history').classList.toggle('hidden', !state.historyToken);
  applyHistoryFilters();
}

async function loadAudit(more=false){if(!can('audit.read'))return;const isCurrent=latestTasks.begin('audit');const result=await api(`/admin/audit${more&&state.auditToken?`?next_token=${encodeURIComponent(state.auditToken)}`:''}`);if(!isCurrent())return;if(!more)$('audit-list').replaceChildren();for(const item of result.events){const action=({'policy.put':'Công bố chính sách','policy.draft':'Lưu bản nháp','policy.restore_previous':'Khôi phục bản trước thành bản nháp','policy.publish':'Công bố chính sách','policy.archive':'Ngừng công bố','policy.archive.demo':'Ngừng công bố DEMO','policy.discard_draft':'Bỏ bản nháp','policy.delete':'Xóa chính sách','shop.save_draft':'Lưu nháp thông tin shop','shop.publish':'Công bố thông tin shop','shop.unpublish':'Ngừng công bố thông tin shop','shop.discard_draft':'Bỏ nháp thông tin shop','ticket.update':'Cập nhật hỗ trợ','ticket.delete':'Xóa yêu cầu hỗ trợ'})[item.action]||item.action;const row=node('div',`${action} · ${item.resource}`,'audit-event');row.append(node('small',`${new Date(item.event_id.split('#')[0]).toLocaleString('vi-VN')} · ${item.actor}`));$('audit-list').append(row);}state.auditToken=result.next_token;$('more-audit').classList.toggle('hidden',!state.auditToken);}
async function loadUsageOverview(){
  const isCurrent=latestTasks.begin('overview');
  const result=await api('/admin/overview');if(!isCurrent())return;$('usage-overview').replaceChildren();for(const [title,value,caption]of[['Lượt tải tháng này',result.usage.upload,`/ ${result.limits.uploads} lượt`],['Câu hỏi tháng này',result.usage.question,`/ ${result.limits.questions} lượt`],['Yêu cầu hỗ trợ tháng này',result.usage.ticket??0,`/ ${result.limits.tickets??200} lượt`],['Lượt gọi dịch vụ tháng này',result.usage.request??0,`/ ${result.limits.requests??100000} lượt`],['Dịch vụ AI',result.model_configured?'Đã cấu hình':'Chưa cấu hình',result.month]]){const card=node('div',undefined,'usage-card');card.append(node('span',title),node('strong',String(value)),node('span',caption));$('usage-overview').append(card);}
}
async function loadIntelligence(){
  if(!canReadIntelligence())return;
  const isCurrent=latestTasks.begin('intelligence');
  intelligence.loading();
  try{
    const result=await api('/admin/dashboard?days='+intelligence.days());
    if(isCurrent())intelligence.render(result);
  }catch{
    if(isCurrent())intelligence.failed();
  }
}
async function loadAdmin(){
  needApi();
  const loaders={overview:loadUsageOverview, policies:loadAdminPolicies, support:loadTicketQueue,
    shop:loadShopEditor, quality:loadQuality, audit:loadAudit, analysis:()=>analysisWorkspace.loadHistory(),
    compliance:()=>complianceWorkspace.load()};
  await Promise.all([...adminViews().map(view=>loaders[view]()),loadIntelligence()]);
}

function renderPolicyEditorStatus(){
  const r=policyEditor.record, busy=policyEditor.busy,dirty=policyEditor.dirty;
  const edit=can('policy.edit')&&r?.publication_state!=='deleted', publish=can('policy.publish');
  $('admin-policy-fields').disabled=busy;$('new-policy').disabled=busy||!can('policy.edit');
  $('admin-policy-fields').querySelectorAll('input,textarea').forEach(field=>{field.readOnly=!edit;});
  $('save-policy-draft').disabled=busy||!edit;
  $('policy-editor-heading').textContent=r?`Chỉnh sửa ${r.policy_id}`:'Soạn chính sách mới';
  $('policy-editor-badge').textContent=r?(policyStates[r.publication_state]||'Chưa công bố'):'Bản nháp';
  $('policy-editor-status').textContent=busy?'Đang xử lý…':dirty?'Có thay đổi chưa lưu. Lưu bản nháp để có thể công bố.':r?.draft?(r.publication_state==='published'?'Có bản nháp riêng. Thời hạn bản đã công bố được giữ nguyên.':'Bản nháp đã lưu. Xem lại nội dung trước khi công bố.'):r?.publication_state==='published'?`Bản đã công bố: ${validityStates[r.validity_state||'active']}. Mọi chỉnh sửa được lưu riêng thành bản nháp.`:r?'Chính sách chưa được dùng để trả lời khách hàng.':'Lưu bản nháp trước khi xem lại và công bố.';
  $('admin-policy-form').elements.policy_id.readOnly=!edit||Boolean(r);
  $('publish-policy').disabled=!publish||busy||dirty||r?.draft_state!=='approved';
  $('publish-policy').textContent='Công bố bản đã duyệt';
  $('archive-policy').disabled=!publish||busy||dirty||r?.publication_state!=='published';
  $('discard-policy-draft').disabled=!edit||busy||dirty||!r?.draft;
  reviewPolicy.disabled=!can('policy.review')||busy||dirty||!r?.draft;
  restorePolicy.disabled=!edit||busy||dirty||Boolean(r?.draft)||!r?.previous_publication?.snapshot;
  const reviewState=r?.draft_state||(r?.draft?'draft':null);
  reviewLabel.textContent=({draft:'Bản nháp',in_review:'Chờ duyệt',approved:'Đã duyệt'})[reviewState]||'';
  submitReview.disabled=!edit||busy||dirty||reviewState!=='draft';
  approveDraft.disabled=rejectDraft.disabled=!can('policy.approve')||busy||dirty||reviewState!=='in_review';
  versionHistory.disabled=!can('policy.read')||!r||busy;
}
async function reviewTransition(action, message) {
  const record=await policyEditor.transition(action);
  fillPolicyEditor(record);
  notify(message);
  await Promise.all([loadAdminPolicies(),loadAudit()]);
}
const reviewLabel=node('span',undefined,'policy-badge');
const submitReview=button('Gửi duyệt',()=>reviewTransition('submit_review','Đã gửi bản nháp để duyệt.'),'secondary');
const approveDraft=button('Duyệt bản nháp',()=>reviewTransition('approve','Đã duyệt phiên bản nháp.'),'secondary');
const rejectDraft=button('Trả lại bản nháp',()=>reviewTransition('reject_review','Đã trả lại bản nháp để chỉnh sửa.'),'secondary');
const versionHistory=button('Lịch sử phiên bản',openVersionHistory,'secondary');
const reviewActions=node('div',undefined,'actions');
reviewActions.append(reviewLabel,submitReview,approveDraft,rejectDraft,versionHistory);
$('admin-policy-fields').append(reviewActions);

async function openVersionHistory(){
  const record=policyEditor.record;
  if(!record)return;
  const dialog=$('policy-dialog');
  const area=node('section'), list=node('div'), display=node('div',undefined,'form-grid');
  const status=node('p','Đang tải lịch sử phiên bản…','small muted');
  status.setAttribute('role','status');
  area.append(status,list,display);
  const content=$('policy-dialog-content');
  content.replaceChildren(area);
  $('policy-dialog-title').textContent='Phiên bản · '+record.policy_id;
  if(!dialog.open)dialog.showModal();
  const epoch=sessionEpoch;
  const isCurrent=()=>epoch===sessionEpoch&&dialog.open&&content.contains(area);
  const url='/admin/policies/'+encodeURIComponent(record.policy_id);
  const pick=async(entry)=>{
    const current=latestTasks.begin('policy-version-preview');
    display.replaceChildren();
    const version=await api(url+'?version_id='+encodeURIComponent(entry.version_id));
    if(!isCurrent()||!current())return;
    if(version.policy_id!==record.policy_id||version.version_id!==entry.version_id||version.content_checksum!==entry.content_checksum){
      throw new Error('Phản hồi không khớp phiên bản đã chọn.');
    }
    const show=(title,policy)=>{
      const panel=node('section');
      panel.append(node('h3',title));
      showPolicy(policy,panel);
      display.append(panel);
    };
    show('Phiên bản '+version.version_number,version);
    if(record.current&&record.current_version_id!==version.version_id){
      show('Bản hiện tại', {...record.current,policy_id:record.policy_id});
    }
  };
  const more=async(token)=>{
    const result=await api(url+'?history=true'+(token?'&next_token='+encodeURIComponent(token):''));
    if(!isCurrent())return;
    status.textContent=result.versions.length||list.children.length?'Chọn bản để đọc và đối chiếu.':'Chưa có bản công bố.';
    for(const entry of result.versions){
      list.append(button('Bản '+entry.version_number+' · '+(policyStates[entry.publication_state]||'')+' · '+(entry.title||entry.policy_id),
        ()=>pick(entry),'secondary'));
    }
    if(result.next_token){
      const next=button('Xem thêm phiên bản',async()=>{await more(result.next_token);next.remove();},'secondary');
      list.append(next);
    }
  };
  try{await more();}catch(error){if(isCurrent()){status.textContent='Chưa tải được lịch sử phiên bản.';throw error;}}
}
const conflictReview = node('section', undefined, 'editor-card hidden');
const conflictResults = node('div');
const conflictStatus = node('p', '', 'small muted');
conflictStatus.setAttribute('role', 'status');
const reviewPolicy = button('Rà soát thay đổi và xung đột', async () => {
  const record = policyEditor.record;
  if (!record?.draft || policyEditor.dirty) return;
  const isCurrent = latestTasks.begin('policy-conflicts');
  conflictResults.replaceChildren();
  conflictStatus.textContent = 'Đang đối chiếu bản nháp…';
  try {
    const result = await api(`/admin/policies/${encodeURIComponent(record.policy_id)}?review=deadlines`);
    if (!isCurrent() || policyEditor.record !== record || policyEditor.dirty) return;
    if (result.revision !== record.revision) {
      conflictStatus.textContent = 'Bản nháp đã thay đổi. Hãy mở lại trước khi rà soát.';
      return;
    }
    conflictStatus.textContent = result.draft_deadlines
      ? `Đã đối chiếu ${result.checked_policies} chính sách. ${result.findings.length} khác biệt cần xác minh.${result.truncated ? ' Phạm vi rà soát đã chạm giới hạn.' : ''}`
      : 'Chưa tìm thấy dòng thời hạn theo mẫu. Ví dụ: Thời hạn hoàn ứng: 7 ngày làm việc.';
    if (result.changes) {
      const delta = node('section', undefined, 'comparison-source');
      delta.append(node('h3', 'Thay đổi so với bản công bố gần nhất'));
      if (!result.changes.length) delta.append(node('p', 'Chưa thấy thay đổi ở các thời hạn theo mẫu.', 'small muted'));
      for (const change of result.changes) {
        const card = node('article', undefined, 'comparison-source');
        card.append(node('h4', change.label));
        for (const [label, entries] of [['Bản đã công bố', change.before], ['Bản nháp', change.after]]) {
          if (!entries.length) continue;
          card.append(node('p', label, 'small muted'));
          for (const entry of entries) {
            card.append(node('blockquote', `Dòng ${entry.line} · ${entry.excerpt}`, 'citation-excerpt'));
          }
        }
        delta.append(card);
      }
      if (result.changes_truncated) delta.append(node('p', 'Chỉ hiển thị một phần thay đổi.', 'small muted'));
      conflictResults.append(delta);
    }
    if (result.findings.length) conflictResults.append(node('h3', 'Khác biệt với chính sách liên quan'));
    for (const finding of result.findings) {
      const card = node('article', undefined, 'comparison-source');
      card.append(node('h3', finding.label),
        node('p', `Bản nháp · dòng ${finding.draft.line}`, 'small muted'),
        node('blockquote', finding.draft.excerpt, 'citation-excerpt'),
        node('p', `${finding.published.title} · ${finding.published.policy_id} · dòng ${finding.published.line}`, 'small muted'),
        node('blockquote', finding.published.excerpt, 'citation-excerpt'),
        node('p', validityText({effective_from:finding.overlap_from, effective_until:finding.overlap_until || ''}), 'small muted'));
      conflictResults.append(card);
    }
  } catch (error) {
    if (!isCurrent() || policyEditor.record !== record) return;
    conflictStatus.textContent = 'Chưa rà soát được. Hãy kiểm tra bản nháp rồi thử lại.';
    throw error;
  }
}, 'secondary');
reviewPolicy.id = 'review-policy-deadlines';
conflictReview.append(node('h2', 'Rà soát xung đột'), node('p',
  'Đối chiếu các dòng thời hạn cùng nhãn. Hãy kiểm tra phạm vi áp dụng trước khi công bố.', 'small muted'),
  reviewPolicy, conflictStatus, conflictResults);
$('admin-policy-form').after(conflictReview);

const findingsReview=createConflictReview({
  node,button,can,request:(path,options)=>api(path,options),
  createCase:reference=>complianceWorkspace.create(reference),
  openSource:async reference=>{
    const dialog=$('policy-dialog');
    const content=$('policy-dialog-content');
    const status=node('p','Đang mở phiên bản đối chiếu…','small muted');
    content.replaceChildren(status);
    $('policy-dialog-title').textContent='Chứng cứ đối chiếu';
    if(!dialog.open)dialog.showModal();
    const current=latestTasks.begin('conflict-evidence');
    try{
      const source=await api('/admin/policies/'+encodeURIComponent(reference.policy_id)+'?version_id='+encodeURIComponent(reference.version_id));
      if(!current()||!dialog.open||!content.contains(status))return;
      if(source.policy_id!==reference.policy_id||source.version_id!==reference.version_id||source.content_checksum!==reference.checksum){
        status.textContent='Không xác minh được phiên bản đối chiếu.';
        return;
      }
      status.textContent='Dòng '+reference.line+' trong phiên bản '+reference.version_id;
      showPolicy(source,content);
    }catch{
      if(current()&&content.contains(status))status.textContent='Phiên bản đối chiếu hiện không truy cập được.';
    }
  },
});
conflictReview.after(findingsReview.root);
const analyzeDraft=button('Phân tích bản nháp này',()=>{
  const record=policyEditor.record;
  if(!can('analysis.run')||!record?.draft_version_id)return;
  adminSection('analysis',true);
  analysisWorkspace.prepare(record.policy_id,record.draft_version_id);
},'secondary hidden');
findingsReview.root.after(analyzeDraft);

const previousPolicy = node('details', undefined, 'policy-card hidden');
const previousPolicyContent = node('div');
const restorePolicy = button('Khôi phục thành bản nháp', async () => {
  if (!confirm('Dùng nội dung bản trước để tạo bản nháp?')) return;
  const record = await policyEditor.transition('restore_previous');
  fillPolicyEditor(record);
  notify('Đã khôi phục nội dung vào bản nháp. Hãy kiểm tra trước khi công bố.');
  await Promise.all([loadAdminPolicies(), loadAudit()]);
}, 'secondary');
restorePolicy.id = 'restore-policy';
previousPolicy.append(node('summary', 'Bản công bố trước'), previousPolicyContent, restorePolicy);
$('policy-live-preview').after(previousPolicy);

function renderPreviousPolicy(record) {
  const previous = record?.previous_publication;
  previousPolicy.open = false;
  previousPolicy.classList.toggle('hidden', !previous?.snapshot);
  previousPolicyContent.replaceChildren();
  if (!previous?.snapshot) return;
  if (previous.published_at) previousPolicyContent.append(node('p',
    new Date(previous.published_at).toLocaleString('vi-VN'), 'small muted'));
  previousPolicyContent.append(node('h3', previous.snapshot.title));
  try {
    previousPolicyContent.append(node('p', validityText(previous.snapshot), 'small muted'));
  } catch {
    previousPolicyContent.append(node('p', 'Thời hạn đã lưu không hợp lệ.', 'small muted'));
  }
  previousPolicyContent.append(node('p', previous.snapshot.content, 'citation-excerpt'));
  if (record.draft) previousPolicyContent.append(node('p', 'Xử lý bản nháp hiện có trước khi khôi phục.', 'small muted'));
}

function renderPolicyValidityPreview(){
  const form=$('admin-policy-form');
  try{$('policy-window-preview').textContent=validityText({effective_from:form.elements.effective_from.value,effective_until:form.elements.effective_until.value});}
  catch(error){$('policy-window-preview').textContent=error.message;}
}
function fillPolicyEditor(record){
  const form=$('admin-policy-form');form.reset();const fields=record?.draft||record?.current;
  form.elements.policy_id.value=record?.policy_id||'';
  for(const key of ['title','category','content','effective_from','effective_until'])form.elements[key].value=fields?.[key]||'';
  form.elements.keywords.value=(fields?.keywords||[]).join(', ');
  $('policy-live-preview').classList.toggle('hidden',!record?.current);
  $('policy-live-caption').textContent=record?.publication_state==='published'?`Bản đã công bố · ${validityStates[record.validity_state||'active']}`:'Xem bản đã ngừng công bố';
  try{$('policy-live-validity').textContent=record?.current?validityText(record.current):'';}
  catch{$('policy-live-validity').textContent='Thời hạn đã lưu không hợp lệ. Sửa ngày và lưu bản nháp để khắc phục.';}
  $('policy-live-title').textContent=record?.current?.title||'';$('policy-live-content').textContent=record?.current?.content||'';
  latestTasks.begin('policy-conflicts');
  conflictReview.classList.toggle('hidden', !record?.draft);
  conflictStatus.textContent = '';
  conflictResults.replaceChildren();
  findingsReview.reset(record);
  analyzeDraft.classList.toggle('hidden',!record?.draft_version_id||!can('analysis.run'));
  renderPreviousPolicy(record);renderPolicyEditorStatus();renderPolicyValidityPreview();
}
async function loadAdminPolicies(more=false){
  needApi();const epoch=++adminListEpoch;const keyword=adminPolicyKeyword;
  const result=await api(`/admin/policies?limit=20&keyword=${encodeURIComponent(keyword)}&validity=${encodeURIComponent($('admin-policy-validity').value)}${more&&adminPolicyToken?`&next_token=${encodeURIComponent(adminPolicyToken)}`:''}`);
  if(epoch!==adminListEpoch)return;if(!more)$('admin-policy-list').replaceChildren();
  for(const policy of result.policies){
    const row=node('article',undefined,'admin-policy-row'),info=node('div'),meta=node('div',undefined,'policy-row-meta');
    info.append(node('strong',policy.title),node('small',`${policy.policy_id} · ${policy.category||'Chưa phân nhóm'}`));
    meta.append(node('span',policyStates[policy.publication_state]||'Chưa công bố',`policy-badge ${policy.publication_state}`));
    if(policy.publication_state==='published')meta.append(node('span',validityStates[policy.validity_state||'active']||'Cần kiểm tra ngày',`validity-badge ${policy.validity_state||'active'}`));
    if(policy.has_draft)meta.append(node('span','Có bản nháp','policy-draft-flag'));
    const edit=button('Mở để sửa',async()=>{if(policyEditor.dirty&&!confirm('Bỏ thay đổi chưa lưu để mở chính sách khác?'))return;const record=await policyEditor.open(policy.policy_id);fillPolicyEditor(record);$('admin-policy-form').scrollIntoView({block:'start'});},'secondary');edit.setAttribute('aria-label',`Mở để sửa ${policy.policy_id}`);
    row.append(info,meta,edit);$('admin-policy-list').append(row);
  }
  adminPolicyToken=result.next_token;$('more-admin-policies').classList.toggle('hidden',!adminPolicyToken);
  if(!$('admin-policy-list').children.length&&!adminPolicyToken)$('admin-policy-list').append(node('p','Chưa có chính sách phù hợp. Chọn Soạn mới để bắt đầu.','empty-small'));
}

function updateScopeLabel(){
  if (pinnedPolicy) {
    $('scope-label').textContent = `Chỉ chính sách đã chọn · ${pinnedPolicy.title}`;
    return;
  }
  const scope=$('source-scope').value;
  $('scope-label').textContent=scope==='policies'?'Chỉ chính sách chung':scope==='documents'?`Chỉ PDF đã chọn (${state.selected.size})`:state.selected.size?`${state.selected.size} PDF đã chọn + chính sách chung`:'Chính sách chung + tài liệu gần đây';
}
const shopReadiness = node('p', '', 'small muted');
shopReadiness.setAttribute('role', 'status');
$('shop-editor-status').after(shopReadiness);

function shopMissingFields(profile) {
  if (!profile) return [];
  const missing = [];
  if (!profile.shop_name) missing.push('tên shop');
  if (profile.mode === 'live') {
    if (!profile.support_email && !profile.support_phone) missing.push('email hoặc số điện thoại');
    if (!profile.support_hours) missing.push('giờ hỗ trợ');
    if (!profile.returns_instructions) missing.push('hướng dẫn tiếp nhận đổi trả');
  }
  return missing;
}

function renderShopControls(){
  const busy=shopEditor.busy,r=shopEditor.record;
  const edit=can('shop.edit'),publish=can('shop.publish');
  const missing = shopMissingFields(r?.draft);
  shopReadiness.textContent = missing.length ? `Bản nháp cần bổ sung: ${missing.join(', ')}.` : '';
  $('shop-fields').disabled=busy||!shopEditor.loaded;$('reload-shop').disabled=busy;
  $('shop-mode').disabled=!edit;
  for(const key of Object.keys(shopFields))$('shop-'+key).readOnly=!edit;
  $('shop-confirm').disabled=!publish;
  $('save-shop').disabled=!edit;
  $('publish-shop').disabled=!publish||busy||shopEditor.dirty||!r?.draft||Boolean(missing.length);$('unpublish-shop').disabled=!publish||busy||shopEditor.dirty||!r?.current;$('discard-shop').disabled=!edit||busy||shopEditor.dirty||!r?.draft;
  $('shop-editor-status').textContent=busy?'Đang tải / cập nhật…':!shopEditor.loaded?'Chưa tải thông tin shop.':shopEditor.dirty?'Có thay đổi chưa lưu.':r?.draft?'Bản nháp đã lưu; khách vẫn thấy nội dung công bố trước đó.':r?.current?'Thông tin đang được công bố.':'Chưa có thông tin shop được công bố.';
}
function readShopForm(){const raw={mode:$('shop-mode').value};for(const key of Object.keys(shopFields))raw[key]=$('shop-'+key).value;return raw;}
function shopContact(key, value) {
  const email = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$/;
  if (key === 'support_email' && email.test(value)) {
    const [local, domain] = value.split('@');
    return 'mailto:' + encodeURIComponent(local) + '@' + domain;
  }
  if (key === 'support_phone' && /^[+0-9 ().-]{5,40}$/.test(value)) {
    const digits = value.replace(/[^0-9]/g, '');
    if (digits.length >= 5) return 'tel:' + (value.startsWith('+') ? '+' : '') + digits;
  }
  return '';
}

function shopCard(value, target, publishedAt) {
  target.replaceChildren();
  const customer = target.id === 'shop-profile';
  if (!value) {
    target.append(node('p', 'Shop chưa công bố thông tin vận hành.'));
  } else {
    const live = value.mode === 'live';
    target.append(node('span', live ? 'THÔNG TIN VẬN HÀNH' : 'DEMO — THÔNG TIN THỬ', 'policy-badge'), node('h2', value.shop_name));
    if (publishedAt && Number.isFinite(Date.parse(publishedAt))) {
      target.append(node('p', `Công bố lúc ${new Date(publishedAt).toLocaleString('vi-VN')}`, 'small muted'));
    }
    for (const [key, label] of Object.entries({
      support_email:'Email hỗ trợ', support_phone:'Điện thoại hỗ trợ', support_hours:'Giờ hỗ trợ',
      returns_instructions:'Tiếp nhận đổi trả', support_message:'Lời nhắn từ shop',
    })) {
      if (!value[key]) continue;
      const group = node('div', undefined, 'shop-detail');
      const href = customer && live ? shopContact(key, value[key]) : '';
      const body = node(href ? 'a' : 'p', value[key]);
      if (href) body.href = href;
      group.append(node('strong', label), body);
      target.append(group);
    }
  }
  if (customer) target.append(button('Mở mục Hỗ trợ', () => navigate('support', {focus:true}), 'secondary'));
}
function fillShopEditor(record){const raw=record?.draft||record?.current||{};for(const key of Object.keys(shopFields))$('shop-'+key).value=raw[key]||'';$('shop-mode').value=raw.mode||'demo';$('shop-confirm').checked=false;shopCard(record?.current,$('shop-current-preview'),record?.published_at);renderShopControls();}
async function loadShopProfile(){
  needApi();
  const isCurrent = latestTasks.begin('shop-profile');
  const data = await api('/shop');
  if (!isCurrent()) return;
  shopCard(data.profile, $('shop-profile'), data.published_at);
  $('shop-context').textContent = data.profile
    ? data.profile.mode === 'demo' ? `DEMO — ${data.profile.shop_name}. Thông tin chỉ để kiểm thử.` : `Shop: ${data.profile.shop_name}. Xem kênh liên hệ tại Thông tin shop.`
    : 'Shop chưa công bố thông tin vận hành. Nội dung DEMO chỉ để kiểm thử.';
  $('shop-context').classList.remove('hidden');
}
async function loadShopEditor(){if(shopEditor.dirty||shopEditor.busy)return;fillShopEditor(await shopEditor.load());}
for(const key of [...Object.keys(shopFields),'mode'])$('shop-'+key).addEventListener('input',()=>{$('shop-confirm').checked=false;shopEditor.markDirty();});
$('shop-form').onsubmit=event=>{event.preventDefault();guard($('save-shop'),async()=>{fillShopEditor(await shopEditor.save(readShopForm()));notify('Đã lưu nháp thông tin shop. Chưa công bố cho khách.');});};
$('reload-shop').onclick=()=>guard($('reload-shop'),async()=>{if(shopEditor.dirty&&!confirm('Bỏ thay đổi chưa lưu để tải lại thông tin shop?'))return;fillShopEditor(await shopEditor.load());});
for(const [id,action,promptText]of [['publish-shop','publish','Công bố bản nháp thông tin shop đã lưu cho mọi khách đã đăng nhập?'],['unpublish-shop','unpublish','Ngừng hiển thị thông tin shop cho khách?'],['discard-shop','discard_draft','Bỏ bản nháp thông tin shop đã lưu?']])$(id).onclick=()=>guard($(id),async()=>{if(!confirm(promptText))return;const confirmed=$('shop-confirm').checked;fillShopEditor(await shopEditor.act(action,confirmed));await loadShopProfile();await loadAudit();notify('Đã cập nhật trạng thái thông tin shop.');});
$('refresh-shop').onclick=()=>guard($('refresh-shop'),loadShopProfile);
function triageUnsaved(){return Boolean(supportClient.staff&&supportClient.record&&($('staff-ticket-priority').value!==(supportClient.record.priority||'normal')||$('staff-ticket-status').value!==supportClient.record.status));}
function ticketDraftUnsaved(){return Boolean($('ticket-reply-message').value.trim()||$('ticket-note-text').value.trim()||$('ticket-takeover-reason').value.trim()||triageUnsaved());}
function readSupportDraft() {
  return {
    subject: $('new-ticket-subject').value,
    message: $('new-ticket-message').value,
    consent: $('ticket-consent').checked,
    category: $('new-ticket-category').value,
    order_ref: $('new-ticket-order').value,
  };
}
function supportUnsaved() {
  const {subject, message, consent, category, order_ref} = readSupportDraft();
  return Boolean(subject.trim() || message.trim() || consent || category !== 'general' || order_ref.trim() || ticketDraftUnsaved());
}

const attachAnswer = button('Thêm câu trả lời vào yêu cầu', () => {
  const field = $('new-ticket-message');
  const message = [field.value.trimEnd(), 'Câu trả lời từ trợ lý:', supportAnswer].filter(Boolean).join('\n\n');
  if (message.length > field.maxLength) {
    throw new Error('Nội dung vượt 1.500 ký tự. Hãy rút ngắn yêu cầu hoặc tóm tắt câu trả lời bằng lời của bạn.');
  }
  field.value = message;
  $('ticket-consent').checked = false;
  setSupportAnswer('');
  field.focus();
}, 'secondary');
let supportAnswer = '';
$('new-ticket-message').after(attachAnswer);
setSupportAnswer('');

function setSupportAnswer(answer) {
  supportAnswer = answer;
  attachAnswer.classList.toggle('hidden', !answer);
}

async function prepareSupportDraft(question, answer) {
  const epoch = sessionEpoch;
  const draft = readSupportDraft();
  if (draft.message.trim() && !confirm('Thay nội dung yêu cầu đang soạn bằng câu hỏi này?')) return;
  if (!await navigate('support', {focus:true}) || epoch !== sessionEpoch || state.view !== 'support') return;
  if (JSON.stringify(readSupportDraft()) !== JSON.stringify(draft) || supportClient.busy) return;
  if (!draft.subject.trim()) $('new-ticket-subject').value = 'Cần làm rõ chính sách';
  const field = $('new-ticket-message');
  field.value = question.slice(0, field.maxLength);
  $('ticket-consent').checked = false;
  setSupportAnswer(answer);
  field.focus();
  notify(question.length > field.maxLength
    ? 'Đã chép phần đầu của câu hỏi. Hãy xem lại trước khi gửi.'
    : 'Đã chép câu hỏi vào bản nháp. Bạn có thể chọn thêm câu trả lời trước khi gửi.');
}

function renderSupportControls(){
  const r=supportClient.record,busy=supportClient.busy,staff=supportClient.staff,limit=(r?.message_count||0)>=20;
  const other=staff&&r?.assignment==='other';
  $('new-ticket-fields').disabled=busy;$('ticket-reply-fields').disabled=busy||other;
  $('ticket-staff-controls').classList.toggle('hidden',!staff||!r);
  $('ticket-note-fields').disabled=busy||!staff||!r||(r.internal_note_count||0)>=20;
  $('ticket-takeover-form').classList.toggle('hidden',!other);$('ticket-takeover-fields').disabled=busy||!other;
  $('claim-ticket').disabled=busy||!staff||!r||(r.assignment&&r.assignment!=='unassigned');
  $('release-ticket').disabled=busy||!staff||r?.assignment!=='mine';
  $('reload-ticket').disabled=busy||!r;
  $('ticket-reply-label').textContent=staff?'Nội dung gửi cho khách (không phải ghi chú nội bộ)':'Nội dung bổ sung';
  $('staff-ticket-status-label').classList.toggle('hidden',!staff);$('staff-ticket-priority-label').classList.toggle('hidden',!staff);
  $('ticket-reply-message').required=!staff;
  $('ticket-reply-message').disabled=busy||other||limit||(!staff&&r?.status==='closed');
  $('send-ticket-reply').disabled=busy||other||!r||(!staff&&(limit||r.status==='closed'));
  $('send-ticket-reply').textContent=staff?'Gửi phản hồi / Cập nhật':'Gửi bổ sung';
  $('close-own-ticket').classList.toggle('hidden',staff);$('delete-own-ticket').classList.toggle('hidden',staff);
  $('close-own-ticket').disabled=busy||!r||r.status==='closed';$('delete-own-ticket').disabled=busy||!r;
  $('close-ticket-dialog').disabled=busy;
}
function renderStaffTicket(){
  const r=supportClient.record,staff=supportClient.staff;
  $('ticket-internal-notes').replaceChildren();$('ticket-assignment-history').replaceChildren();$('ticket-assignment-label').textContent='';$('ticket-note-count').textContent='';
  if(!staff||!r)return;
  const label=id=>id===state.user?.profile?.sub?'Bạn':id?`Nhân viên ${id.slice(0,8)}`:'Chưa phân công';
  $('ticket-assignment-label').textContent=r.assignment==='mine'?'Bạn đang phụ trách yêu cầu này.':r.assignment==='other'?`${label(r.assigned_to)} đang phụ trách. Cần nhận bàn giao trước khi phản hồi hoặc đổi trạng thái.`:'Chưa có người phụ trách. Bạn có thể nhận yêu cầu.';
  $('ticket-note-count').textContent=`${r.internal_note_count||0}/20`;
  for(const note of r.internal_notes||[]){const card=node('article',undefined,'internal-note');card.append(node('strong',label(note.author)),node('small',new Date(note.created_at).toLocaleString('vi-VN')),node('p',note.body));$('ticket-internal-notes').append(card);}
  if(!r.internal_notes?.length)$('ticket-internal-notes').append(node('p','Chưa có ghi chú nội bộ.','small muted'));
  const verbs={claim:'Nhận phụ trách',release:'Trả về hàng đợi',takeover:'Nhận bàn giao'};
  for(const event of [...(r.assignment_events||[])].reverse()){const card=node('article',undefined,'assignment-event');card.append(node('strong',`${verbs[event.action]||'Thay đổi phân công'} · ${label(event.actor)}`),node('small',new Date(event.created_at).toLocaleString('vi-VN')));if(event.reason)card.append(node('p',event.reason));$('ticket-assignment-history').append(card);}
}
function showTicket({preserveDrafts=false}={}){
  const r=supportClient.record;if(!r)return;
  $('ticket-dialog-title').textContent=r.subject;
  $('ticket-dialog-meta').textContent=`#${r.ticket_id.slice(-8).toUpperCase()} · ${supportStates[r.status]} · ${supportCategories[r.category||'general']} · Ưu tiên: ${supportPriorities[r.priority||'normal']}${r.order_ref?` · Mã đơn khách cung cấp: ${r.order_ref}`:''} · ${r.message_count}/20 tin nhắn · Lưu đến ${new Date(r.expires_at*1000).toLocaleDateString('vi-VN')}`;
  $('ticket-thread').replaceChildren();
  for(const message of r.messages){const card=node('article',undefined,`support-message ${message.role}`);card.append(node('strong',message.role==='staff'?'Nhân viên hỗ trợ':supportClient.staff?'Khách hàng':'Bạn'),node('small',new Date(message.created_at).toLocaleString('vi-VN')),node('p',message.body));$('ticket-thread').append(card);}
  $('ticket-dialog-notice').classList.add('hidden');
  if(!preserveDrafts){$('ticket-reply-message').value='';$('staff-ticket-status').value=r.status;$('staff-ticket-priority').value=r.priority||'normal';$('ticket-note-form').reset();$('ticket-takeover-form').reset();}
  $('ticket-reply-note').textContent=supportClient.staff?'Phản hồi được gửi trong ứng dụng cho khách. Không gửi email tự động.':r.status==='closed'?'Yêu cầu đã đóng. Bạn có thể gửi yêu cầu mới nếu cần hỗ trợ thêm.':r.message_count>=20?'Đã đủ 20 tin nhắn. Bạn có thể đóng yêu cầu hoặc gửi yêu cầu mới.':'Nội dung bổ sung sẽ được chia sẻ với bộ phận hỗ trợ.';
  renderStaffTicket();renderSupportControls();if(!$('ticket-dialog').open)$('ticket-dialog').showModal();
}
function closeSupportDialog(){if(supportClient.busy)return;if(ticketDraftUnsaved()&&!confirm('Bỏ phản hồi, ghi chú hoặc thay đổi chưa lưu?'))return;$('ticket-reply-message').value='';$('ticket-note-form').reset();$('ticket-takeover-form').reset();$('ticket-dialog-notice').classList.add('hidden');$('ticket-dialog').close();}
function supportRow(row,staff){
  const card=node('article',undefined,'support-row'),head=node('div');head.append(node('strong',row.subject),node('small',`#${row.ticket_id.slice(-8).toUpperCase()} · ${new Date(row.updated_at).toLocaleString('vi-VN')} · ${row.message_count} tin nhắn`));
  head.append(node('small',`${supportCategories[row.category||'general']} · Ưu tiên: ${supportPriorities[row.priority||'normal']}${row.order_ref?` · Đơn: ${row.order_ref}`:''}`,`triage-meta ${row.priority||'normal'}`));
  if(staff)head.append(node('small',row.assignment==='mine'?'Bạn phụ trách':row.assignment==='other'?'Nhân viên khác phụ trách':'Chưa có người nhận','assignment-label'));
  if (!staff && row.last_staff_reply_at) {
    const replied = new Date(row.last_staff_reply_at);
    head.append(node('small', `Nhân viên phản hồi lúc ${replied.toLocaleString('vi-VN')}`, 'assignment-label'));
  }
  if (staff && row.customer_waiting_since) {
    const since = new Date(row.customer_waiting_since);
    head.append(node('small', `Chờ phản hồi từ ${since.toLocaleString('vi-VN')}`, 'assignment-label'));
  }
  const open=button('Xem yêu cầu',async()=>{if(ticketDraftUnsaved()&&!confirm('Bỏ các nội dung chưa lưu để mở yêu cầu khác?'))return;await supportClient.open(row,staff);showTicket();},'secondary');open.setAttribute('aria-label',`Mở yêu cầu ${row.ticket_id}`);
  card.append(head,node('span',supportStates[row.status],`support-status ${row.status}`),open);return card;
}
const customerTicketFilter = node('select');
for (const [value, label] of [
  ['all', 'Tất cả yêu cầu'], ['replied', 'Có phản hồi từ nhân viên'], ['active', 'Đang mở hoặc xử lý'],
]) {
  const option = node('option', label);
  option.value = value;
  customerTicketFilter.append(option);
}
const customerTicketFilterLabel = node('label');
customerTicketFilterLabel.append(node('span', 'Lọc yêu cầu'), customerTicketFilter);
const customerTicketStatus = node('p', '', 'small muted');
customerTicketStatus.setAttribute('role', 'status');
$('ticket-list').before(customerTicketFilterLabel, customerTicketStatus);
customerTicketFilter.addEventListener('change', renderCustomerTickets);

function renderCustomerTickets() {
  const rows = [...customerTicketRows.values()];
  const filter = customerTicketFilter.value;
  const visible = filter === 'replied'
    ? rows.filter(row => row.last_staff_reply_at).sort((a,b) => Date.parse(b.last_staff_reply_at) - Date.parse(a.last_staff_reply_at))
    : filter === 'active' ? rows.filter(row => ['open', 'in_progress'].includes(row.status)) : rows;
  const list = $('ticket-list');
  list.replaceChildren(...visible.map(row => supportRow(row, false)));
  customerTicketStatus.textContent = `Hiển thị ${visible.length}/${rows.length} yêu cầu đã tải.`;
  if (!visible.length) list.append(node('p',
    ticketToken ? 'Trang đã tải chưa có yêu cầu phù hợp. Hãy tải thêm.' : 'Chưa có yêu cầu phù hợp.',
    'empty-small'));
}

async function loadTickets(more=false){
  needApi();
  const epoch = ++ticketListEpoch;
  const cursor = more && ticketToken ? `&next_token=${encodeURIComponent(ticketToken)}` : '';
  const result = await api('/tickets?limit=20' + cursor);
  if (epoch !== ticketListEpoch) return;
  if (!more) customerTicketRows.clear();
  for (const row of result.tickets) customerTicketRows.set(row.ticket_id, row);
  ticketToken = result.next_token;
  $('more-tickets').classList.toggle('hidden', !ticketToken);
  renderCustomerTickets();
}
const adminQueueFilter = node('input');
adminQueueFilter.type = 'checkbox';
const adminQueueFilterLabel = node('label');
adminQueueFilterLabel.append(adminQueueFilter, node('span', 'Chỉ xem khách đang chờ phản hồi'));
const adminQueueStatus = node('p', '', 'small muted');
adminQueueStatus.setAttribute('role', 'status');
$('admin-ticket-list').before(adminQueueFilterLabel, adminQueueStatus);
adminQueueFilter.addEventListener('change', renderAdminQueue);

function resetAdminQueue() {
  adminQueueRows.clear();
  adminQueueFilter.checked = false;
  adminQueueStatus.textContent = '';
}

function renderAdminQueue() {
  const rows = [...adminQueueRows.values()];
  const waiting = rows.filter(row => row.customer_waiting_since);
  const visible = adminQueueFilter.checked
    ? waiting.sort((a,b) => Date.parse(a.customer_waiting_since) - Date.parse(b.customer_waiting_since))
    : rows;
  adminQueueStatus.textContent = `${waiting.length}/${rows.length} yêu cầu đã tải đang chờ phản hồi.`;
  const list = $('admin-ticket-list');
  list.replaceChildren(...visible.map(row => supportRow(row, true)));
  if (!visible.length) list.append(node('p',
    adminTicketToken ? 'Trang đã tải chưa có yêu cầu phù hợp. Hãy tải thêm.' : 'Chưa có yêu cầu phù hợp.',
    'empty-small'));
}

async function loadTicketQueue(more=false){
  needApi();const epoch=++adminTicketListEpoch,filter=$('admin-ticket-filter').value;
  const result=await api(`/admin/tickets?limit=20&assignee=${encodeURIComponent($('admin-ticket-assignee').value)}${filter?`&status=${encodeURIComponent(filter)}`:''}${$('admin-ticket-category').value?`&category=${encodeURIComponent($('admin-ticket-category').value)}`:''}${$('admin-ticket-priority').value?`&priority=${encodeURIComponent($('admin-ticket-priority').value)}`:''}${$('admin-ticket-order').value.trim()?`&order_ref=${encodeURIComponent($('admin-ticket-order').value.trim())}`:''}${more&&adminTicketToken?`&next_token=${encodeURIComponent(adminTicketToken)}`:''}`);if(epoch!==adminTicketListEpoch)return;
  if (!more) adminQueueRows.clear();
  for (const row of result.tickets) adminQueueRows.set(JSON.stringify([row.owner_id, row.ticket_id]), row);
  adminTicketToken = result.next_token;
  $('more-admin-tickets').classList.toggle('hidden', !adminTicketToken);
  renderAdminQueue();
}
async function refreshSupportLists(){
  await Promise.all([loadTickets(),can('support.read')&&loadTicketQueue(),loadAudit()]);
}

function adminSection(key,focus=false){
  const tabs=[...document.querySelectorAll('.admin-tabs [role="tab"]')];
  if(key&&!can(adminPermissions[key]))return;
  for(const tab of tabs){const active=tab.dataset.adminTarget===key;tab.setAttribute('aria-selected',String(active));tab.tabIndex=active?0:-1;if(active&&focus)tab.focus();}
  document.querySelectorAll('[data-admin-panel]').forEach(panel=>panel.classList.toggle('hidden',panel.dataset.adminPanel!==key));
}
document.addEventListener('click',event=>{const target=event.target.closest('[data-admin-target]');if(target)adminSection(target.dataset.adminTarget,target.getAttribute('role')!=='tab');});
document.querySelector('.admin-tabs').addEventListener('keydown',event=>{const tabs=[...document.querySelectorAll('.admin-tabs [role="tab"]:not(.hidden)')],i=tabs.indexOf(event.target);if(i<0||!['ArrowRight','ArrowLeft','Home','End'].includes(event.key))return;event.preventDefault();const next=event.key==='Home'?0:event.key==='End'?tabs.length-1:(i+(event.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;adminSection(tabs[next].dataset.adminTarget,true);});
$('guest-signin').onclick=()=>$('auth-button').click();
$('close-policy-dialog').onclick=()=>$('policy-dialog').close();
document.addEventListener('click',event=>{const nav=event.target.closest('[data-view]');if(nav)guard(nav,()=>navigate(nav.dataset.view,{focus:true}));const suggestion=event.target.closest('[data-question]');if(suggestion){if(!state.user){notify('Đăng nhập để đặt câu hỏi và xem nguồn trả lời.',true);$('auth-button').focus();return;}guard(suggestion, () => putQuestionInComposer(suggestion.dataset.question));}});
$('auth-button').addEventListener('click',()=>guard($('auth-button'),async()=>{if(!manager)throw new Error('Đăng nhập chưa được cấu hình.');if(signingOut)return;if(state.user){if(hasUnsavedWork()&&!confirm('Đăng xuất và bỏ các nội dung chưa gửi hoặc chưa lưu?'))return;signingOut=true;manager.stopSilentRenew();clearPrivateState();try{await manager.revokeTokens(['refresh_token']);}catch{}await manager.removeUser();location.assign(`${config.authDomain}/logout?client_id=${encodeURIComponent(config.clientId)}&logout_uri=${encodeURIComponent(location.origin+'/')}`);}else {
    const requested = location.hash.slice(1);
    const policy = policyLinkRoute(requested);
    const view = Object.hasOwn(labels, requested) ? requested : 'assistant';
    await manager.signinRedirect({state:{policy, view}});
  }}));
function updateQuestionControls() {
  const value = $('question').value;
  $('question-count').textContent = `${value.length.toLocaleString('vi-VN')} / 2.000 ký tự`;
  $('clear-question').disabled = !value.length;
}
$('question').addEventListener('input', updateQuestionControls);
$('clear-question').addEventListener('click', () => {
  $('question').value = '';
  updateQuestionControls();
  $('question').focus();
});
$('question').addEventListener('keydown', event => {
  if (event.key !== 'Enter' || !(event.ctrlKey || event.metaKey) || event.isComposing || event.repeat) return;
  event.preventDefault();
  if (state.user && !$('ask-button').disabled && $('question').value.trim()) $('question-form').requestSubmit();
});
$('answer-source-only').addEventListener('change', event => {
  if (!event.target.checked && followupContext?.local) setFollowupContext(null);
  $('answer-mode-note').classList.toggle('hidden', !event.target.checked);
});
$('question-form').addEventListener('submit',event=>{event.preventDefault();guard($('ask-button'),async()=>{
  needApi();const submittedDraft=$('question').value;const question=submittedDraft.trim();if(!question)return;
  const submittedPolicy = pinnedPolicy;
  const composerScope = $('source-scope').value;
  const composerDocuments = [...state.selected];
  const payload = questionPayload(question, composerDocuments, submittedPolicy ? 'policies' : composerScope);
  const epoch = sessionEpoch;
  if (submittedPolicy) {
    payload.policy_id = submittedPolicy.id;
    if (submittedPolicy.effectiveOn) payload.effective_on = submittedPolicy.effectiveOn;
  }
  const submittedContext = followupContext;
  if (submittedContext && !submittedContext.local) payload.context_conversation_id = submittedContext.conversationId;
  $('answer-area').setAttribute('aria-busy','true');$('answer-area').replaceChildren(node('p','Đang tìm nguồn và chuẩn bị câu trả lời…','loading-state'));
  try {
    const readSources = async () => {
      if (!can('answers.ask')) throw Object.assign(new Error('Tài khoản chưa có quyền hỏi đáp.'), {status:403});
      const sessionApi = (path) => {
        if (epoch !== sessionEpoch) throw Object.assign(new Error('Phiên đăng nhập đã thay đổi.'), {status:401});
        return api(path);
      };
      return extractAnswer(sessionApi, payload, {recentDocuments:state.docs, previousQuestion:submittedContext?.question});
    };
    let result;
    if ($('answer-source-only').checked || state.profile?.ai_available === false || submittedContext?.local) {
      result = await readSources();
    } else {
      try {
        result = await api('/ask', {method:'POST', body:payload});
      } catch (error) {
        if (epoch !== sessionEpoch) return;
        const modelDisabled = ['AI inference is disabled', 'AI model is not configured'].includes(error.message);
        if (error.status !== 503 || !modelDisabled) throw error;
        if (state.profile) state.profile.ai_available = false;
        const sourceOnly = $('answer-source-only');
        sourceOnly.checked = true;
        sourceOnly.disabled = true;
        $('answer-mode-note').classList.remove('hidden');
        result = await readSources();
      }
    }
    if (epoch !== sessionEpoch) return;
    if (typeof result?.answer !== 'string' || !result.answer.trim()) {
      throw new Error('Dịch vụ trả về câu trả lời không hợp lệ.');
    }
    if (result.local_answer) {
      result = {...result, question, conversation_id:'local-' + crypto.randomUUID(), created_at:new Date().toISOString()};
      state.localAnswers = [result, ...state.localAnswers].slice(0, 30);
    }
    renderAnswer(question, result, $('answer-area'), false, {
      scope: composerScope, documentIds: composerDocuments, policy: submittedPolicy, context: submittedContext,
    });
    if ($('question').value === submittedDraft && followupContext === submittedContext && pinnedPolicy === submittedPolicy) {
      setFollowupContext(null);
      $('question').value = '';
      updateQuestionControls();
    }
  }
  catch(error){if(epoch!==sessionEpoch)return;$('answer-area').replaceChildren(node('p','Chưa nhận được câu trả lời. Câu hỏi vẫn được giữ để bạn xem lại. Nếu kết nối bị ngắt, kiểm tra Lịch sử trước khi gửi lại.','empty-small'));throw error;}
  finally{if(epoch===sessionEpoch)$('answer-area').setAttribute('aria-busy','false');}
});});
$('upload-form').addEventListener('submit',event=>{event.preventDefault();guard($('upload-button'),async()=>{
  needApi();const epoch=sessionEpoch,isCurrent=()=>epoch===sessionEpoch;$('upload-status').textContent='Đang tải file…';
  let docId;
  try {
    docId = await uploadPdf(api, $('pdf-file').files[0], fetch, {keepSeparate:keepSeparate.checked,isCurrent});
  } catch (error) {
    if (!isCurrent()) return;
    if (error.uploadedDocId) {
      $('pdf-file').value = '';
      $('upload-status').textContent = 'Tệp đã tải lên. Kiểm tra trạng thái trong thư viện và chọn Gửi xử lý nếu còn chờ.';
      try { await loadDocs(); } catch { /* The refresh button remains available. */ }
    } else {
      $('upload-status').textContent = 'Chưa xác nhận tải lên. Xem thông báo và làm mới thư viện trước khi thử lại.';
    }
    if (isCurrent()) throw error;
    return;
  }
  if (!isCurrent()) return;
  $('pdf-file').value = '';
  keepSeparate.checked=false;
  await trackDocument(docId);
});});
$('refresh-documents').onclick=()=>guard($('refresh-documents'),()=>loadDocs());$('more-documents').onclick=()=>guard($('more-documents'),()=>loadDocs(true));$('more-sources').onclick=()=>guard($('more-sources'),()=>loadDocs(true));
$('browse-policies').onclick = () => guard($('browse-policies'), () => setPolicyLibraryMode('browse'));
$('saved-policies').onclick = () => setPolicyLibraryMode('saved');
$('policy-keyword').addEventListener('input', () => {
  if (policyLibraryMode === 'saved') renderSavedPolicies();
});
$('clear-policy-search').onclick = () => guard($('clear-policy-search'), async () => {
  $('policy-keyword').value = '';
  $('policy-keyword').focus();
  await searchPolicies();
});
$('policy-form').onsubmit=event=>{event.preventDefault();guard(event.submitter,()=>searchPolicies());};$('more-policies').onclick=()=>guard($('more-policies'),()=>searchPolicies(true));
$('refresh-history').onclick=()=>guard($('refresh-history'),()=>loadHistory());$('more-history').onclick=()=>guard($('more-history'),()=>loadHistory(true));$('refresh-admin').onclick=()=>guard($('refresh-admin'),loadAdmin);$('more-audit').onclick=()=>guard($('more-audit'),()=>loadAudit(true));
$('admin-policy-form').addEventListener('input',()=>{policyEditor.markDirty();renderPolicyValidityPreview();});
$('admin-policy-form').onsubmit=event=>{event.preventDefault();guard(event.submitter,async()=>{
  const raw=Object.fromEntries(new FormData(event.target));const record=await policyEditor.save(raw.policy_id.trim(),raw);fillPolicyEditor(record);notify(record.publication_state==='published'?'Đã lưu bản nháp. Bản đang công bố được giữ nguyên.':'Đã lưu bản nháp. Nội dung chưa được công bố.');await Promise.all([loadAdminPolicies(),loadAudit()]);
});};
$('new-policy').onclick=()=>guard($('new-policy'),()=>{if(policyEditor.dirty&&!confirm('Bỏ thay đổi chưa lưu để soạn chính sách mới?'))return;policyEditor.newPolicy();fillPolicyEditor(null);});
$('admin-policy-search').onsubmit=event=>{event.preventDefault();guard(event.submitter,()=>{adminPolicyKeyword=$('admin-policy-keyword').value.trim();return loadAdminPolicies();});};
$('more-admin-policies').onclick=()=>guard($('more-admin-policies'),()=>loadAdminPolicies(true));
for(const [id,action,message]of [['publish-policy','publish','Công bố nội dung đã lưu cho tất cả tài khoản?'],['archive-policy','archive','Ngừng công bố chính sách này? Nội dung được giữ lại để có thể công bố lại.'],['discard-policy-draft','discard_draft','Bỏ bản nháp đã lưu? Bản đang công bố được giữ nguyên.']]){
  $(id).onclick=()=>guard($(id),async()=>{if(!confirm(action==='publish'?`${message}\n${validityText(policyEditor.record?.draft||policyEditor.record?.current||{})}`:message))return;const record=await policyEditor.transition(action);fillPolicyEditor(record);notify(action==='publish'?'Đã công bố chính sách.':action==='archive'?'Đã ngừng công bố. Để công bố lại, hãy chuẩn bị bản nháp và gửi duyệt.':'Đã bỏ bản nháp; bản công bố được giữ nguyên.');await Promise.all([loadAdminPolicies(),loadAudit()]);});
}
function hasUnsavedWork(){return Boolean($('question').value.trim()||policyEditor.dirty||shopEditor.dirty||supportUnsaved());}
window.addEventListener('beforeunload',event=>{if(hasUnsavedWork()){event.preventDefault();event.returnValue='';}});
$('history-filter').addEventListener('input', applyHistoryFilters);
$('history-source-filter').addEventListener('change', applyHistoryFilters);
const sourcePanel = $('source-panel');
const sourceDialog = node('dialog', undefined, 'source-picker-dialog');
sourceDialog.id = 'source-picker-dialog';
sourceDialog.setAttribute('aria-labelledby', 'source-picker-title');
const sourceDialogHeading = node('header', undefined, 'ticket-dialog-heading');
const sourceDialogTitle = node('h2', 'Chọn nguồn tra cứu');
sourceDialogTitle.id = 'source-picker-title';
sourceDialogHeading.append(sourceDialogTitle, button('Xong', () => sourceDialog.close(), 'secondary'));
sourceDialog.append(sourceDialogHeading);
const sourcePanelHome = sourcePanel.parentElement;
document.body.append(sourceDialog);

sourceDialog.addEventListener('close', () => {
  // A close event can arrive after the picker has already been reopened.
  if (sourceDialog.open) return;
  sourcePanelHome.append(sourcePanel);
  if (state.view === 'assistant' && state.user) $('choose-source').focus();
});
$('choose-source').addEventListener('click', () => {
  if (pinnedPolicy) {
    pinnedPolicyBox.querySelector('button').focus();
    return;
  }
  if (window.matchMedia?.('(max-width: 800px)').matches) {
    sourceDialog.append(sourcePanel);
    sourceDialog.showModal();
  }
  $('source-scope').focus();
});
$('source-scope').addEventListener('change',()=>renderSources());
$('refresh-tickets').onclick=()=>guard($('refresh-tickets'),()=>loadTickets());
$('more-tickets').onclick=()=>guard($('more-tickets'),()=>loadTickets(true));
$('admin-ticket-filter').onchange=()=>guard($('admin-ticket-filter'),()=>loadTicketQueue());
for(const id of ['admin-ticket-category','admin-ticket-priority','admin-ticket-assignee'])$(id).onchange=()=>guard($(id),()=>loadTicketQueue());
$('ticket-lookup-form').onsubmit=event=>{event.preventDefault();guard(event.submitter,()=>loadTicketQueue());};
$('admin-ticket-order').oninput=()=>{adminTicketListEpoch++;adminTicketToken=null;resetAdminQueue();$('admin-ticket-list').replaceChildren();$('more-admin-tickets').classList.add('hidden');};
$('more-admin-tickets').onclick=()=>guard($('more-admin-tickets'),()=>loadTicketQueue(true));
$('close-ticket-dialog').onclick=closeSupportDialog;
$('ticket-dialog').addEventListener('cancel',event=>{event.preventDefault();closeSupportDialog();});
$('new-ticket-form').onsubmit=event=>{event.preventDefault();guard($('create-ticket'),async()=>{
  const epoch = sessionEpoch;
  await supportClient.create(readSupportDraft());
  if (epoch !== sessionEpoch) return;
  $('new-ticket-form').reset();
  setSupportAnswer('');
  if (state.view === 'support') showTicket();
  notify('Đã tiếp nhận yêu cầu. Bạn có thể theo dõi phản hồi trong Hỗ trợ.');
  await refreshSupportLists();
});};
$('ticket-reply-form').onsubmit=event=>{event.preventDefault();guard($('send-ticket-reply'),async()=>{
  await supportClient.update($('ticket-reply-message').value,$('staff-ticket-status').value,'reply',supportClient.staff?$('staff-ticket-priority').value:undefined);$('ticket-reply-message').value='';$('staff-ticket-status').value=supportClient.record.status;$('staff-ticket-priority').value=supportClient.record.priority||'normal';showTicket({preserveDrafts:true});notify('Đã cập nhật yêu cầu hỗ trợ.');await refreshSupportLists();
});};
for(const [id,action] of [['claim-ticket','claim'],['release-ticket','release']])$(id).onclick=()=>guard($(id),async()=>{await supportClient.staffAction(action);showTicket({preserveDrafts:true});notify(action==='claim'?'Bạn đã nhận phụ trách. Chưa gửi tin nhắn cho khách.':'Đã trả yêu cầu về hàng đợi.');await refreshSupportLists();});
$('ticket-note-form').onsubmit=event=>{event.preventDefault();guard($('save-ticket-note'),async()=>{await supportClient.staffAction('note',$('ticket-note-text').value);$('ticket-note-text').value='';showTicket({preserveDrafts:true});notify('Đã lưu ghi chú nội bộ. Không gửi cho khách.');await refreshSupportLists();});};
$('ticket-takeover-form').onsubmit=event=>{event.preventDefault();guard($('takeover-ticket'),async()=>{await supportClient.staffAction('takeover',$('ticket-takeover-reason').value);$('ticket-takeover-reason').value='';showTicket({preserveDrafts:true});notify('Đã nhận bàn giao và lưu lý do nội bộ.');await refreshSupportLists();});};
$('reload-ticket').onclick=()=>guard($('reload-ticket'),async()=>{if(ticketDraftUnsaved()&&!confirm('Tải lại sẽ bỏ nội dung chưa lưu trong yêu cầu này. Tiếp tục?'))return;const r=supportClient.record;await supportClient.open({ticket_id:r.ticket_id,owner_id:r.owner_id},supportClient.staff);showTicket();});
$('close-own-ticket').onclick=()=>guard($('close-own-ticket'),async()=>{if(!confirm('Đóng yêu cầu hỗ trợ này? Bạn vẫn có thể xem lại hoặc xóa nội dung.'))return;await supportClient.update('',null,'close');showTicket();await refreshSupportLists();});
$('delete-own-ticket').onclick=()=>guard($('delete-own-ticket'),async()=>{if(!confirm('Xóa vĩnh viễn toàn bộ yêu cầu và phản hồi? Không thể khôi phục từ ứng dụng.'))return;await supportClient.remove();$('ticket-dialog').close();$('ticket-thread').replaceChildren();$('ticket-reply-form').reset();notify('Đã xóa yêu cầu hỗ trợ.');await refreshSupportLists();});
$('export-tickets').onclick=()=>guard($('export-tickets'),async()=>{needApi();const items=[];let token;do{const result=await api(`/tickets?limit=50${token?`&next_token=${encodeURIComponent(token)}`:''}`);for(const row of result.tickets)items.push(await api(`/tickets/${encodeURIComponent(row.ticket_id)}`));token=result.next_token;}while(token);const url=URL.createObjectURL(new Blob([JSON.stringify(items,null,2)],{type:'application/json'}));const link=node('a');link.href=url;link.download='policy-assistant-support.json';link.click();URL.revokeObjectURL(url);});
$('export-history').onclick=()=>guard($('export-history'),async()=>{needApi();const items=[];let token;do{const result=await api(`/conversations${token?`?next_token=${encodeURIComponent(token)}`:''}`);items.push(...result.conversations);token=result.next_token;}while(token);const url=URL.createObjectURL(new Blob([JSON.stringify(items,null,2)],{type:'application/json'}));const link=node('a');link.href=url;link.download='policy-assistant-history.json';link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});
$('delete-account').onclick=()=>guard($('delete-account'),async()=>{needApi();if($('delete-confirmation').value!=='DELETE')throw new Error('Nhập chính xác DELETE để xác nhận.');if(!confirm('Xóa vĩnh viễn tài khoản, tất cả PDF và lịch sử? Không thể hoàn tác trong ứng dụng.'))return;await api('/account/delete',{method:'POST',body:{confirmation:'DELETE'}});signingOut=true;manager.stopSilentRenew();try{savedPolicies.removeAccount();}catch{}await manager.removeUser();clearPrivateState();notify('Đã tiếp nhận yêu cầu xóa. Tài khoản hiện bị chặn và dữ liệu sẽ được xóa ở nền.');});

async function start(){
  signedIn();renderShopControls();
  const response=await fetch('./config.json',{cache:'no-store'});if(!response.ok)throw new Error('Chưa tải được cấu hình ứng dụng.');config=await response.json();
  if(!config.apiBase||!config.clientId||!config.userPoolId||!config.authDomain){$('config-warning').classList.remove('hidden');$('auth-button').disabled=true;return;}
  const authDomain=new URL(config.authDomain);if(authDomain.protocol!=='https:')throw new Error('Địa chỉ đăng nhập phải dùng HTTPS.');config.authDomain=authDomain.origin;
  const issuer=`https://cognito-idp.${config.region}.amazonaws.com/${config.userPoolId}`;
  manager=new UserManager({authority:issuer,client_id:config.clientId,redirect_uri:location.origin+'/',post_logout_redirect_uri:location.origin+'/',response_type:'code',scope:'openid email profile',loadUserInfo:false,automaticSilentRenew:true,userStore:new WebStorageStateStore({store:sessionStorage}),stateStore:new WebStorageStateStore({store:sessionStorage}),metadata:{issuer,authorization_endpoint:config.authDomain+'/oauth2/authorize',token_endpoint:config.authDomain+'/oauth2/token',jwks_uri:issuer+'/.well-known/jwks.json',userinfo_endpoint:config.authDomain+'/oauth2/userInfo',revocation_endpoint:config.authDomain+'/oauth2/revoke'}});
  const query = new URLSearchParams(location.search);
  let callbackFailed = false;
  if (query.has('code') || query.has('error')) {
    try {
      state.user = await manager.signinRedirectCallback();
    } catch {
      state.user = null;
      callbackFailed = true;
    }
    const saved = state.user?.state;
    const linked = policyLinkRoute('policy/' + (saved?.policy || ''));
    const view = typeof saved?.view === 'string' && Object.hasOwn(labels, saved.view) ? saved.view : 'assistant';
    history.replaceState(null, '', location.pathname + (linked ? '#policy/' + linked : '#' + view));
  } else state.user = await manager.getUser();
  // Register after the initial load so later events can only update an active session.
  manager.events.addUserLoaded(user=>{
    if(state.user&&!signingOut)state.user=user;
    else manager.removeUser().catch(()=>{});
  });
  manager.events.addAccessTokenExpired(expireSession);
  api=createApi(config.apiBase,apiToken,fetch,()=>sessionEpoch,token=>{
    if(token===state.user?.id_token)expireSession();
  });
  if(state.user){
    try{state.profile=await api('/me');}catch(error){if(error.status!==401||state.user)throw error;}
    if(state.user){signedIn();try{await loadShopProfile();}catch{if(state.user){$('shop-context').textContent='Chưa tải được thông tin shop. Bạn có thể làm mới tại mục Thông tin shop.';$('shop-context').classList.remove('hidden');}}}
  }
  await navigate(location.hash.slice(1)||'assistant',{historyMode:'replace'});
  if (callbackFailed) notify('Đăng nhập chưa hoàn tất hoặc phiên xác thực đã hết hạn. Bạn có thể thử lại.', true);
}
window.addEventListener('pageshow',async event=>{if(!event.persisted||!manager)return;if(signingOut){await manager.removeUser();clearPrivateState();location.reload();return;}const stored=await manager.getUser();if(!stored||stored.expired)clearPrivateState();else if(stored.profile.sub!==state.user?.profile.sub)location.reload();});
start().catch(fail);
