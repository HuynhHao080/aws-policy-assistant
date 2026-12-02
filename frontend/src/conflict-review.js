const labels = {
  date: 'Mốc ngày khác nhau', numeric: 'Ngưỡng hoặc thời hạn khác nhau',
  obligation: 'Nghĩa vụ khác nhau', relationship: 'Quan hệ chính sách đối nghịch',
  related_text: 'Hai điều khoản liên quan',
};
const states = {pending:'Chờ duyệt', confirmed:'Đã xác nhận', dismissed:'Đã bác bỏ'};
const signals = {potential_conflict:'Có thể xung đột', compatible:'Có thể tương thích', uncertain:'Chưa rõ'};

export function createConflictReview({node, button, request, can, openSource, createCase}) {
  const root=node('section',undefined,'editor-card hidden');
  const actions=node('div',undefined,'actions');
  const status=node('p','','small muted');
  status.setAttribute('role','status');
  const results=node('div');
  const refresh=button('Tải kết quả',()=>load(),'secondary');
  const scan=button('Quét xung đột',()=>load('POST',{expected_revision:draft.revision}),'secondary');
  actions.append(scan,refresh);
  root.append(node('h2','Hồ sơ xung đột'),actions,status,results);
  let draft=null, batch=null, epoch=0, busy=false;

  function pendingControls(finding, article) {
    if(finding.status!=='pending'||!can('policy.conflict.review'))return;
    const label=node('label','Lý do quyết định');
    const input=node('textarea');
    input.maxLength=500;
    input.rows=2;
    label.append(input);
    const target=node('div',undefined,'actions');
    const decide=decision=>{
      if(!input.value.trim()){status.textContent='Nhập lý do trước khi lưu quyết định.';input.focus();return;}
      return load('PATCH',{finding_id:finding.id,expected_revision:batch.revision,decision,reason:input.value.trim()});
    };
    target.append(button('Xác nhận xung đột',()=>decide('confirm'),'secondary'),
      button('Bác bỏ',()=>decide('dismiss'),'secondary'));
    article.append(label,target);
  }

  function render() {
    results.replaceChildren();
    scan.disabled=refresh.disabled=busy||!draft?.draft_version_id;
    if(!batch)return;
    for(const finding of batch.findings){
      const article=node('article',undefined,'comparison-source');
      article.append(node('h3',labels[finding.kind]||'Cần đối chiếu'),
        node('p',states[finding.status]||'Chờ duyệt','policy-badge'),
        node('p','Khoảng áp dụng trùng từ '+finding.overlap_from+(finding.overlap_until?' đến '+finding.overlap_until:' (không có ngày kết thúc chung)'),'small muted'));
      const pair=node('div',undefined,'form-grid');
      for(const [label,ref] of [['Bản nháp',finding.draft],['Bản công bố',finding.published]]){
        const part=node('section');
        part.append(node('h4',label+' · '+ref.title),node('p','Dòng '+ref.line+' · '+ref.version_id,'small muted'),
          node('blockquote',ref.excerpt,'citation-excerpt'));
        pair.append(part);
      }
      article.append(pair,button('Mở phiên bản đối chiếu',()=>openSource(finding.published),'secondary'));
      if(can('compliance.create')&&finding.status!=='dismissed') {
        article.append(button('Mở hồ sơ tuân thủ',()=>createCase({
          source:'conflict',policy_id:draft.policy_id,finding_id:finding.id,
        }),'secondary'));
      }
      if(finding.ai_signal)article.append(node('p','Gợi ý AI · '+signals[finding.ai_signal],'small muted'));
      if(finding.review)article.append(node('p','Lý do đã ghi nhận'),node('p',finding.review.reason));
      pendingControls(finding,article);
      results.append(article);
    }
  }

  async function load(method='GET',body) {
    if(busy||!draft?.draft_version_id)return;
    busy=true;
    scan.disabled=refresh.disabled=true;
    const run=++epoch;
    root.setAttribute('aria-busy','true');
    status.textContent=method==='PATCH'?'Đang lưu quyết định…':'Đang tải kết quả rà soát…';
    try{
      const result=await request('/admin/policies/'+encodeURIComponent(draft.policy_id)+'/conflicts',{method,body});
      if(run!==epoch)return;
      if(result.draft_version_id!==draft.draft_version_id||!Array.isArray(result.findings))throw new Error('Kết quả sai bản nháp.');
      batch=result;
      status.textContent=result.revision
        ? result.findings.length+' mục · Đã đối chiếu '+result.checked_policies+' chính sách.'+
          (result.truncated?' Đã chạm giới hạn rà soát.':'')
        : 'Bản nháp này chưa được quét.';
      if(result.revision&&!result.findings.length)status.textContent+=' Chưa phát hiện mục cần duyệt trong phạm vi đã quét.';
      render();
    }catch(error){
      if(run!==epoch)return;
      status.textContent=error.status===409?'Chứng cứ hoặc hồ sơ đã thay đổi. Mở lại bản nháp hoặc quét lại.':
        error.status===403?'Tài khoản này không có quyền thực hiện quyết định.':'Chưa hoàn tất rà soát. Hãy thử lại.';
    }finally{
      if(run===epoch){
        busy=false;
        root.setAttribute('aria-busy','false');
        scan.disabled=refresh.disabled=!draft?.draft_version_id;
      }
    }
  }

  return {root, reset(record){
    epoch++;
    draft=record;
    batch=null;
    busy=false;
    root.setAttribute('aria-busy','false');
    root.classList.toggle('hidden',!record?.draft||!can('policy.conflict.read'));
    status.textContent=record?.draft_version_id?'Quét bản nháp đã lưu hoặc tải kết quả trước đó.':'Lưu lại bản nháp để cấp mã phiên bản.';
    render();
  }};
}
