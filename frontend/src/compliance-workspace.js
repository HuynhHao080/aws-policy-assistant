import {createComplianceOperations} from './compliance-operations.js';

const rootPath = '/admin/compliance/cases';
const labels = {
  OPEN: 'Chờ phân công', IN_REVIEW: 'Đang thẩm định', REMEDIATING: 'Đang khắc phục',
  DISMISSED: 'Đã bác bỏ', RESOLVED: 'Đã xác minh và đóng',
  ASSIGNED: 'Đã nhận', SUBMITTED: 'Chờ xác minh', VERIFIED: 'Đã xác minh',
};
const kinds = {date:'Mốc ngày', numeric:'Ngưỡng định lượng', obligation:'Nghĩa vụ',
  relationship:'Quan hệ chính sách', related_text:'Điều khoản liên quan'};
const events = {opened:'Mở hồ sơ', claim_review:'Nhận thẩm định', release_review:'Trả hồ sơ',
  decide:'Ghi quyết định', add_task:'Tạo việc', claim_task:'Nhận việc', release_task:'Trả việc', unassign_task:'Thu hồi việc',
  submit_task:'Nộp chứng cứ', return_task:'Yêu cầu sửa lại', verify_task:'Xác minh việc', resolve:'Đóng hồ sơ',
  reassign:'Chuyển giao',evaluate_escalations:'Ghi cảnh báo',acknowledge_escalation:'Xác nhận cảnh báo',
  set_hold:'Đặt bảo lưu',release_hold:'Gỡ bảo lưu',archive:'Đánh dấu lưu trữ',restore_archive:'Bỏ đánh dấu lưu trữ'};

export function createComplianceWorkspace({node, button, request, can, onOpen}) {
  const root = node('div', undefined, 'compliance-workspace');
  const queue = node('section', undefined, 'editor-card');
  const detail = node('section', undefined, 'editor-card');
  const status = node('p', '', 'small muted');
  status.setAttribute('role', 'status');
  const list = node('ul', undefined, 'analysis-history');
  const more = button('Xem thêm hồ sơ', () => load(true), 'secondary hidden');
  queue.append(node('h3', 'Hàng đợi hồ sơ'), button('Làm mới hàng đợi', () => load(), 'secondary'), list, more);
  const operations=createComplianceOperations({node,button,request,can,onSelect:id=>open(id)});
  root.append(operations.root,status,queue,detail);
  let current = null;
  let epoch = 0;
  let session = 0;
  let queueEpoch = 0;
  let next = null;
  let mutation = false;

  function path(id) { return rootPath + '/' + encodeURIComponent(id); }
  function stateMessage(error) {
    status.textContent = error.status === 409 ? 'Hồ sơ hoặc chứng cứ đã thay đổi. Tải lại trước khi thử lại.' :
      error.status === 403 ? 'Tài khoản này không có quyền thực hiện thao tác.' :
      error.message || 'Không thể tải hồ sơ.';
  }
  async function load(append=false) {
    if (!can('compliance.queue') || (append && !next)) return;
    const generation = ++queueEpoch;
    try {
      const response = await request(rootPath + (append ? '?next_token=' + encodeURIComponent(next) : ''));
      if (generation !== queueEpoch) return;
      next = response.next_token;
      if (!append || list.firstChild?.dataset.empty) list.replaceChildren();
      for (const row of response.cases) {
        const item = node('li');
        item.append(button(row.policy_id + ' · ' + kinds[row.kind] + ' · ' + labels[row.state],
          () => open(row.case_id), 'text-button'));
        list.append(item);
      }
      if (!list.children.length) {
        const empty=node('li','Chưa có hồ sơ.');
        empty.dataset.empty='true';
        list.append(empty);
      }
      more.classList.toggle('hidden', !next);
    } catch (error) {
      if (generation === queueEpoch) stateMessage(error);
    }
  }

  async function open(id) {
    if (mutation) return;
    const run = ++epoch;
    current = null;
    detail.replaceChildren();
    status.textContent = 'Đang tải hồ sơ…';
    try {
      if (!can('compliance.read') && can('compliance.audit')) {
        await showAudit(id, run);
      } else if (can('compliance.read')) {
        const row = await request(path(id));
        if (run === epoch) render(row);
      } else if (can('compliance.operate')) {
        detail.append(operations.casePanel(id));
      }
      if (run === epoch) status.textContent = '';
    } catch (error) {
      if (run === epoch) stateMessage(error);
    }
  }

  async function create(reference) {
    if (mutation || !can('compliance.create')) return;
    const signedIn = session;
    ++epoch;
    mutation = true;
    try {
      const row = await request(rootPath, {method:'POST', body:reference});
      if (signedIn !== session) return;
      onOpen();
      render(row);
      status.textContent = 'Đã mở hồ sơ cho phát hiện đã chọn.';
      void load();
    } catch (error) {
      if (signedIn === session) throw error;
    } finally {
      if (signedIn === session) mutation = false;
    }
  }

  async function update(action, fields={}) {
    if (!current || mutation) return;
    const run = epoch;
    mutation = true;
    try {
      const row = await request(path(current.case_id),
        {method:'PATCH', body:{action, expected_revision:current.revision, ...fields}});
      if (run !== epoch) return;
      render(row);
      status.textContent = 'Đã lưu thay đổi.';
      void load();
    } catch (error) {
      if (run === epoch) stateMessage(error);
    } finally {
      if (run === epoch) mutation = false;
    }
  }

  function editable(label, action, values={}, field='reason') {
    const form = node('form', undefined, 'compliance-form');
    const caption = node('label', field === 'title' ? 'Tên việc khắc phục' : 'Lý do và nhận định');
    const input = node(field === 'title' ? 'input' : 'textarea');
    input.required = true;
    input.maxLength = field === 'title' ? 180 : 700;
    if (input.tagName === 'TEXTAREA') input.rows=2;
    caption.append(input);
    const submit = node('button', label, 'secondary');
    submit.type = 'submit';
    form.append(caption, submit);
    form.onsubmit = event => {
      event.preventDefault();
      if (input.value.trim()) update(action, {...values, [field]:input.value.trim()});
      else input.focus();
    };
    return form;
  }

  function remediationForm(row, task) {
    const form = node('form', undefined, 'compliance-form');
    const select = node('select');
    const policies = [row.finding.draft.policy_id, row.finding.published.policy_id];
    for (const identifier of new Set(policies)) {
      const option = node('option', identifier);
      option.value = identifier;
      select.append(option);
    }
    const version = node('input');
    version.required = true;
    version.pattern = 'v[0-9]{12}-[a-f0-9]{32}';
    version.maxLength = 46;
    const line = node('input');
    Object.assign(line, {type:'number', min:'1', max:'10000', step:'1', required:true});
    const reason = node('textarea');
    Object.assign(reason, {required:true, maxLength:700, rows:2});
    const caption=(label,input)=>{const element=node('label',label);element.append(input);return element;};
    const preview = node('pre', '', 'compliance-preview hidden');
    const previewButton = button('Lấy phiên bản đang công bố', async () => {
      const run = epoch, identifier = select.value;
      const policy = await request('/admin/policies/' + encodeURIComponent(identifier));
      if (run !== epoch || !form.isConnected || select.value !== identifier) return;
      if (!policy.current_version_id || policy.publication_state !== 'published') {
        status.textContent = 'Chính sách chưa có bản đang công bố.';
        return;
      }
      version.value = policy.current_version_id;
      preview.textContent = policy.current.content.split(/\r\n|[\n\r\v\f\u001c-\u001e\u0085\u2028\u2029]/)
        .map((entry,index)=>String(index+1)+'. '+entry).join('\n');
      preview.classList.remove('hidden');
    }, 'secondary');
    select.onchange=()=>{version.value='';preview.classList.add('hidden');preview.replaceChildren();};
    const submit=node('button','Nộp chứng cứ khắc phục','secondary');
    submit.type='submit';
    form.append(caption('Chính sách đã sửa',select), previewButton, preview, caption('Mã phiên bản',version),
      caption('Dòng chứa điều khoản đã sửa',line), caption('Giải thích thay đổi',reason), submit);
    form.onsubmit=event=>{
      event.preventDefault();
      if (!reason.value.trim()) {reason.focus();return;}
      update('submit_task',{task_id:task.task_id,policy_id:select.value,version_id:version.value,
        line:line.valueAsNumber,reason:reason.value.trim()});
    };
    return form;
  }

  function proof(reference) {
    const block=node('div',undefined,'analysis-evidence');
    const excerpt=node('p', undefined, 'small');
    excerpt.setAttribute('role','status');
    block.append(node('p',reference.policy_id+' · dòng '+reference.line),
      node('p',reference.version_id,'small analysis-version'),
      button('Mở chứng cứ đã nộp',async()=>{
        const run=epoch;
        excerpt.textContent='Đang kiểm tra phiên bản…';
        try {
          const source=await request('/admin/policies/'+encodeURIComponent(reference.policy_id)+
            '?version_id='+encodeURIComponent(reference.version_id));
          if (run!==epoch) return;
          const line=source.content?.split(/\r\n|[\n\r\v\f\u001c-\u001e\u0085\u2028\u2029]/)[reference.line-1]?.trim();
          if (source.policy_id!==reference.policy_id || source.version_id!==reference.version_id ||
              source.content_checksum!==reference.checksum || !line) throw new Error('stale');
          const digest=await globalThis.crypto.subtle.digest('SHA-256',new TextEncoder().encode(line));
          if (run!==epoch) return;
          const hash=Array.from(new Uint8Array(digest), byte=>byte.toString(16).padStart(2,'0')).join('');
          excerpt.textContent=hash===reference.line_checksum?line:'Dòng chứng cứ đã thay đổi.';
        } catch {
          if (run===epoch) excerpt.textContent='Không mở được chứng cứ theo đúng phiên bản.';
        }
      },'secondary'),excerpt);
    return block;
  }

  function render(row) {
    current = row;
    detail.replaceChildren(node('h3', 'Hồ sơ · ' + row.policy_id), node('p', labels[row.state], 'policy-badge'),
      node('p', row.reviewer ? 'Người thẩm định · ' + row.reviewer : 'Chưa phân công người thẩm định', 'small muted'),
      button('Tải lại hồ sơ', () => open(row.case_id), 'secondary'));
    const pair = node('div', undefined, 'form-grid');
    for (const [label, ref] of [['Bản nháp gốc', row.finding.draft], ['Bản công bố đối chiếu', row.finding.published]]) {
      const card = node('section', undefined, 'comparison-source');
      card.append(node('h4',label),node('p',ref.policy_id+' · dòng '+ref.line),
        node('p',ref.version_id,'small analysis-version'),node('blockquote',ref.excerpt,'citation-excerpt'));
      pair.append(card);
    }
    detail.append(pair);
    if (row.viewer.can_claim_review) detail.append(button('Nhận thẩm định',()=>update('claim_review'),'secondary'));
    if (row.viewer.reviewer && ['IN_REVIEW','REMEDIATING'].includes(row.state)) {
      detail.append(button('Trả hồ sơ về hàng đợi',()=>update('release_review'),'secondary'));
    }
    if (row.viewer.reviewer && row.state==='IN_REVIEW') {
      detail.append(editable('Xác nhận phát hiện','decide',{decision:'confirm'}),
        editable('Bác bỏ phát hiện','decide',{decision:'dismiss'}));
    }
    if (row.decision) {
      const label=row.decision.outcome==='confirm'?'Đã xác nhận':'Đã bác bỏ';
      detail.append(node('h4','Quyết định thẩm định · '+label),node('p',row.decision.reason));
    }
    if (row.state==='REMEDIATING' && row.viewer.reviewer && row.tasks.length<8) {
      detail.append(editable('Tạo việc khắc phục','add_task',{},'title'));
    }
    for (const task of row.tasks) {
      const item=node('article',undefined,'comparison-source');
      const id={task_id:task.task_id};
      const mine=task.assignee===row.viewer.subject;
      item.append(node('h4',task.title),node('p',task.state==='OPEN'?'Chờ người nhận':labels[task.state],'policy-badge'));
      if (task.assignee) item.append(node('p','Người thực hiện · '+task.assignee,'small muted'));
      if (task.evidence) item.append(proof(task.evidence),node('p',task.work_note));
      if (task.review) item.append(node('p',task.review.reason,'small muted'));
      if (row.state==='REMEDIATING') {
        if (task.state==='OPEN' && row.viewer.can_remediate) {
          item.append(button('Nhận việc',()=>update('claim_task',id),'secondary'));
        }
        if (task.state==='ASSIGNED' && row.viewer.can_remediate && mine) {
          item.append(button('Trả việc',()=>update('release_task',id),'secondary'),remediationForm(row,task));
        }
        if (task.state==='ASSIGNED' && row.viewer.reviewer) {
          item.append(button('Thu hồi phân công',()=>update('unassign_task',id),'secondary'));
        }
        if (row.viewer.reviewer && ['SUBMITTED','VERIFIED'].includes(task.state)) {
          if (task.state==='SUBMITTED') item.append(editable('Xác minh việc','verify_task',id));
          item.append(editable('Yêu cầu sửa lại','return_task',id));
        }
      }
      detail.append(item);
    }
    if (row.state==='REMEDIATING' && row.viewer.reviewer && row.tasks.length && row.tasks.every(task=>task.state==='VERIFIED')) {
      detail.append(editable('Đóng hồ sơ đã xác minh','resolve'));
    }
    if (row.resolution) detail.append(node('h4','Kết luận khắc phục'),node('p',row.resolution.reason));
    if (can('compliance.audit')) detail.append(button('Mở báo cáo kiểm toán',()=>{
      if(!mutation) return showAudit(row.case_id,++epoch);
    },'secondary'));
    if (can('compliance.operate')) detail.append(operations.casePanel(row.case_id));
  }

  async function showAudit(id, run, token=null) {
    current=null;
    detail.replaceChildren(node('p','Đang tải báo cáo kiểm toán…','small muted'));
    const result=await request(path(id)+'/audit'+(token?'?next_token='+encodeURIComponent(token):''));
    if (run!==epoch) return;
    current=null;
    detail.replaceChildren(node('h3','Báo cáo kiểm toán · '+result.case.policy_id),
      node('p',labels[result.case.state],'policy-badge'));
    for (const ref of result.evidence) detail.append(node('p',ref.policy_id+' · dòng '+ref.line+' · '+ref.version_id,'small analysis-version'));
    if (result.remediation.length) {
      detail.append(node('h4','Chứng cứ khắc phục'));
      for (const task of result.remediation) {
        const ref=task.evidence;
        detail.append(node('p',labels[task.state]+(ref?' · '+ref.policy_id+' · dòng '+ref.line+' · '+ref.version_id:''),
          'small analysis-version'));
      }
    }
    detail.append(node('h4','Lịch sử thao tác'));
    const history=node('ol');
    for (const event of result.events) {
      history.append(node('li',event.event_id.replace(/^0+/,'')+' · '+events[event.action]+' · '+new Date(event.at).toLocaleString('vi-VN')+' · '+event.actor));
    }
    detail.append(history);
    if (token) detail.append(button('Trang đầu',()=>showAudit(id,++epoch),'secondary'));
    if (result.next_token) detail.append(button('Trang kiểm toán tiếp theo',()=>showAudit(id,++epoch,result.next_token),'secondary'));
    if (can('compliance.read')) detail.append(button('Về hồ sơ',()=>open(id),'secondary'));
    if (can('compliance.operate')) detail.append(operations.casePanel(id));
  }

  function clear() {
    session++;
    epoch++;
    queueEpoch++;
    current=null;
    next=null;
    mutation=false;
    list.replaceChildren();
    more.classList.add('hidden');
    status.textContent='';
    operations.clear();
    detail.replaceChildren(node('p','Chọn một hồ sơ để xem chi tiết.','small muted'));
  }
  clear();
  return {root, load:()=>Promise.all([load(),operations.load()]), create, clear};
}
