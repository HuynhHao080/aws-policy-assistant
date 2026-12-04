const rootPath = '/admin/analysis';
const stages = {
  REQUESTED: 'Kiểm tra yêu cầu', AUTHORIZED: 'Chuẩn bị truy xuất', RETRIEVING: 'Truy xuất chứng cứ',
  ANALYZING: 'Tìm xung đột', VERIFYING: 'Xác minh và đánh giá rủi ro', REPORTING: 'Lập báo cáo',
  COMPLETED: 'Hoàn tất', PARTIAL: 'Hoàn tất một phần', FAILED: 'Thất bại', CANCELLED: 'Đã hủy',
};
const agentLabels = {
  supervisor: 'Điều phối', retrieval: 'Truy xuất', conflict: 'Xung đột',
  verification: 'Xác minh', risk: 'Rủi ro', reporting: 'Báo cáo',
};
const outcomeLabels = {succeeded:'Đã xử lý', retryable:'Có thể thử lại', failed:'Thất bại', partial:'Bỏ qua bước lỗi'};
const kindLabels = {
  date:'Mốc ngày', numeric:'Ngưỡng định lượng', obligation:'Nghĩa vụ',
  relationship:'Quan hệ giữa chính sách', related_text:'Điều khoản liên quan',
};
const reviews = {pending:'Chờ người duyệt', confirmed:'Đã được người duyệt xác nhận', dismissed:'Đã bác bỏ'};
const severity = {high:'Cao', medium:'Trung bình', low:'Thấp', none:'Không xếp ưu tiên'};
const processes = {refunds:'Hoàn tiền', warranty:'Bảo hành', fulfillment:'Giao hàng', support:'Hỗ trợ', payments:'Thanh toán'};
const signals = {potential_conflict:'Có thể xung đột', compatible:'Có thể tương thích', uncertain:'Chưa rõ'};
const warningLabels = {
  retrieval_limited:'Đã chạm giới hạn truy xuất tài liệu.',
  conflict_scan_limited:'Đã chạm giới hạn quét xung đột.',
  retrieval_evidence_rejected:'Đã loại nguồn truy xuất có chứng cứ thay đổi hoặc không hợp lệ.',
  conflict_evidence_rejected:'Đã loại mục xung đột có chứng cứ thay đổi hoặc không hợp lệ.',
  model_attempt_unavailable:'Không thể tiếp tục lượt phân loại AI của phiên này.',
  model_invalid_output:'Phản hồi AI không đạt kiểm tra cấu trúc.',
  model_evidence_changed:'Chứng cứ thay đổi trước lượt phân loại AI.',
  model_quota:'Đã hết hạn mức AI.',
  model_unavailable:'Dịch vụ phân loại AI tạm thời không khả dụng.',
  run_deadline:'Đã hết thời gian cho phép tiếp tục.',
  source_changed:'Bản nháp hoặc nguồn yêu cầu đã thay đổi.',
  invalid_output:'Một bước trả dữ liệu sai cấu trúc.',
  tool_unavailable:'Một bước xử lý tạm thời thất bại.',
};

export function createAnalysisWorkspace({node, request, allowed, canCreateCase, createCase}) {
  const root = node('div', undefined, 'analysis-workspace');
  const form = node('form', undefined, 'editor-card');
  const policy = node('input');
  policy.required = true;
  policy.maxLength = 80;
  policy.pattern = '[A-Za-z0-9_\\-]{1,80}';
  policy.placeholder = 'POL-REFUND';
  const policyLabel = node('label', 'Mã chính sách có bản nháp đã lưu');
  policyLabel.append(policy);
  const useModel = node('input');
  useModel.type = 'checkbox';
  const modelLabel = node('label', undefined, 'consent-line hidden');
  modelLabel.append(useModel, node('span', 'Phân loại điều khoản liên quan bằng Global Claude Haiku 5.5'));
  const submit = node('button', 'Bắt đầu phân tích');
  submit.type = 'submit';
  form.append(node('h3','Phân tích tác động bản nháp'), policyLabel, modelLabel, submit);
  const history = node('section', undefined, 'editor-card');
  const historyList = node('ul', undefined, 'analysis-history');
  const detail = node('section', undefined, 'editor-card');
  const report = node('section', undefined, 'editor-card hidden');
  const notice = node('p', '', 'small muted');
  notice.setAttribute('role', 'status');
  const active = node('div');
  const controls = node('div', undefined, 'actions');
  root.append(form, notice, detail, report, history);

  let epoch = 0;
  let historyEpoch = 0;
  let current = null;
  let pendingCreation = null;
  let pinnedVersion = null;
  let next = null;
  let busy = false;
  let canceling = false;
  let historyBusy = false;

  function control(label, action, style='secondary') {
    const btn = node('button', label, style);
    btn.type = 'button';
    btn.onclick = action;
    return btn;
  }

  const resume = control('Tiếp tục', () => drive());
  const reload = control('Cập nhật trạng thái', () => current && select(current.execution_id));
  const cancel = control('Hủy lần phân tích', () => cancelCurrent(), 'danger-outline');
  const more = control('Xem thêm lịch sử', () => loadHistory(true));
  const refresh = control('Làm mới lịch sử', () => loadHistory());
  controls.append(resume, reload, cancel);
  detail.append(node('h3','Tiến độ'), active, controls);
  history.append(node('h3','Lịch sử phân tích của bạn'), historyList, node('div', undefined, 'actions'));
  history.lastChild.append(refresh, more);
  policy.addEventListener('input', () => { pinnedVersion = null; });

  function path(row) { return rootPath + '/' + encodeURIComponent(row.execution_id); }

  function render(row) {
    current = row;
    submit.disabled = busy || canceling;
    active.replaceChildren();
    controls.classList.toggle('hidden', !row);
    cancel.disabled = canceling || !row?.resumable;
    if (!row) {
      active.append(node('p', 'Chọn một lần phân tích để xem tiến độ.', 'small muted'));
      return;
    }
    resume.disabled = busy || canceling || !row.resumable || row.in_flight;
    reload.disabled = busy || canceling;
    active.append(node('p', row.policy_id + ' · ' + stages[row.state], 'policy-badge'));
    active.append(node('p', 'Bản nháp ' + row.draft_version_id, 'small analysis-version'));
    const progress = node('progress');
    progress.max = 6;
    progress.value = (row.steps || []).filter(step => ['succeeded','partial'].includes(step.outcome)).length;
    progress.setAttribute('aria-label', 'Số bước xử lý đã ghi nhận');
    active.append(progress);
    const list = node('ol', undefined, 'analysis-steps');
    for (const step of row.steps || []) {
      const agents = step.agents.map(agent => agentLabels[agent]).join(', ');
      list.append(node('li', agents + ' · ' + outcomeLabels[step.outcome] + ' · Lượt ' + step.attempt));
    }
    active.append(list);
    if (row.in_flight) active.append(node('p','Máy chủ đã nhận bước này. Cập nhật để xem trạng thái mới.', 'small muted'));
    if (row.model?.outcome === 'succeeded') {
      const usage = Number.isInteger(row.model.inputTokens) && Number.isInteger(row.model.outputTokens)
        ? ' · ' + row.model.inputTokens + ' token vào, ' + row.model.outputTokens + ' token ra' : '';
      active.append(node('p','Claude Haiku 5.5 đã phân loại' + usage, 'small muted'));
    }
    if (row.error) active.append(node('p', warningLabels[row.error] || 'Không thể hoàn tất bước xử lý.'));
    for (const warning of row.warnings || []) {
      active.append(node('p', warningLabels[warning] || 'Một phần quá trình phân tích chưa hoàn tất.', 'small muted'));
    }
  }

  function evidence(reference) {
    const source = node('div', undefined, 'analysis-evidence');
    const label = reference.scope === 'draft' ? 'Bản nháp' : 'Bản công bố';
    const summary = node('span', label + ' · ' + reference.policy_id + ' · dòng ' + reference.line);
    const excerpt = node('p', '', 'small');
    excerpt.setAttribute('role','status');
    const show = control('Mở chứng cứ', async () => {
      const localEpoch = epoch;
      show.disabled = true;
      excerpt.textContent = 'Đang kiểm tra chứng cứ…';
      try {
        const endpoint = '/admin/policies/' + encodeURIComponent(reference.policy_id);
        const isDraft = reference.scope === 'draft';
        const sourceDoc = await request(endpoint + (isDraft ? '' : '?version_id=' + encodeURIComponent(reference.version_id)));
        if (localEpoch !== epoch) return;
        const version = isDraft ? sourceDoc.draft_version_id : sourceDoc.version_id;
        const content = isDraft ? sourceDoc.draft?.content : sourceDoc.content;
        const line = content?.split(/\r?\n/)[reference.line - 1]?.trim();
        if (sourceDoc.policy_id !== reference.policy_id || version !== reference.version_id || !line
            || (!isDraft && sourceDoc.content_checksum !== reference.checksum)) throw new Error('stale');
        const bytes = await globalThis.crypto.subtle.digest('SHA-256', new TextEncoder().encode(line));
        if (localEpoch !== epoch) return;
        const digest = Array.from(new Uint8Array(bytes), byte=>byte.toString(16).padStart(2,'0')).join('');
        if (digest !== reference.line_checksum) throw new Error('stale');
        excerpt.textContent = line;
      } catch {
        if (localEpoch === epoch) excerpt.textContent = 'Chứng cứ này hiện không thể xác minh hoặc mở lại.';
      } finally {
        if (localEpoch === epoch) show.disabled = false;
      }
    });
    source.append(summary, show, excerpt);
    return source;
  }

  async function loadReport(row, run) {
    if (!row.report_ref) return;
    const response = await request(path(row) + '/report');
    if (run !== epoch || response.execution_id !== row.execution_id) return;
    const data = response.report;
    report.replaceChildren(node('h3', 'Báo cáo tác động'),
      node('p', `Ngày đối chiếu ${data.effective_on} · ${data.sources.length} nguồn truy xuất · ${data.findings.length} mục rà soát.`),
      node('p', 'Mức ưu tiên vận hành theo chứng cứ; quyết định áp dụng thuộc người phụ trách.', 'small muted'));
    if (Number.isInteger(data.checked_policies)) {
      report.append(node('p', 'Đã đối chiếu ' + data.checked_policies + ' chính sách.', 'small muted'));
    }
    const overview = node('ul', undefined, 'analysis-risk');
    for (const level of ['high', 'medium', 'low']) {
      overview.append(node('li', severity[level] + ' · ' + data.risk_counts[level]));
    }
    report.append(overview);
    if (data.sources.length) {
      const references = node('details');
      references.append(node('summary','Nguồn truy xuất đã xác minh'), ...data.sources.map(evidence));
      report.append(references);
    }
    if (!data.findings.length) report.append(node('p', 'Chưa có mục rà soát trong phạm vi đã xử lý.'));
    for (const finding of data.findings) {
      const article = node('article', undefined, 'comparison-source');
      article.append(node('h4', kindLabels[finding.kind]), node('p', reviews[finding.status], 'policy-badge'),
        node('p', 'Ưu tiên · ' + severity[finding.risk.severity]));
      if (finding.overlap_from) {
        article.append(node('p', 'Hiệu lực giao nhau từ ' + finding.overlap_from +
          (finding.overlap_until ? ' đến ' + finding.overlap_until : ''), 'small muted'));
      }
      if (finding.risk.processes.length) {
        article.append(node('p', 'Quy trình liên quan · ' + finding.risk.processes.map(item => processes[item]).join(', ')));
      }
      if (finding.signal) article.append(node('p', 'Gợi ý Claude Haiku 5.5 · ' + signals[finding.signal], 'small muted'));
      if (finding.review) article.append(node('p', 'Quyết định P2-03 · ' + finding.review.at, 'small muted'));
      article.append(evidence(finding.draft), evidence(finding.published));
      if (canCreateCase() && finding.status !== 'dismissed') {
        article.append(control('Mở hồ sơ tuân thủ', async event => {
          const target=event.currentTarget;
          target.disabled=true;
          try {
            await createCase({source:'analysis',execution_id:row.execution_id,finding_id:finding.id});
          } catch (error) {
            if (run===epoch) failure(error);
          } finally {
            target.disabled=false;
          }
        }));
      }
      report.append(article);
    }
    report.classList.remove('hidden');
  }

  function failure(error) {
    notice.textContent = ({
      403:'Bạn không có quyền mở phiên phân tích.',
      409:'Trạng thái vừa thay đổi. Cập nhật trước khi tiếp tục.',
      429:'Đã chạm hạn mức. Thử lại sau khi hạn mức được đặt lại.',
    })[error.status] || 'Kết nối hoặc bước xử lý bị gián đoạn. Hãy cập nhật trạng thái trước khi thử lại.';
  }

  async function drive() {
    if (busy || canceling || !current?.resumable || !allowed()) return;
    const run = epoch;
    busy = true;
    render(current);
    notice.textContent = 'Đang yêu cầu máy chủ xử lý…';
    try {
      // The server independently fences every step and retry. These calls only drive one open execution.
      for (let count=0; count<14 && run===epoch && current.resumable && !current.in_flight; count++) {
        const row = await request(path(current) + '/advance', {method:'POST', body:{expected_revision:current.revision}});
        if (run !== epoch) return;
        render(row);
      }
      if (run !== epoch) return;
      notice.textContent = current.resumable ? 'Bạn có thể cập nhật và tiếp tục lần phân tích này.' : stages[current.state] + '.';
      await loadReport(current, run);
    } catch (error) {
      if (run === epoch) failure(error);
    } finally {
      if (run === epoch) {
        busy = false;
        render(current);
        if (!current.resumable) await loadHistory();
      }
    }
  }

  async function select(id) {
    if (busy || canceling || !allowed()) return;
    const run = ++epoch;
    busy = true;
    if (current?.execution_id !== id) render(null);
    report.replaceChildren();
    report.classList.add('hidden');
    notice.textContent = 'Đang tải lần phân tích…';
    try {
      const row = await request(rootPath + '/' + encodeURIComponent(id));
      if (run !== epoch) return;
      render(row);
      notice.textContent = '';
      await loadReport(row, run);
    } catch (error) {
      if (run === epoch) failure(error);
    } finally {
      if (run === epoch) {
        busy = false;
        render(current);
      }
    }
  }

  async function cancelCurrent() {
    if (!current?.resumable || canceling || !allowed()) return;
    const run = ++epoch;
    busy = false;
    canceling = true;
    render(current);
    try {
      const row = await request(path(current) + '/cancel', {method:'POST', body:{}});
      if (run !== epoch) return;
      render(row);
      notice.textContent = stages[row.state] + '.';
      await loadReport(row, run);
      await loadHistory();
    } catch (error) {
      if (run === epoch) failure(error);
    } finally {
      if (run === epoch) {
        canceling = false;
        render(current);
      }
    }
  }

  async function loadHistory(append=false) {
    if (historyBusy || !allowed() || (append && !next)) return;
    const run = ++historyEpoch;
    historyBusy = true;
    more.disabled = refresh.disabled = true;
    try {
      const result = await request(rootPath + (append ? '?next_token=' + encodeURIComponent(next) : ''));
      if (run !== historyEpoch) return;
      next = result.next_token;
      modelLabel.classList.toggle('hidden', !result.classification_available);
      if (!result.classification_available) useModel.checked = false;
      if (!append) historyList.replaceChildren();
      for (const row of result.executions) {
        const item = node('li');
        item.append(control(row.policy_id + ' · ' + stages[row.state], () => select(row.execution_id)),
          node('time', new Date(row.started_at).toLocaleString('vi-VN')));
        historyList.append(item);
      }
      if (!historyList.children.length) historyList.append(node('li','Chưa có lần phân tích.'));
    } catch (error) {
      if (run === historyEpoch) failure(error);
    } finally {
      if (run === historyEpoch) {
        historyBusy = false;
        more.disabled = refresh.disabled = false;
        more.classList.toggle('hidden', !next);
      }
    }
  }

  form.onsubmit = async event => {
    event.preventDefault();
    if (busy || canceling || !allowed() || !form.reportValidity()) return;
    const intent = {workflow:'draft_impact', policy_id:policy.value, classify:useModel.checked,
      ...(pinnedVersion ? {draft_version_id:pinnedVersion} : {})};
    const signature = JSON.stringify(intent);
    if (pendingCreation?.signature !== signature) pendingCreation = {signature, key:globalThis.crypto.randomUUID()};
    const run = ++epoch;
    busy = true;
    render(null);
    report.replaceChildren();
    report.classList.add('hidden');
    notice.textContent = 'Đang lưu yêu cầu phân tích…';
    try {
      const row = await request(rootPath, {method:'POST', body:{...intent,idempotency_key:pendingCreation.key}});
      if (run !== epoch) return;
      pendingCreation = null;
      render(row);
      busy = false;
      await drive();
    } catch (error) {
      if (run === epoch) failure(error);
    } finally {
      if (run === epoch) {
        busy = false;
        render(current);
      }
    }
  };

  function clear() {
    epoch++;
    historyEpoch++;
    busy = historyBusy = canceling = false;
    pendingCreation = pinnedVersion = next = null;
    form.reset();
    modelLabel.classList.add('hidden');
    submit.disabled = refresh.disabled = more.disabled = false;
    more.classList.add('hidden');
    historyList.replaceChildren();
    report.replaceChildren();
    report.classList.add('hidden');
    notice.textContent = '';
    render(null);
  }
  clear();
  return {root, clear, loadHistory, prepare(policyId, version) {
    policy.value = policyId;
    pinnedVersion = version;
    policy.focus();
  }};
}
