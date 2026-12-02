const operationsPath='/admin/compliance/operations';
const casePath=id=>'/admin/compliance/cases/'+encodeURIComponent(id)+'/operations';
const rules={unassigned:'Quá hạn phân công',review_overdue:'Quá hạn thẩm định',review_approaching:'Sắp đến hạn thẩm định',
  task_overdue:'Quá hạn khắc phục',task_approaching:'Sắp đến hạn khắc phục',reviewer_ineligible:'Người duyệt mất điều kiện'};
const auditLabels={reassign:'Chuyển giao',evaluate_escalations:'Ghi cảnh báo',acknowledge_escalation:'Xác nhận cảnh báo',
  set_hold:'Đặt bảo lưu',release_hold:'Gỡ bảo lưu',archive:'Đánh dấu lưu trữ',restore_archive:'Bỏ đánh dấu lưu trữ'};
const retentionLabels={active:'Hồ sơ đang xử lý',held:'Đang bảo lưu',archived:'Đã đánh dấu lưu trữ',
  unknown:'Thiếu mốc kết thúc',eligible:'Đủ điều kiện lưu trữ',retained:'Còn trong hạn lưu giữ'};
const severityLabels={high:'Cao',medium:'Trung bình',low:'Thấp',none:'Không xếp mức',unassigned:'Chưa phân công'};
const eligibilityLabels={eligible:'Đủ điều kiện trong Cognito.',inactive:'Tài khoản không hoạt động hoặc không tồn tại.',
  role_missing:'Tài khoản thiếu nhóm Policy Approver.',independence_required:'Không đáp ứng yêu cầu thẩm định độc lập.',
  already_assigned:'Tài khoản này đang giữ hồ sơ.',closed:'Hồ sơ đã kết thúc.'};
const classLabels={cases:'Hồ sơ',decisions:'Quyết định',audit_events:'Nhật ký',evidence:'Chứng cứ',
  remediation:'Việc khắc phục',reports:'Báo cáo'};
const displayTime=value=>value?new Date(value).toLocaleString('vi-VN'):'Chưa có mốc';

export function createComplianceOperations({node,button,request,can,onSelect}) {
  const root=node('section',undefined,'editor-card compliance-governance hidden');
  const dashboard=node('div');
  root.append(node('h3','Theo dõi vận hành tuân thủ'),button('Cập nhật số liệu',()=>load(),'secondary'),dashboard);
  let session=0, dashboardEpoch=0;

  function message(error) {
    return ({403:'Bạn không có quyền thực hiện thao tác này.',409:'Hồ sơ đã đổi hoặc chưa đủ điều kiện. Tải lại để kiểm tra.',
      503:'Cấu hình hoặc danh bạ người duyệt đang không khả dụng.'})[error.status]||'Không thể hoàn tất thao tác.';
  }

  function group(title,counts) {
    const list=node('ul');
    for(const [key,value] of Object.entries(counts)) list.append(node('li',(severityLabels[key]||key)+' · '+value));
    const wrapper=node('section');
    wrapper.append(node('h4',title),list.children.length?list:node('p','Chưa có dữ liệu.','small muted'));
    return wrapper;
  }

  async function load() {
    if(!can('compliance.operate'))return;
    root.classList.remove('hidden');
    const run=++dashboardEpoch;
    try {
      const data=await request(operationsPath);
      if(run!==dashboardEpoch)return;
      const coverage=data.coverage;
      const header=node('p',coverage.complete
        ? 'Đã đọc '+coverage.evaluated+' hồ sơ trên chỉ mục. Chỉ mục có thể cập nhật chậm.'
        : 'Số liệu một phần · '+coverage.evaluated+' hồ sơ đã đọc, tối đa '+coverage.limit+' hồ sơ mới nhất.','small muted');
      const tiles=node('div',undefined,'usage-overview');
      for(const [label,value] of [['Đang mở',data.open],['Chờ phân công',data.awaiting_assignment],['Chờ thẩm định',data.awaiting_review],
        ['Hồ sơ quá hạn',data.overdue_cases],['Việc quá hạn',data.overdue_tasks]]) {
        const tile=node('div',undefined,'usage-card');tile.append(node('span',label),node('strong',String(value)));tiles.append(tile);
      }
      dashboard.replaceChildren(header,tiles);
      if(!coverage.deadline_data_complete)dashboard.append(node('p',data.missing_deadlines+' mốc hạn chưa xác định.','small muted'));
      dashboard.append(node('p',data.average_resolution_hours===null?'Chưa đo được thời gian xử lý trung bình.':
        'Thời gian xử lý trung bình · '+data.average_resolution_hours+' giờ trên '+data.resolution_samples+' hồ sơ đã đóng.'));
      const breakdown=node('div',undefined,'form-grid');
      breakdown.append(group('Theo mức độ',data.by_severity),group('Theo người duyệt',data.by_owner),
        group('Tuổi hồ sơ · ngày',data.aging_days),group('Trạng thái lưu giữ',
          Object.fromEntries(Object.entries(data.retention).map(([key,value])=>[retentionLabels[key],value]))));
      dashboard.append(breakdown,node('h4','Cảnh báo chờ xác nhận · '+data.open_escalations));
      if(data.open_escalations>data.escalations.length) dashboard.append(node('p','Hiển thị tối đa 25 cảnh báo gần đây.','small muted'));
      for(const alert of data.escalations) dashboard.append(button(alert.policy_id+' · '+rules[alert.rule],
        ()=>onSelect(alert.case_id),'secondary'));
    } catch(error) {
      if(run===dashboardEpoch)dashboard.replaceChildren(node('p',message(error)));
    }
  }

  function reasonForm(label, callback) {
    const form=node('form',undefined,'compliance-form');
    const title=node('label','Lý do');
    const reason=node('textarea');
    Object.assign(reason,{required:true,maxLength:700,rows:2});
    title.append(reason);
    const submit=node('button',label,'secondary');
    submit.type='submit';
    form.append(title,submit);
    form.onsubmit=event=>{event.preventDefault();if(reason.value.trim())callback(reason.value.trim());};
    return form;
  }

  function casePanel(id) {
    const panel=node('section',undefined,'compliance-governance');
    if(!can('compliance.operate'))return panel;
    const path=casePath(id);
    const status=node('p','', 'small muted');
    const content=node('div');
    const history=node('div');
    status.setAttribute('role','status');
    panel.append(node('h3','Vận hành hồ sơ'),button('Tải trạng thái vận hành',()=>read(),'secondary'),status,content,history);
    const signedIn=session;
    let current, busy=false, generation=0;
    const alive=run=>signedIn===session&&panel.isConnected&&run===generation;

    async function read() {
      if(busy)return;
      const run=++generation;
      try {
        const row=await request(path);
        if(alive(run))render(row);
      } catch(error) {
        if(alive(run))status.textContent=message(error);
      }
    }

    async function update(action,fields={}) {
      if(busy||!current)return;
      busy=true;
      const run=++generation;
      try {
        const row=await request(path,{method:'PATCH',body:{action,expected_revision:current.case.revision,...fields}});
        if(!alive(run))return;
        render(row);
        history.replaceChildren();
        status.textContent='Đã cập nhật trạng thái vận hành.';
        void load();
      } catch(error) {
        if(alive(run))status.textContent=message(error);
      } finally {
        busy=false;
      }
    }

    function reassignment() {
      const area=node('div',undefined,'comparison-source');
      const label=node('label','Cognito subject ID của người duyệt mới');
      const input=node('input');
      input.maxLength=128;
      label.append(input);
      const eligibility=node('p','','small muted');
      eligibility.setAttribute('role','status');
      let verified=null;
      input.oninput=()=>{verified=null;eligibility.textContent='';};
      const verify=button('Kiểm tra điều kiện người duyệt',async()=>{
        const run=generation, reviewer=input.value.trim();
        if(!reviewer){input.focus();return;}
        try {
          const result=await request(path,{method:'POST',body:{reviewer}});
          if(!alive(run)||reviewer!==input.value.trim())return;
          verified=result.eligibility==='eligible'?reviewer:null;
          eligibility.textContent=eligibilityLabels[result.eligibility]||'Chưa xác minh được.';
        } catch(error) {
          if(alive(run))eligibility.textContent=message(error);
        }
      },'secondary');
      area.append(node('h4','Chuyển giao người duyệt'),label,verify,eligibility,reasonForm('Lưu chuyển giao',reason=>{
        if(!verified){eligibility.textContent='Kiểm tra điều kiện của người duyệt trước khi chuyển giao.';return;}
        update('reassign',{reviewer:verified,reason});
      }));
      return area;
    }

    async function showHistory(token=null) {
      if(busy)return;
      const run=generation;
      try {
        const data=await request(path+'/history'+(token?'?next_token='+encodeURIComponent(token):''));
        if(!alive(run))return;
        history.replaceChildren(node('h4','Lịch sử vận hành'));
        for(const event of data.events) {
          const item=node('article',undefined,'comparison-source');
          item.append(node('p',auditLabels[event.action]+' · '+displayTime(event.at)+' · '+event.actor));
          if(event.action==='reassign')item.append(node('p',(event.previous_reviewer||'Chưa phân công')+' → '+event.new_reviewer));
          if(event.reason)item.append(node('p',event.reason));
          history.append(item);
        }
        if(!data.events.length)history.append(node('p','Trang này chưa có sự kiện vận hành.','small muted'));
        if(token)history.append(button('Trang đầu lịch sử',()=>showHistory(),'secondary'));
        if(data.next_token)history.append(button('Trang lịch sử tiếp theo',()=>showHistory(data.next_token),'secondary'));
      } catch(error) {
        if(alive(run))status.textContent=message(error);
      }
    }

    function render(row) {
      current=row;
      const active=!['RESOLVED','DISMISSED'].includes(row.case.state);
      const {deadlines,retention}=row;
      content.replaceChildren(node('p',row.case.policy_id+' · '+(row.case.reviewer||'Chưa phân công')),
        node('p','Mức độ '+severityLabels[row.severity]+(deadlines.age_days===null?'':' · '+deadlines.age_days+' ngày')),
        node('p',deadlines.overdue?'Hồ sơ quá hạn':'Tình trạng hạn · '+(active?'chưa phát hiện quá hạn':'đã kết thúc'),'policy-badge'));
      if(deadlines.review_due_at)content.append(node('p','Hạn thẩm định · '+displayTime(deadlines.review_due_at)));
      if(deadlines.assignment_due_at)content.append(node('p','Hạn phân công · '+displayTime(deadlines.assignment_due_at)));
      for(const task of deadlines.tasks)content.append(node('p','Việc '+task.task_id+' · '+displayTime(task.due_at)+
        (task.overdue?' · Quá hạn':''),'small analysis-version'));
      if(active&&can('compliance.reassign'))content.append(reassignment());
      content.append(node('h4','Cảnh báo của hồ sơ'));
      if(active&&can('compliance.escalate'))content.append(button('Đánh giá và ghi cảnh báo',()=>update('evaluate_escalations'),'secondary'));
      if(!row.escalations.length)content.append(node('p','Chưa có cảnh báo đã ghi.','small muted'));
      for(const alert of row.escalations) {
        const record=node('article',undefined,'comparison-source');
        record.append(node('p',rules[alert.rule]+' · '+(alert.state==='OPEN'?'Chờ xác nhận':'Đã xác nhận')));
        if(alert.state==='OPEN'&&can('compliance.escalate'))record.append(button('Xác nhận cảnh báo',
          ()=>update('acknowledge_escalation',{escalation_id:alert.id}),'secondary'));
        content.append(record);
      }
      content.append(node('h4','Đánh giá lưu giữ'),node('p',retentionLabels[retention.status],'policy-badge'));
      if(retention.eligible_at)content.append(node('p','Mốc lưu trữ sớm nhất · '+displayTime(retention.eligible_at)));
      const windows=node('details');windows.append(node('summary','Mốc theo loại hồ sơ'));
      for(const [key,value] of Object.entries(retention.class_eligible_at))windows.append(node('p',classLabels[key]+' · '+displayTime(value)));
      content.append(windows);
      if(can('compliance.retention')) {
        content.append(retention.legal_hold
          ?reasonForm('Gỡ bảo lưu',reason=>update('release_hold',{reason}))
          :reasonForm('Đặt bảo lưu',reason=>update('set_hold',{reason})));
        if(retention.status==='eligible')content.append(reasonForm('Đánh dấu lưu trữ',reason=>update('archive',{reason})));
        if(retention.archive)content.append(reasonForm('Bỏ đánh dấu lưu trữ',reason=>update('restore_archive',{reason})));
      }
      content.append(button('Xem lịch sử vận hành',()=>showHistory(),'secondary'));
    }
    queueMicrotask(()=>{if(panel.isConnected)read();});
    return panel;
  }

  return {root,load,casePanel,clear(){session++;dashboardEpoch++;root.classList.add('hidden');dashboard.replaceChildren();}};
}
