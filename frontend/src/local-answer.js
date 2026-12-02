const MAX_POLICY_PAGES = 2;
const MAX_RECENT_PDF_PAGES = 30;
const MAX_SELECTED_PDF_PAGES = 100;
const PDF_READ_CONCURRENCY = 3;
const MAX_RESULTS = 3;

const stopWords = new Set(
  ('a an the and or of in on to from at with as for by after before i you my your is are was be can may will do does did '
    + 'this that it how what which when who where many much long calendar day month year hour minute request submit any there about '
    + 'toi minh ban em anh chi co duoc can phai the nao how bao nhieu lau tu khi den sau truoc va hoac cua trong cho '
    + 've la gi o nay do mot cac nhung theo thi da se hay nhu qua tai doi voi khong').split(' ')
);
const concepts = [
  [/\b(?:bao hanh|warranties|warranty)\b/g, 'warranty'],
  [/\b(?:sua chua|repairs?|repairing)\b/g, 'repair'],
  [/\b(?:giao hang|giao nhan|delivery|deliver(?:ed|ies|y)?|shipping|shipment)\b/g, 'delivery'],
  [/\b(?:hoan tien|hoan lai tien|refunds?|refunded)\b/g, 'refund'],
  [/\b(?:doi tra|tra hang|return(?:ed|s)?)\b/g, 'return'],
  [/\b(?:phi van chuyen|shipping fee|phi|fees?|charges?)\b/g, 'fee'],
  [/\b(?:yeu cau|requests?)\b/g, 'request'],
  [/\b(?:gui|nop|submit(?:ted|ting)?|fil(?:e|ed|ing))\b/g, 'submit'],
  [/\b(?:ngay|days?|thang|months?|nam|years?|gio|hours?)\b/g, 'day'],
];
const idPattern = /^[A-Za-z0-9_-]{1,128}$/;

function words(text) {
  let value = String(text || '').toLowerCase().replace(/đ/g, 'd').normalize('NFD').replace(/\p{M}/gu, '');
  for (const [pattern, concept] of concepts) value = value.replace(pattern, concept);
  return new Set((value.match(/[a-z0-9]+/g) || []).filter(word => word.length > 1 && !stopWords.has(word)));
}

function excerpts(content) {
  const passages = content.trim().split(/\n\s*\n|\n(?=\s*[-•]\s)/u);
  return passages.flatMap(passage => {
    const clean = passage.replace(/\s+/gu, ' ').trim();
    if (clean.length <= 680) return clean ? [clean] : [];
    const sentences = clean.match(/[^.!?]+(?:[.!?]+(?=\s|$)|$)|\S+/gu) || [clean];
    const groups = [];
    let current = '';
    for (const sentence of sentences.map(value => value.trim())) {
      if (current.length + sentence.length + 1 > 680 && current) {
        groups.push(current);
        current = '';
      }
      if (sentence.length > 680) {
        // Preserve long clauses in overlapping excerpts, including the neighboring words.
        let start = 0;
        while (start < sentence.length) {
          groups.push(sentence.slice(start, start + 680).trim());
          if (start + 680 >= sentence.length) break;
          start += 560;
        }
      } else {
        current = current ? current + ' ' + sentence : sentence;
      }
    }
    if (current) groups.push(current);
    return groups;
  });
}

function policyRecord(policy) {
  if (typeof policy?.policy_id !== 'string' || !idPattern.test(policy.policy_id) || typeof policy.content !== 'string') return null;
  return {
    title: policy.title || policy.policy_id,
    policy_id: policy.policy_id,
    policy_version_id: policy.version_id || policy.current_version_id,
    source_checksum: policy.content_checksum,
    effective_from: policy.effective_from,
    effective_until: policy.effective_until,
    text: policy.content,
  };
}

async function readPolicies(api, payload) {
  if (payload.policy_id) {
    const suffix = payload.effective_on ? '?effective_on=' + encodeURIComponent(payload.effective_on) : '';
    const policy = policyRecord(await api('/policies/' + encodeURIComponent(payload.policy_id) + suffix));
    if (policy?.policy_id !== payload.policy_id) throw new Error('Không đọc được nội dung chính sách đã chọn.');
    return {sources:[policy], partial:false, title:policy.title};
  }

  const records = new Map();
  let cursor = '';
  for (let page = 0; page < MAX_POLICY_PAGES; page++) {
    const query = cursor ? '&next_token=' + encodeURIComponent(cursor) : '';
    const response = await api('/policies?browse=true&limit=30' + query);
    if (!Array.isArray(response.policies)) throw new Error('Dữ liệu chính sách không hợp lệ.');
    for (const row of response.policies) {
      const policy = policyRecord(row);
      if (policy) records.set(policy.policy_id, policy);
    }
    cursor = response.next_token;
    if (!cursor) return {sources:[...records.values()], partial:Boolean(response.truncated)};
  }
  return {sources:[...records.values()], partial:Boolean(cursor)};
}

async function readDocumentPage(api, id, page) {
  try {
    const data = await api('/documents/' + encodeURIComponent(id) + '/text?page=' + page);
    if (data.doc_id !== id || data.page !== page || !Number.isInteger(data.page_count)
      || data.page_count < page || data.page_count > 100 || !Array.isArray(data.chunks)
      || data.chunks.some(chunk => typeof chunk !== 'string')) {
      throw new Error('Dữ liệu PDF không hợp lệ.');
    }
    return data;
  } catch (error) {
    if (error.status === 404 || error.status === 409) return null;
    throw error;
  }
}

async function readDocuments(api, payload, recentDocuments) {
  const ids = payload.document_ids.length ? payload.document_ids
    : recentDocuments.filter(doc => doc.status === 'processed').slice(0, 20).map(doc => doc.doc_id);
  const unique = [...new Set(ids.filter(id => typeof id === 'string' && idPattern.test(id)))];
  const maxPages = payload.document_ids.length ? MAX_SELECTED_PDF_PAGES : MAX_RECENT_PDF_PAGES;
  const sources = [];
  const first = new Map();
  let partial = unique.length !== new Set(ids).size;
  let reads = 0;
  for (let page = 1; page <= 100 && reads < maxPages; page++) {
    const eligible = page === 1 ? unique : unique.filter(id => first.get(id)?.page_count >= page);
    if (!eligible.length) break;
    const batch = eligible.slice(0, maxPages - reads);
    partial ||= batch.length < eligible.length;
    for (let offset = 0; offset < batch.length; offset += PDF_READ_CONCURRENCY) {
      const pages = await Promise.all(batch.slice(offset, offset + PDF_READ_CONCURRENCY)
        .map(id => readDocumentPage(api, id, page)));
      reads += pages.length;
      for (const data of pages) {
        if (!data) { partial = true; continue; }
        if (page === 1) first.set(data.doc_id, data);
        partial ||= Boolean(data.truncated);
        sources.push(...data.chunks.map(text => ({
          title: data.title || 'PDF cá nhân',
          doc_id: data.doc_id,
          page: data.page,
          document_extraction_version: data.extraction_version,
          text,
        })));
      }
    }
    if (reads === maxPages && [...first.values()].some(item => item.page_count > page)) partial = true;
  }
  return {sources, partial};
}

function rank(question, sources, previousQuestion) {
  const query = words(question);
  const previous = words(previousQuestion);
  const anchor = query.size ? query : previous;
  const candidates = [];
  if (!anchor.size) return candidates;
  const needs = Math.min(anchor.size, Math.max(2, Math.ceil(anchor.size * 0.45)));
  const topicFrequency = new Map();
  const fragments = sources.flatMap(({text,...source}) => excerpts(text).map(excerpt => ({
    source, excerpt, terms: words(excerpt),
  })));
  for (const {terms} of fragments) {
    for (const keyword of anchor) if (terms.has(keyword)) topicFrequency.set(keyword, (topicFrequency.get(keyword) || 0) + 1);
  }
  for (const {source, excerpt, terms} of fragments) {
    const matches = [...anchor].filter(word => terms.has(word));
    if (matches.length < needs) continue;
    const score = matches.reduce((sum, term) => sum + Math.log(1 + fragments.length / topicFrequency.get(term)), 0)
      + [...previous].filter(word => !anchor.has(word) && terms.has(word)).length * 0.2;
    candidates.push({source, excerpt, score});
  }
  candidates.sort((left, right) => right.score - left.score);
  const seen = new Set();
  return candidates.filter(({excerpt}) => {
    const canonical = excerpt.toLowerCase();
    if (seen.has(canonical)) return false;
    seen.add(canonical);
    return true;
  }).slice(0, MAX_RESULTS);
}

export async function extractAnswer(api, payload, {recentDocuments = [], previousQuestion = ''} = {}) {
  const policyResult = payload.source_scope === 'documents' ? {sources:[], partial:false} : await readPolicies(api, payload);
  const docResult = payload.source_scope === 'policies' ? {sources:[], partial:false} : await readDocuments(api, payload, recentDocuments);
  const ranked = rank(payload.question, [...policyResult.sources, ...docResult.sources], previousQuestion);
  const citations = ranked.map(({source, excerpt}, index) => ({...source, excerpt, source_id:'S' + (index + 1), local_read:true, source_effective_on:payload.effective_on}));
  const partial = policyResult.partial || docResult.partial;
  return {
    answer: citations.length ? citations[0].excerpt
      : 'Chưa tìm thấy đoạn đủ liên quan. Thử nêu rõ điều khoản hoặc chọn tài liệu chứa thông tin cần tra cứu.',
    citations,
    grounded: Boolean(citations.length),
    local_answer: true,
    partial_sources: partial,
    source_scope: payload.source_scope,
    source_policy_id: payload.policy_id,
    source_policy_title: policyResult.title,
    source_effective_on: payload.effective_on,
    source_document_ids: [...payload.document_ids],
  };
}

