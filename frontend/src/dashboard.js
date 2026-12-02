import './dashboard.css';

const number = new Intl.NumberFormat('vi-VN');
const date = new Intl.DateTimeFormat('vi-VN', {timeZone:'UTC', dateStyle:'short', timeStyle:'short'});
const names = {pending:'Chờ xử lý',processing:'Đang xử lý',ocr_pending:'Chờ OCR',processed:'Thành công',failed:'Thất bại'};
const errors = {
  invalid_pdf:'PDF không hợp lệ', encrypted_pdf:'PDF có mật khẩu', pdf_page_limit:'Quá số trang',
  pdf_size_limit:'Quá kích thước', pdf_text_limit:'Quá giới hạn văn bản', active_pdf_content:'Nội dung PDF chủ động',
  ocr_page_limit:'Quá số trang OCR', ocr_failed:'OCR thất bại', ocr_no_text:'OCR không có văn bản', ocr_disabled:'OCR đang tắt',
  invalid_upload_session:'Phiên tải lên không hợp lệ', processing_retry_limit:'Hết lượt thử lại',
  pdf_integrity_mismatch:'Không xác minh được nội dung PDF',
  other:'Khác hoặc chưa phân loại',
};
const el = (tag, text, className) => {
  const item=document.createElement(tag);
  if(text!==undefined)item.textContent=text;
  if(className)item.className=className;
  return item;
};
const amount = (value, partial=false, unit='') => Number.isFinite(value)
  ? (partial?'≥ ':'')+number.format(value)+unit : 'Chưa có dữ liệu';
function time(value) {
  const parsed=value?new Date(value):null;
  return parsed&&Number.isFinite(parsed.valueOf()) ? date.format(parsed)+' UTC' : 'Chưa có dữ liệu';
}
function panel(title, description) {
  const item=el('section',undefined,'intel-panel');
  item.append(el('h3',title),el('p',description,'intel-note'));
  return item;
}
function card(label, value, scope) {
  const item=el('article',undefined,'intel-kpi');
  item.append(el('span',label),el('strong',value),el('small',scope));
  return item;
}
function facts(rows) {
  const list=el('dl',undefined,'intel-facts');
  for(const [label,value] of rows){
    const row=el('div');
    row.append(el('dt',label),el('dd',value));
    list.append(row);
  }
  return list;
}
function bars(label, rows, series) {
  const maximum=Math.max(1,...rows.flatMap(row=>series.map(({key})=>row[key]??0)));
  const list=el('ul',undefined,'intel-bars');
  list.setAttribute('aria-label',label);
  list.tabIndex=0;
  for(const row of rows){
    const line=el('li');
    line.append(el('span',row.day??row.month,'intel-bar-date'));
    for(const {key,name,partial} of series){
      const value=row[key];
      const group=el('div',undefined,'intel-measure');
      if(Number.isFinite(value)){
        const meter=el('meter',undefined,key==='failed'?'intel-failure':'intel-success');
        meter.max=maximum;
        meter.value=value;
        meter.setAttribute('aria-hidden','true');
        group.append(meter);
      }
      group.append(el('span',[name,amount(value,partial||row.partial)].filter(Boolean).join(' ')));
      line.append(group);
    }
    list.append(line);
  }
  return list;
}

export function createIntelligenceDashboard(onChange) {
  const root=el('section',undefined,'intel-dashboard hidden');
  root.setAttribute('aria-labelledby','intel-title');
  const intro=el('div',undefined,'intel-header');
  const heading=el('div');
  const title=el('h2','Điều hành hệ thống');
  title.id='intel-title';
  heading.append(title,el('p','Danh mục, tiến độ PDF và mức sử dụng AI'));
  const label=el('label','Khoảng thống kê PDF (UTC)');
  const selector=el('select');
  for(const days of [7,14,30]){
    const option=el('option',days+' ngày gần nhất');
    option.value=days;
    selector.append(option);
  }
  selector.addEventListener('change',onChange);
  label.append(selector);
  intro.append(heading,label);
  const status=el('p','','intel-feedback');
  status.setAttribute('role','status');
  const content=el('div');
  root.append(intro,status,content);
  return {
    root,
    days:()=>selector.value,
    clear(){
      selector.value='7';
      status.textContent='';
      content.replaceChildren();
      content.removeAttribute('aria-busy');
    },
    loading(){
      content.replaceChildren();
      status.textContent='Đang tải dữ liệu điều hành…';
      content.setAttribute('aria-busy','true');
    },
    failed(){
      content.setAttribute('aria-busy','false');
      status.textContent='Chưa tải được dashboard. Dùng nút Làm mới để thử lại.';
    },
    render(data){
      const {catalogue,documents:docs,ai,window,health}=data;
      const partial=docs.partial_statuses;
      const terminalPartial=partial.includes('processed')||partial.includes('failed');
      const activePartial=partial.some(key=>['pending','processing','ocr_pending'].includes(key));
      const dateScope='Từ '+time(window.start_at);
      const kpis=el('div',undefined,'intel-kpis');
      kpis.append(
        card('Chính sách trong kho',amount(catalogue.total,catalogue.partial),'Danh mục tại thời điểm đọc'),
        card('Đã công bố',amount(catalogue.published,catalogue.partial),'Trạng thái công bố hiện tại'),
        card('Có bản nháp',amount(catalogue.draft,catalogue.partial),'Gồm cả chính sách đã công bố có nháp'),
        card('PDF đã kết thúc',amount(docs.completed_total,terminalPartial),dateScope),
        card('PDF đang chờ hoặc xử lý',amount(docs.active_total,activePartial),'Hồ sơ hiện có trong chỉ mục'),
        card('Câu trả lời đã lưu',amount(ai.saved_answers),'Tháng '+ai.month+' · UTC'),
      );
      const layout=el('div',undefined,'intel-layout');
      const trend=panel('Hoạt động xử lý PDF',dateScope+'. Theo lần cập nhật của hồ sơ còn lưu.');
      if(terminalPartial)trend.append(el('p','Đã chạm giới hạn đọc. Biểu đồ phản ánh phần hồ sơ đã đọc.','intel-warning'));
      if(docs.completed_total){
        trend.append(bars('PDF thành công và thất bại theo ngày UTC',docs.timeline,[
          {key:'processed',name:'Xong',partial:partial.includes('processed')},
          {key:'failed',name:'Lỗi',partial:partial.includes('failed')},
        ]));
      }else trend.append(el('p','Chưa có kết quả PDF trong các hồ sơ đã đọc.','intel-empty'));
      const processing=panel('Trạng thái xử lý','Ba trạng thái đang xử lý là số hiện tại. Kết quả thành công và thất bại theo khoảng đã chọn.');
      processing.append(bars('Phân bố trạng thái hồ sơ PDF',Object.entries(names).map(([key,name])=>({
        day:name,count:docs.statuses[key],partial:partial.includes(key),
      })),[{key:'count'}]));
      processing.append(facts([
        ['Thời gian trung bình',amount(docs.duration.mean_seconds,false,' giây')],
        ['Trung vị',amount(docs.duration.median_seconds,false,' giây')],
        ['Hồ sơ có đủ mốc thời gian',amount(docs.duration.sample_count)],
        ['Kết quả gần nhất',time(docs.last_completion_at)],
        ['Lỗi có thể thử lại',amount(data.retryable_failed_jobs)],
      ]));
      const breakdown=Object.entries(docs.failure_categories);
      if(breakdown.length)processing.append(el('h4','Nhóm lỗi PDF'),facts(breakdown.map(([key,count])=>[
        errors[key]||errors.other,amount(count,partial.includes('failed')),
      ])));
      const usage=panel('Mức sử dụng AI','Lượt giữ hạn mức theo tháng UTC. Tháng hiện tại đang diễn ra.');
      usage.append(bars('Lượt giữ hạn mức hỏi đáp theo tháng UTC',ai.quota_reservations,[{key:'count'}]),facts([
        ['Model cấu hình',ai.model_id||'Chưa cấu hình'],
        ['Hạn mức hỏi mỗi tài khoản/ngày',amount(ai.daily_limit_per_user)],
        ['Độ trễ trung bình của câu trả lời đã lưu',amount(ai.average_response_ms,false,' ms')],
        ['Bắt đầu ghi nhận chất lượng',time(ai.tracking_started_at)],
        ['Lượt gọi model',amount(ai.provider_calls)],['Tỷ lệ lỗi model',amount(ai.error_rate)],
        ['Token đầu vào / đầu ra',amount(ai.input_tokens)+' / '+amount(ai.output_tokens)],
        ['Chi phí ước tính',amount(ai.estimated_cost)],['Chi phí đo được',amount(ai.measured_cost)],
        ['Xu hướng gọi model theo ngày',amount(ai.daily_trend)],
      ]));
      const system=panel('Tín hiệu vận hành','Tín hiệu từ lần đọc dashboard và hồ sơ xử lý đã lưu.');
      system.append(facts([
        ['API dashboard',health.api==='responding'?'Đã phản hồi':'Chưa xác định'],
        ['Hồ sơ đang xử lý',amount(docs.active_total,activePartial)],
        ['Lỗi PDF trong khoảng chọn',amount(docs.statuses.failed,partial.includes('failed'))],
        ['Độ sâu hàng đợi SQS',amount(health.queue_depth)],
        ['Trạng thái dịch vụ Bedrock','Chưa có dữ liệu kết quả'],
      ]));
      layout.append(trend,processing,usage,system);
      if(data.audit_activity){
        const activity=panel('Hoạt động quản trị',dateScope+'. Tổng hợp theo nhóm thao tác.');
        const labels={policy:'Chính sách',shop:'Thông tin shop',ticket:'Hỗ trợ',other:'Khác'};
        activity.append(facts(Object.entries(labels).map(([key,label])=>[
          label,amount(data.audit_activity.counts[key],data.audit_activity.partial),
        ])));
        layout.append(activity);
      }
      content.replaceChildren(kpis,layout);
      content.setAttribute('aria-busy','false');
      status.textContent='Cập nhật '+time(data.observed_at)+'.'+
        (catalogue.partial||partial.length||data.audit_activity?.partial?' Số có ký hiệu ≥ là số tối thiểu từ các trang đã đọc.':'');
    },
  };
}
