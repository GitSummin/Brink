// 분석 결과 렌더링 공용 유틸 — /analysis(analysis.js)가 쓴다(2026-12-13
// analysis.js에서 분리; 당시엔 별도 /new-analysis 페이지도 같이 썼지만,
// 2026-12-14 그 페이지를 /analysis의 네 번째 탭으로 다시 합쳤다 — 지금은
// 소비자가 하나뿐이어도, 발행사별 탭 로직과 "공통 경로" 렌더링을 분리해
// 두는 구조 자체는 여전히 유효해 그대로 둔다). analysis.html이 이 파일을
// analysis.js보다 먼저 로드해야 한다.

const $ = (id) => document.getElementById(id);

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}
function fmtNum(v) {
  if (v === null || v === undefined) return "—";
  const fixed = Number(v).toFixed(1);
  const neg = fixed.startsWith("-");
  const abs = neg ? fixed.slice(1) : fixed;
  const [intPart, decPart] = abs.split(".");
  const withCommas = intPart.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return (neg ? "-" : "") + withCommas + "." + decPart;
}
function fmtBound(value, label, missingLabel) {
  if (label) return label;
  if (value === null || value === undefined) return missingLabel || "데이터 누락";
  return fmtNum(value);
}

// resolved_branch_groups(해석 분기로만 확정된 자원 — app/orchestration/
// graph.py의 investigate()·커밋 7ecb774 참고)를 resolved_resources(점값)와
// 같은 모양으로 합쳐 본다. 2026-12-07 상세 점검으로 발견: 이게 없으면
// 분기로만 확정된 자원이 화면에서 "전혀 조사 안 됨"으로 보인다 — 분기 중
// 최솟값을 보수적 기여분으로 쓴다(백엔드의 동일 관례, graph.py의
// _resolved_including_branch_groups_conservative와 맞춤).
function resolvedWithBranchGroups(s) {
  const combined = {...(s.resolved_resources || {})};
  const branchGroups = s.resolved_branch_groups || {};
  for (const name of Object.keys(branchGroups)) {
    const branches = branchGroups[name].branches || [];
    if (branches.length) combined[name] = Math.min(...branches.map((b) => b.resolved_value));
  }
  return combined;
}
function branchGroupNote(s, name) {
  const g = s.resolved_branch_groups && s.resolved_branch_groups[name];
  if (!g || !(g.branches || []).length) return "";
  const values = g.branches.map((b) => fmtNum(b.resolved_value)).join(" / ");
  return ` — 원문 해석이 갈려(${values} 중 하나) 보수적으로 최솟값 반영`;
}

function edgarDocumentUrl(cik, accession, primaryDocument) {
  if (!cik || !accession || !primaryDocument) return null;
  const cikNoLeadingZeros = cik.replace(/^0+/, "") || "0";
  const accessionNoDashes = accession.replace(/-/g, "");
  return `https://www.sec.gov/Archives/edgar/data/${cikNoLeadingZeros}/${accessionNoDashes}/${primaryDocument}`;
}
function dartDocumentUrl(rceptNo) {
  return rceptNo ? `https://dart.fss.or.kr/dsaf001/main.do?rcpNo=${rceptNo}` : null;
}

async function apiPost(path, body) {
  const resp = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Requested-With": "brink-fetch", "X-CSRF-Token": window.brinkCsrfToken() },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await resp.text();
  let data;
  try { data = JSON.parse(text); } catch { data = {detail: text}; }
  if (!resp.ok) {
    const err = new Error(`${resp.status}: ${data.detail || text}`);
    err.status = resp.status;
    throw err;
  }
  return data;
}

function setLoading(boxId, label) {
  $(boxId).innerHTML = `<div class="loading-box"><span class="badge running">실행 중</span> ${escapeHtml(label)}</div>`;
}
function setError(boxId, message) {
  $(boxId).innerHTML = `<div class="error-box"><span class="badge bad">조회 실패</span><br/>${escapeHtml(message)}</div>`;
}
function clearBox(boxId) { $(boxId).innerHTML = ""; }

// ---- 용어 변환: 내부 식별자 -> 심사위원이 읽을 수 있는 한국어 ----
const VERDICT_LABEL = {sufficiency_confirmed: "충족확정", shortfall_confirmed: "부족확정", undetermined: "미결", infeasible: "계산 불가", not_run: "미실행(데이터 누락)"};
const TERMINAL_REASON_LABEL = {
  verdict_stable: "판정 유지", evidence_exhausted: "근거 소진 — 미결", budget_exhausted: "예산 소진 — 중단",
  scope_rejected: "분석 범위 미승인", data_missing: "필수 데이터 누락",
};
const FALSIFY_STATUS_LABEL = {
  passed: "반증 통과(판정 유지)", reversed: "반증으로 판정 전환", incomplete_budget: "예산 소진 — 반증 미완료",
  incomplete_evidence_error: "조회 오류 — 반증 미완료", not_run: "반증 미실행",
};
const STAGE_LABEL = {
  ingest: "공시 조회", discover_facilities: "신용시설 탐색", verify_roll_forward: "부채 증감 검증",
  check_constraints: "데이터 품질 확인", rank_unknowns: "조사 우선순위 선정",
  investigate: "가용액 조사", recompute: "재계산", initial_solve: "초기 산출",
  sweep_debt_like: "준부채 점검", falsify_conclusion: "후속 공시 재검토",
  draft_dd_question: "실사 질의 작성", terminal: "판정 종료",
  short_term_included_scenario: "단기차입금 포함 시나리오", guarantee_review: "지급보증 검토",
};
function stageLabel(stage) { return STAGE_LABEL[stage] || stage || "—"; }

function verdictBadge(v) {
  const cls = v === "sufficiency_confirmed" ? "ok" : v === "shortfall_confirmed" ? "bad" : "warn";
  return `<span class="badge ${cls}">${escapeHtml(VERDICT_LABEL[v] || v || "—")}</span>`;
}
function terminalReasonText(r) { return TERMINAL_REASON_LABEL[r] || r || "—"; }

function reasonSummary(verdict, terminalReason) {
  if (verdict === "sufficiency_confirmed") return "확인된 현금과 신용시설 가용액이 12개월 내 상환 의무를 초과합니다 — 충족확정.";
  if (verdict === "shortfall_confirmed") return "확인된 자원을 모두 반영해도 12개월 내 상환 의무를 충당하지 못합니다 — 부족확정.";
  if (terminalReason === "data_missing") return "12개월 내 상환 원금을 구성할 정형 데이터(만기 스케줄 또는 대차대조표 유동성 분류 태그) 자체가 없어 분석을 시작하지 못했습니다 — 미실행.";
  if (terminalReason === "budget_exhausted") return "조사 예산(호출 수·비용) 한도에 도달해 판정을 유보합니다 — 미결.";
  if (terminalReason === "scope_rejected") return "분석 범위가 승인되지 않아 중단되었습니다.";
  return "공개된 근거만으로는 신용시설 가용액을 확인할 수 없어 판정을 유보합니다 — 미결.";
}

// "계산식 보기" — 결과 개요에서는 하한/상한/판정 기준을 평이한 말로
// 보여주고, 정확한 기호(G=D-R, [Gmin,Gmax], τ)는 펼쳐야 보이는 이
// 상세로만 노출한다(사용자 지침: 수식은 계산식 보기에서, 개요는 쉬운
// 말로). 모든 결과 화면(RRX/국도화학/Tupperware/공통)이 같은 블록을
// 공유해 표기가 어긋나지 않게 한다.
function formulaDetail(tau) {
  return `
    <details class="formula-detail">
      <summary>계산식 보기</summary>
      <div class="formula-body">
        부족액 = 상환 의무(D) − 가용 자원(R), 기호로는 <code>G = D − R</code>.
        공시가 허용하는 범위를 전부 반영해 <code>[G_min, G_max]</code>로 계산합니다.
        판정 기준(τ)은 이번 조회에서 <code>${fmtNum(tau)}</code> — 하한이 판정 기준보다
        크면 부족확정, 상한이 판정 기준 이하면 충족확정, 그 사이에 걸치면 미결입니다.
      </div>
    </details>
  `;
}

// 2026-12-14 — /analysis의 큐레이션 데모 3개 탭(RRX·국도화학·Tupperware)이
// 이 함수를 호출하는데(analysis.js), 정의는 **레거시 단독 페이지**
// (frontend/index.html·screen-v2.html)에만 있었다. 그 두 파일은
// analysis-common.js를 로드하지 않는 별개 화면이라, /analysis에서는
// ReferenceError가 나며 결과 렌더링이 통째로 실패하고 "조회 실패"처럼
// 보였다 — 실제 분석은 성공한 뒤였다(유료 호출까지 끝낸 상태).
// 공통 모듈로 옮겨 /analysis가 쓸 수 있게 한다. 레거시 두 페이지는 자기
// 사본을 그대로 들고 있어 영향 없다(동결 화면, 건드리지 않음).
function headlineBlock({verdict, gMin, gMinLabel, gMax, gMaxLabel, currency, unit, asOf, tau, terminalReason}) {
  return `
    <div class="headline">
      <div class="headline-grid">
        <div class="hl-item"><div class="label">최종 판정</div><div class="value big">${verdictBadge(verdict)}</div></div>
        <div class="hl-item"><div class="label">부족액 범위 (G)</div><div class="value big">[${fmtBound(gMin, gMinLabel, "하한 데이터 누락")}, ${fmtBound(gMax, gMaxLabel, "상한 데이터 누락")}]<span class="unit">${escapeHtml(currency || "")} / ${escapeHtml(unit || "")}</span></div></div>
        <div class="hl-item"><div class="label">공시 조회 기준일</div><div class="value">${escapeHtml(asOf || "—")}</div></div>
        <div class="hl-item"><div class="label">판정 임계값 (τ)</div><div class="value">${fmtNum(tau)}</div></div>
      </div>
      <div class="reason-line">${escapeHtml(reasonSummary(verdict, terminalReason))} <span style="color:var(--muted); font-size:12.5px;">(종료 사유: ${escapeHtml(terminalReasonText(terminalReason))})</span></div>
    </div>
  `;
}

const STEP_GROUPS = [
  {key: "ingest", name: "공시 조회", stages: ["ingest", "discover_facilities", "verify_roll_forward", "check_constraints"]},
  {key: "investigate", name: "가용액 확인", stages: ["rank_unknowns", "investigate", "recompute", "initial_solve", "sweep_debt_like"]},
  {key: "falsify", name: "후속 공시 재검토", stages: ["falsify_conclusion"]},
  {key: "terminal", name: "판정", stages: ["terminal"]},
];
const STEP_EXCLUDED_STAGES = new Set(["short_term_included_scenario"]);

function buildSteps(trace) {
  if (!trace || !trace.length) return [];
  const byGroup = {};
  for (const t of trace) {
    if (STEP_EXCLUDED_STAGES.has(t.stage)) continue;
    const group = STEP_GROUPS.find(g => g.stages.includes(t.stage));
    const key = group ? group.key : "other";
    if (!byGroup[key]) byGroup[key] = [];
    byGroup[key].push(t);
  }
  const steps = [];
  for (const g of STEP_GROUPS) {
    const items = byGroup[g.key];
    if (!items || !items.length) continue;
    const ingestItem = g.key === "ingest" ? items.find(t => t.stage === "ingest") : null;
    const rep = ingestItem || items[items.length - 1];
    steps.push({name: g.name, desc: rep.description, warn: /미확인|거부|소진|오류|없음/.test(rep.description)});
  }
  if (byGroup.other) {
    for (const t of byGroup.other) steps.push({name: stageLabel(t.stage), desc: t.description, warn: false});
  }
  return steps;
}

function renderSteps(trace) {
  const steps = buildSteps(trace);
  if (!steps.length) return "";
  const rows = steps.map(s => `
    <div class="step">
      <div class="dot ${s.warn ? "warn" : ""}"></div>
      <div class="step-name">${escapeHtml(s.name)}</div>
      <div class="step-desc">${escapeHtml(s.desc)}</div>
    </div>
  `).join("");
  return `<div class="steps"><div class="section-heading">실행 단계</div><div class="step-list">${rows}</div></div>`;
}

function renderTrace(trace) {
  if (!trace || !trace.length) return "";
  const steps = trace.map(t =>
    `<div class="trace-step"><span class="stage">${escapeHtml(stageLabel(t.stage))}</span>${escapeHtml(t.description)}</div>`
  ).join("");
  return `<details class="log"><summary>상세 실행 로그 (${trace.length}단계, 토큰·비용 등 내부 기록은 서버 쪽에서만 관리)</summary>${steps}</details>`;
}

function renderBasisTable(items, heading) {
  if (!items || !items.length) return "";
  const hasDecisive = items.some(it => it.decisive);
  const rows = items.map(it => `
    <tr${it.decisive ? ' class="decisive"' : ""}>
      <td>${escapeHtml(it.label)}${it.decisive ? ' <span class="badge ok" style="margin-left:6px;">판정을 가른 근거</span>' : ""}</td>
      <td class="num">${it.value === null || it.value === undefined ? "미확인" : fmtNum(it.value)}</td>
      <td class="num">${escapeHtml(it.period_end || "—")}</td>
      <td class="num">${escapeHtml(it.filed_at || "—")}</td>
      <td>${it.url ? window.brinkFilingLinkHtml(it.url, {label: "원문 보기", accession: it.accession}) : escapeHtml(it.accession || "—")}</td>
    </tr>`).join("");
  return `
    <div class="section-heading" style="margin-top:18px;">${escapeHtml(heading || "판정 근거")}</div>
    <div class="table-wrap">
      <table class="basis">
        <thead><tr><th>항목</th><th>금액</th><th>수치 기준일</th><th>공시 접수일</th><th>공시 원문</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
    ${hasDecisive ? `<div class="muted basis-footnote">
      <div><b>수치 기준일</b> — 그 금액 자체의 공시 기준 시점</div>
      <div><b>공시 접수일</b> — SEC·OpenDART 접수일(조회 기준일과 다를 수 있음)</div>
    </div>` : ""}
  `;
}

function renderScenarioCard({kind, flagText, condition, before, after, beforeLabel, afterLabel, boxes}) {
  const flagCls = kind === "assumption" ? "assumption" : kind === "followup" ? "followup" : "altscope";
  const cardCls = kind === "assumption" ? "kind-assumption" : kind === "followup" ? "kind-followup" : "kind-altscope";
  const icon = kind === "assumption" ? "⚠" : kind === "followup" ? "✓" : "ℹ";
  const resolvedBoxes = boxes || [
    {label: beforeLabel || "적용 전", value: before},
    {label: afterLabel || "적용 후", value: after},
  ];
  const boxesHtml = resolvedBoxes.map((b, i) => (i > 0 ? `<div class="ba-arrow">→</div>` : "") +
    `<div class="ba-box"><div class="ba-label">${escapeHtml(b.label)}</div><div class="ba-value">${b.value}</div></div>`
  ).join("");
  return `
    <div class="scenario-card ${cardCls}">
      <div class="scenario-flag ${flagCls}">${icon} ${escapeHtml(flagText)}</div>
      ${condition ? `<div class="scenario-condition">${condition}</div>` : ""}
      <div class="before-after">${boxesHtml}</div>
    </div>
  `;
}

// 2026-12-14 — 발행사 표기(사용자 지적: "코드처럼 뜬다"). 한국 발행사는
// 티커가 6자리 종목코드라 "002380 신용 메모"처럼 숫자 덩어리로만 보였다.
// 회사명을 앞에 두고 식별자를 괄호로 묶는다: "케이씨씨(002380)".
// 회사명을 모르면 식별자만 쓴다 — 없는 이름을 지어내지 않는다.
//
// PDF 내부 제목과 다운로드 파일명이 **같은 함수**를 쓰도록 했다. 이전엔
// 파일명만 고치고 제목(payload.title)은 그대로 둬서 둘이 어긋났다.
function issuerDisplayName(company, ticker) {
  const id = (ticker || "").toString().trim();
  const name = (company || "").toString().trim();
  if (!name) return id || "발행사";
  return id && name !== id ? `${name}(${id})` : name;
}

function memoTitle({company, ticker}) {
  return `${issuerDisplayName(company, ticker)} 신용 메모`;
}

// 파일명에 못 쓰는 문자(\ / : * ? " < > |)는 공백으로 바꾸고 연속 공백을
// 접는다(Windows/macOS 양쪽에서 안전).
//   "케이씨씨(002380) 신용 메모 2026-12-10.pdf"
function memoFileName({company, ticker, asOf}) {
  const when = (asOf || "").toString().trim();
  const raw = `${memoTitle({company, ticker})}${when ? ` ${when}` : ""}`;
  return raw.replace(/[\\/:*?"<>|]/g, " ").replace(/\s+/g, " ").trim() + ".pdf";
}

// 저장 결과를 안 거친 실시간 실행에는 company가 없다 — /cases 카탈로그가
// 이미 91개사의 회사명을 들고 있으므로 거기서 한 번만 받아 캐시한다.
// 실패해도 조용히 넘어간다(이름이 없으면 식별자만 쓰는 기존 동작).
let _companyCache = null;
async function lookupCompanyName(ticker) {
  if (!ticker) return "";
  try {
    if (_companyCache === null) {
      const resp = await fetch("/api/cases/catalog");
      _companyCache = resp.ok ? ((await resp.json()).tickers || {}) : {};
    }
    const entry = _companyCache[String(ticker).toUpperCase()] || _companyCache[String(ticker)];
    return (entry && entry.company) || "";
  } catch (e) {
    return "";
  }
}

// =====================================================================
// HITL — 분석 범위 승인 (2026-12-14)
// =====================================================================
// 그래프는 scope_approval에서 LangGraph interrupt()로 **실제로 멈춰**
// 있지만, 지금까지 프런트엔드가 POST /api/cases 직후 곧바로
// /approve {approved:true}를 호출해 사람이 개입할 틈이 없었다 —
// "과금 전에 사람이 승인한다"는 설명이 코드와 맞지 않았다.
// 이 함수가 인터럽트 payload를 그대로 보여주고 사용자의 클릭을 기다린다.
// 승인 전까지 LLM 호출은 0회이고, 거절하면 거기서 끝난다.
function awaitScopeApproval(boxId, interruptPayload) {
  return new Promise((resolve) => {
    const p = interruptPayload || {};
    const quasi = p.include_quasi_debt ? "포함" : "제외";
    $(boxId).innerHTML = `
      <div class="scenario-card kind-assumption" id="scope-approval-card">
        <div class="scenario-flag assumption">분석 범위 승인 — 아직 과금되지 않았습니다</div>
        <div class="scenario-condition">
          ${escapeHtml(p.message || "분석 범위를 승인하시겠습니까?")}
          <div class="headline-grid" style="margin-top:10px;">
            <div class="hl-item"><div class="label">발행사</div><div class="value">${escapeHtml(String(p.ticker || "—"))}</div></div>
            <div class="hl-item"><div class="label">공시 조회 기준일</div><div class="value">${escapeHtml(String(p.as_of || "—"))}</div></div>
            <div class="hl-item"><div class="label">판정 기준(τ)</div><div class="value">${fmtNum(p.tau)}</div></div>
            <div class="hl-item"><div class="label">준부채 점검</div><div class="value">${quasi}</div></div>
          </div>
          <div class="sub-note" style="margin-top:8px;">
            승인하면 여기서부터 실제 공시 조회·LLM 호출이 일어나 비용이 발생합니다.
            거절하면 아무것도 실행하지 않고 종료합니다.
          </div>
        </div>
        <div class="btn-row" style="margin-top:12px;">
          <button id="scope-approve-btn">승인하고 분석 실행</button>
          <button id="scope-reject-btn" class="ghost">거절</button>
        </div>
      </div>
    `;
    $("scope-approve-btn").addEventListener("click", () => resolve(true), {once: true});
    $("scope-reject-btn").addEventListener("click", () => resolve(false), {once: true});
  });
}

async function downloadMemo(payload, fileNameParts) {
  const resp = await fetch("/api/memo/pdf", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Requested-With": "brink-fetch", "X-CSRF-Token": window.brinkCsrfToken() },
    body: JSON.stringify(payload),
  });
  if (!resp.ok) { const t = await resp.text(); throw new Error(`${resp.status}: ${t}`); }
  const blob = await resp.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = fileNameParts ? memoFileName(fileNameParts) : `${payload.title}.pdf`;
  document.body.appendChild(a); a.click(); a.remove();
  URL.revokeObjectURL(url);
}

// =====================================================================
// "공통 경로"(큐레이션 없이 임의 티커) 결과 렌더링 — /analysis의 저장
// 결과 보기(common_pilot)와 /new-analysis의 방금 실행한 결과가 공유한다.
// 2026-12-13 — 한국(OpenDART) 발행사 확장에 맞춰 market-aware로 수정:
// 이전엔 통화·단위("USD / 백만 달러")와 공시 원문 링크(SEC EDGAR)가
// 전부 하드코딩이라, 한국 발행사 저장 결과를 열면 원 단위 금액이
// "백만 달러"로 잘못 표시되고 원문 링크도 만들어지지 않았다(실측 확인).
// s.market==="kr-dart"면 KRW/백만원 + DART 링크, 그 외(필드가 아예 없는
// 과거 저장 파일 포함)는 기존과 동일하게 USD/백만 달러 + EDGAR 링크로
// 폴백한다 — 기존 저장 결과는 전부 이 필드가 없으므로 동작 100% 동일.
// =====================================================================

function _commonCurrencyUnit(s) {
  if (s.market === "kr-dart") return {currency: s.currency || "KRW", unit: s.unit || "백만원"};
  return {currency: s.currency || "USD", unit: s.unit || "백만 달러"};
}
function _commonDocumentUrl(s, accession, primaryDocument) {
  if (s.market === "kr-dart") return dartDocumentUrl(accession);
  return edgarDocumentUrl(s.cik, accession, primaryDocument);
}

// 이미 저장된 결과의 접수번호 폴백.
// filing_accession은 2026-12-11까지 EDGAR 경로에서만 채워져(D-134) 한국
// 19건이 전부 비어 있다. 그런데 같은 값이 filing_ref.id와
// provenance[].accession에 멀쩡히 저장돼 있다 - 재실행 비용 없이 복원할 수
// 있다는 뜻이다. 백엔드는 고쳤지만 그건 **앞으로의 실행**에만 적용되므로,
// 기존 저장 결과를 위해 읽는 쪽에도 폴백을 둔다.
function _savedAccession(s) {
  if (s.filing_accession) return s.filing_accession;
  const ref = s.filing_ref || {};
  if (ref.id) return ref.id;
  const prov = Array.isArray(s.provenance) ? s.provenance : [];
  const hit = prov.find((r) => r && r.accession);
  return hit ? hit.accession : null;
}
function _savedFiledAt(s) {
  if (s.filing_filed_at) return s.filing_filed_at;
  const ref = s.filing_ref || {};
  return ref.filed_at || null;
}

function buildCommonBasisItems(s) {
  const items = [];
  const accession = _savedAccession(s);
  const filedAt = _savedFiledAt(s);
  const baseUrl = _commonDocumentUrl(s, accession, s.filing_primary_document);
  items.push({label: "D (12개월 내 상환 의무)", value: s.d_value, period_end: s.cash_period_end, filed_at: filedAt, accession: accession, url: baseUrl});
  items.push({label: "현금성 자산", value: s.cash_value, period_end: s.cash_period_end, filed_at: filedAt, accession: accession, url: baseUrl});
  const resolved = resolvedWithBranchGroups(s);
  const sources = s.resolved_resource_sources || {};
  const byName = {};
  for (const c of (s.credit_facility_candidates || [])) byName[c.name] = c;
  const resolvedNames = Object.keys(resolved);
  const decisiveName = resolvedNames.length
    ? resolvedNames.reduce((a, b) => (resolved[a] >= resolved[b] ? a : b))
    : null;
  for (const name of resolvedNames) {
    const src = sources[name] || {};
    const label = (byName[name] || {}).label || name;
    items.push({
      label: `${label} 가용액(조사됨)${branchGroupNote(s, name)}`, value: resolved[name], period_end: src.period_end, filed_at: src.as_of,
      accession: src.accession, url: _commonDocumentUrl(s, src.accession, src.primary_document),
      decisive: name === decisiveName,
    });
  }
  return items;
}

function renderCommonCandidates(s) {
  const candidates = s.credit_facility_candidates || [];
  if (!candidates.length) return "";
  const resolvedNames = new Set(Object.keys(resolvedWithBranchGroups(s)));
  const remainingNames = new Set(s.remaining_candidates || []);
  const rows = candidates.map(c => {
    const status = resolvedNames.has(c.name) ? `<span class="badge ok">조사됨</span>`
      : remainingNames.has(c.name) ? `<span class="badge warn">미조사(선택적 조사로 생략)</span>`
      : `<span class="badge warn">조사 시도·근거 부족</span>`;
    return `<tr><td>${escapeHtml(c.label)}</td><td>${escapeHtml(c.description || "")}</td><td>${status}</td></tr>`;
  }).join("");
  return `
    <div class="section-heading" style="margin-top:18px;">신용시설 탐색이 발견한 후보 (${candidates.length}건)</div>
    <div class="table-wrap">
      <table class="basis">
        <thead><tr><th>시설명(원문 발견 그대로)</th><th>유형</th><th>상태</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;
}

const ROLLFORWARD_CLASS_LABEL = {match: "일치", mismatch: "불일치", verification_impossible: "검증 불가"};
const ROLLFORWARD_MATERIALITY_PCT = 0.05;
// 2026-12-14 — source를 날것(xbrl/filing_text/account_fact/error)으로 보여주고
// 있었다. 같은 ε이라도 "구조화 수치 대조"와 "원문 추출"은 신뢰도가 다르므로
// 사용자가 구분할 수 있게 한국어로 풀어 쓴다.
const ROLLFORWARD_SOURCE_LABEL = {
  xbrl: "XBRL 구조화 수치 대조",
  account_fact: "DART 구조화 재무제표 대조",
  filing_text: "공시 원문 추출(구조화 수치 없어 보완 경로)",
  error: "조회 오류로 미완료",
};
function renderRollForwardStatus(s) {
  const rf = s.roll_forward_verification;
  if (!rf) return "";
  const cls = rf.classification === "match" ? "ok" : rf.classification === "mismatch" ? "bad" : "warn";
  const scopeNote = (rf.reasons || []).find(r => r.startsWith("참고:"));
  // 2026-12-14 — 이전에는 verification_impossible일 때만 사유를 보여줬다.
  // mismatch(잔차가 기준 초과)일 때가 오히려 "왜 안 맞는지"가 가장 궁금한
  // 상황인데 그 사유가 전부 숨겨져 있었다 — 두 경우 모두 보여준다.
  const showReasons = rf.classification !== "match";
  const reasonList = (rf.reasons || []).filter(r => !r.startsWith("참고:"));
  const basisRows = (rf.basis || []).filter(b => b.value !== null).map(b =>
    `<tr><td>${escapeHtml(b.label)}</td><td class="num">${fmtNum(b.value)}</td><td class="num">${escapeHtml(b.period_end || "—")}</td></tr>`
  ).join("");
  return `
    <div class="section-heading" style="margin-top:18px;">부채 증감 검증</div>
    <div class="scenario-card kind-followup">
      <div class="scenario-flag followup"><span class="badge ${cls}">${escapeHtml(ROLLFORWARD_CLASS_LABEL[rf.classification] || rf.classification)}</span></div>
      <div class="scenario-condition">
        비교 범위: ${escapeHtml(rf.debt_scope || "장기부채 합계(유동성 대체분 포함)")}
        ${scopeNote ? `<br/><strong>${escapeHtml(scopeNote)}</strong>` : ""}
        ${rf.epsilon !== null && rf.epsilon !== undefined ? `<br/>잔차 ε = ${fmtNum(rf.epsilon)} (기초 대비 ${(rf.pct_of_beginning * 100).toFixed(2)}%, 허용 기준 ${(ROLLFORWARD_MATERIALITY_PCT * 100).toFixed(0)}% 이하=일치 → ${rf.pct_of_beginning <= ROLLFORWARD_MATERIALITY_PCT ? "기준 이내" : "기준 초과"})` : ""}
        ${showReasons && reasonList.length ? `<br/>사유: ${reasonList.map(escapeHtml).join("; ")}` : ""}
        ${rf.source ? `<br/>근거: ${escapeHtml(ROLLFORWARD_SOURCE_LABEL[rf.source] || rf.source)}` : ""}
      </div>
      ${basisRows ? `<div class="table-wrap"><table class="basis"><thead><tr><th>항목</th><th>금액</th><th>기준일</th></tr></thead><tbody>${basisRows}</tbody></table></div>` : ""}
    </div>
  `;
}

// 준부채(공급망금융 등) 점검 결과 — 2026-12-14 추가.
// sweep_debt_like는 구현돼 있고 state에 quasi_debt_* 필드를 쓰지만, 화면에
// 읽는 곳이 **한 군데도 없어** 켜도 아무 변화가 안 보였다(실측 확인).
// D를 바꾸는 범위 결정이므로 반영 전후를 나란히 보여준다.
const QUASI_STATUS_LABEL = {
  included: "D에 반영됨",
  not_found: "공시에서 준부채 약정을 찾지 못함",
  excluded_overlap: "이미 보고된 부채와 중복 — 이중 계상 방지를 위해 제외",
  excluded_not_due_12mo: "12개월 내 지급 의무가 아니어서 제외",
  excluded_unknown_value: "근거는 찾았으나 금액을 특정하지 못해 제외",
};
function renderQuasiDebtStatus(s) {
  const status = s.quasi_debt_status;
  if (!status) return "";  // 토글을 끄면 단계 자체가 실행되지 않는다
  const cmp = s.quasi_debt_comparison;
  const {currency, unit} = _commonCurrencyUnit(s);
  const cls = status === "included" ? "warn" : "ok";
  return `
    <div class="section-heading" style="margin-top:18px;">준부채 점검</div>
    <div class="scenario-card kind-followup">
      <div class="scenario-flag followup"><span class="badge ${cls}">${escapeHtml(QUASI_STATUS_LABEL[status] || status)}</span></div>
      <div class="scenario-condition">
        ${s.quasi_debt_amount ? `확인 금액 ${fmtNum(s.quasi_debt_amount)} ${escapeHtml(currency)} ${escapeHtml(unit)}<br/>` : ""}
        ${cmp ? `반영 전 상한 ${fmtNum(cmp.g_max_before)} · 판정 ${escapeHtml(VERDICT_LABEL[cmp.verdict_before] || cmp.verdict_before || "—")}
                 <br/>반영 후 상한 ${fmtNum(cmp.g_max_after)} · 판정 ${escapeHtml(VERDICT_LABEL[cmp.verdict_after] || cmp.verdict_after || "—")}` : ""}
        <div class="sub-note" style="margin-top:6px;">
          재무제표에 부채로 계상되지 않았지만 12개월 내 지급 의무가 있는 약정을 D에 반영할지 판단합니다 —
          이미 보고된 부채와 겹치면 이중 계상을 막기 위해 제외합니다.
        </div>
      </div>
    </div>
  `;
}

const FALSIFY_STATUS_BADGE_CLASS = {
  passed: "ok", reversed: "warn", incomplete_budget: "warn", incomplete_evidence_error: "warn", not_run: "warn",
};
function renderFalsifyStatus(s) {
  const status = s.falsification_status;
  if (!status || status === "not_run") return "";
  const step = (s.trace || []).slice().reverse().find(t => t.stage === "falsify_conclusion");
  return `
    <div class="section-heading" style="margin-top:18px;">후속 공시 재검토</div>
    <div class="scenario-card kind-followup">
      <div class="scenario-flag followup"><span class="badge ${FALSIFY_STATUS_BADGE_CLASS[status] || "warn"}">${escapeHtml(FALSIFY_STATUS_LABEL[status] || status)}</span></div>
      <div class="scenario-condition">${step ? escapeHtml(step.description) : "반증 탐색 기록 없음"}</div>
    </div>
  `;
}

const RUN_SOURCE_LABEL = {
  common_pilot_rerun: "저장된 전체 분석 결과",
  fresh_run: "방금 새로 실행한 결과",
  own_history: "내 분석 이력",
  landing_sample_fixture_reproduction: "홈페이지 샘플 재현",
};

// 저장된 source 문자열을 화면 문구로 바꾼다. 알려진 키가 아니면 원문을
// 그대로 쓰지 않는다 — 2026-12-15 실측에서 "52개사 배치 실행
// (cohort_52_batch_runner.py, 비용 $0.0086)"처럼 스크립트 파일명이 그대로
// 노출됐다. 이전 가드는 "길면 내부용"이라는 길이 기준(<=50)이었는데,
// 문제의 문자열이 정확히 49자라 통과했다 — 길이는 내부용 여부와 아무
// 상관이 없다. 내용으로 판단한다.
const _INTERNAL_SOURCE_RE = /\.(?:py|json|csv|md)\b|[/\\]|--[a-z]/i;
function runSourceLabel(source) {
  if (!source) return "알 수 없음";
  if (RUN_SOURCE_LABEL[source]) return RUN_SOURCE_LABEL[source];
  // 배치 실행은 "어떻게 돌렸는지"가 사용자에게도 의미 있는 정보라 살리되,
  // 스크립트명·비용 같은 내부 값은 떼고 성격만 남긴다.
  if (source.startsWith("52개사 배치")) return "52개사 코호트 배치 실행";
  if (_INTERNAL_SOURCE_RE.test(source) || /^[a-z0-9_]+$/.test(source)) return "저장된 실행 기록";
  return source;
}
// ISO 타임스탬프를 화면용으로 줄인다 — "2026-12-10T16:16:09.353977+00:00"은
// 소수점 이하 마이크로초까지 그대로 노출돼 읽히지 않았다(2026-12-15).
function _shortTimestamp(iso) {
  if (!iso) return "—";
  const m = String(iso).match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/);
  return m ? `${m[1]} ${m[2]}` : String(iso);
}

function renderProvenance(meta) {
  if (!meta || Object.keys(meta).length === 0) {
    return `
      <div class="scenario-card kind-followup" style="margin-bottom:12px;">
        <div class="scenario-flag followup">실행 출처: 저장 기록 없음</div>
        <div class="scenario-condition">이 결과 파일에는 조회 기준일·실행 시각 메타데이터가 없습니다(과거 형식) — 현재 입력창이나 다른 실행 결과로 대체 표시하지 않습니다.</div>
      </div>
    `;
  }
  // 핵심 설명은 renderDataCompletenessNotice가 따로 맡는다.
  const sourceLabel = runSourceLabel(meta.source);
  const issuesHtml = (meta.known_issues || []).map(msg => `
    <div class="scenario-condition" style="margin-top:6px;">⚠ ${escapeHtml(msg)}</div>
  `).join("");
  return `
    <div class="scenario-card kind-followup" style="margin-bottom:12px;">
      <div class="scenario-flag followup">실행 출처: ${escapeHtml(sourceLabel)}</div>
      <div class="scenario-condition meta-lines">
        <div><b>조회 기준일</b> ${escapeHtml(meta.as_of ?? "—")}</div>
        <div><b>판정 기준</b> ${meta.tau ?? "—"}</div>
        <div><b>실행 시각</b> ${escapeHtml(_shortTimestamp(meta.generated_at))}${meta.commit ? ` · 버전 ${escapeHtml(meta.commit)}` : ""}</div>
      </div>
      ${issuesHtml}
    </div>
  `;
}

// 2026-12-10 — 52개사 배치(eval/cohort_52_batch_runner.py --execute)로
// 생성된 저장 결과 45건은 CHECKPOINT_BACKEND=memory 때문에 최종 판정만
// 기록하고 D·현금·근거 표·부족액 범위는 애초에 저장하지 않았다(버그가
// 아니라 그 배치 스크립트 자체의 설계 — run_metadata.source에 그대로
// 문서화돼 있음). 그 사실을 모르면 "미확인"만 가득한 근거 표가 고장난
// 것처럼 보인다 — d_value 자체가 없으면 범위·근거 섹션을 아예 그리지
// 않고 그 이유를 먼저 설명한다.
function hasStoredEvidence(s) {
  return s.d_value !== undefined && s.d_value !== null;
}

// d_value가 없는 데에는 **원인이 두 가지**인데 한쪽 설명만 내보내고
// 있었다(DEFECT_LOG.md D-125).
//
//   (1) 원본 공시에 정형 만기 데이터 자체가 없다 — terminal_reason이
//       "data_missing". 다시 실행해도 결과는 같다. DBD·XOM이 여기다.
//   (2) 실행은 했는데 그때 배치가 근거를 저장하지 않았다. 다시 실행하면
//       근거까지 채워진다.
//
// 이전에는 (2)의 문구를 무조건 붙여서, DBD·XOM 화면에 헤드라인의 맞는
// 사유("정형 데이터 자체가 없어 분석을 시작하지 못했습니다")와 "52개사
// 배치 때 저장되지 않았습니다 / 다시 실행하면 재현할 수 있습니다"가
// **동시에** 떴다. DBD는 그 배치 소속도 아니다(common_pilot_rerun).
function renderDataCompletenessNotice(s) {
  if (s && s.terminal_reason === "data_missing") {
    // 헤드라인 사유 문장이 이미 정확히 설명한다 — 틀린 원인을 덧붙이지
    // 않는다. 재실행해도 달라지지 않는다는 점만 분명히 해 둔다.
    return `
      <div class="scenario-card kind-assumption" style="margin-top:14px;">
        <div class="scenario-flag assumption">⚠ 원본 공시에 필요한 정형 데이터가 없습니다</div>
        <div class="scenario-condition">
          12개월 내 상환 원금을 구성할 만기 스케줄 태그도, 대차대조표 유동성 분류 태그도 공시에 없습니다.
          저장이 누락된 것이 아니라 <strong>원본에 없는 것</strong>이라, 다시 실행해도 같은 결과입니다 —
          추정값으로 채우지 않고 미실행으로 남깁니다.
        </div>
      </div>
    `;
  }
  return `
    <div class="scenario-card kind-assumption" style="margin-top:14px;">
      <div class="scenario-flag assumption">⚠ 이 저장 결과는 판정 요약만 보관돼 있습니다</div>
      <div class="scenario-condition">
        52개사 공통 실행 배치(2026-12-07) 실행 당시 메모리에만 있던 상세 근거(금액·공시 접수번호·근거 표·부족액 범위)는
        저장되지 않고 최종 판정만 기록됐습니다 — 지어내지 않고 정직하게 비워 둡니다. 같은 조회 기준일로 다시 실행하면
        같은 결론을 재현할 수 있습니다(재실행은 새 비용이 발생합니다).
      </div>
    </div>
  `;
}

// 금액은 저장됐는데 그 금액의 **출처**(공시 접수번호·기준일)가 저장되지
// 않은 구형 레코드가 8건 있다(저장 89건 중 004000·004980·069260·084010·
// 091700·ABBV·MCD·VZ). 게이트는 d_value만 보므로 전부 통과하고, 근거 표의
// "수치 기준일 / 공시 접수일 / 공시 원문" 열이 통째로 —로 뜬다. 설명이
// 없으면 링크가 깨진 것처럼 보인다(DEFECT_LOG.md D-126).
// 특히 004980은 부족확정 3건 중 하나라 심사위원이 직접 열어볼 건이다.
function renderMissingProvenanceNotice(s) {
  if (!hasStoredEvidence(s)) return "";           // 위 안내문이 이미 설명함
  const hasAnySource = Boolean(_savedAccession(s))
    || Object.values(s.resolved_resource_sources || {}).some((v) => v && v.accession);
  if (hasAnySource) return "";
  return `
    <div class="scenario-card kind-assumption" style="margin-top:12px;">
      <div class="scenario-flag assumption">⚠ 금액은 저장됐지만 공시 출처가 저장되지 않았습니다</div>
      <div class="scenario-condition">
        이 결과는 실제 실행으로 나온 값이지만(실행 로그 참고), 당시 저장 형식이 공시 접수번호와 수치 기준일을
        함께 기록하지 않았습니다 — 그래서 아래 근거 표의 기준일·접수일·원문 열이 비어 있습니다.
        <strong>없는 출처를 지어내지 않고 비워 둡니다.</strong> 같은 조회 기준일로 다시 실행하면 출처까지 채워집니다.
      </div>
    </div>
  `;
}

// ticker는 state 자체(s.ticker)에서 읽는다 — 이전엔 DOM의 #field-common-
// ticker 입력값을 직접 읽어서, "실행 폼이 있는 화면"에서만 동작했다
// (2026-12-13 수정: /new-analysis처럼 같은 폼이 없는 페이지에서도, 또는
// 저장 결과를 열람만 할 때도 안전하게 동작해야 한다 — 저장된 state에는
// ticker가 항상 있으므로 그걸 그대로 쓰는 게 더 정확하기도 하다).
// 2026-12-15 — 판정 요약 카드. 이전에는 발행사명·판정·결론·부족액·기준일이
// 각각 따로 떠서, 가장 중요한 금액이 본문 글씨 크기로 묻혔다. 한 덩어리로
// 묶고 금액을 초점으로 올린다. 근거가 없는 건(d_value 없음)은 금액 자리를
// 비우고 사유만 보여준다 — 없는 숫자를 지어내지 않는다.
function renderVerdictCard(s, company) {
  const name = company || s.ticker || "발행사";
  const tickerSub = company && s.ticker && company !== s.ticker ? escapeHtml(s.ticker) : "";
  const hasEvidence = hasStoredEvidence(s);
  const isPoint = _rangeCollapsedToPoint(s);
  let amountHtml = "";
  if (hasEvidence) {
    const {currency, unit} = _commonCurrencyUnit(s);
    const valueHtml = isPoint
      ? `${fmtNum(s.final_g_max)}`
      : `${fmtBound(s.final_g_min, s.final_g_min_unbounded ? "하한 미확정" : null, "하한 데이터 누락")} ~ ${fmtBound(s.final_g_max, s.final_g_max_unbounded ? "상한 미확정" : null, "상한 데이터 누락")}`;
    amountHtml = `
      <div class="vc-amount">
        <div class="vc-amount-label">${isPoint ? "부족액(확정값)" : "부족액 범위"}</div>
        <div class="vc-amount-value">${valueHtml}<span class="vc-unit">${escapeHtml(currency)} · ${escapeHtml(unit)}</span></div>
      </div>`;
  }
  return `
    <div class="verdict-card">
      <div class="vc-head">
        <div>
          <div class="vc-name">${escapeHtml(name)}</div>
          ${tickerSub ? `<div class="vc-ticker">${tickerSub}</div>` : ""}
        </div>
        <div class="vc-badge">${verdictBadge(s.final_verdict)}</div>
      </div>
      <div class="vc-reason">${escapeHtml(reasonSummary(s.final_verdict, s.terminal_reason))}</div>
      ${amountHtml}
      <div class="vc-meta">
        <span><b>공시 조회 기준일</b> ${escapeHtml(s.as_of || "—")}</span>
        <span><b>판정 기준</b> ${fmtNum(s.tau)}</span>
        <span><b>종료 사유</b> ${escapeHtml(terminalReasonText(s.terminal_reason))}</span>
      </div>
    </div>
  `;
}
// 2026-12-14 — 하한=상한이면 "구간"이 아니라 "확정값"으로 표기한다.
// 실측(저장 89건): 13%가 하한=상한이고 **전부 미확인 후보 0건**이었다 —
// 불확실성이 남아 있지 않아 구간이 한 점으로 모인 정상 결과다. 그런데
// 화면은 "x ~ x"로 그려서, '분석 방법' 페이지의 "점추정이 아니라 범위로
// 판정합니다"라는 설명과 어긋나 보였다(사용자 지적). 구간법이 실패한 게
// 아니라 **가장 좋은 결과**(불확실성 0)라는 걸 말로 적어 준다.
function _rangeCollapsedToPoint(s) {
  const a = s.final_g_min, b = s.final_g_max;
  if (s.final_g_min_unbounded || s.final_g_max_unbounded) return false;
  if (a === null || a === undefined || b === null || b === undefined) return false;
  if (!isFinite(a) || !isFinite(b)) return false;
  return Math.abs(a - b) < 1e-9;
}

function renderCommonRange(s) {
  const isPoint = _rangeCollapsedToPoint(s);
  const noteHtml = isPoint
    ? "미확인 변수가 남아 있지 않아 범위가 한 값으로 확정됐습니다 — 구간 계산의 결과이지 점추정이 아닙니다."
    : "하한 ~ 상한(사용 가능한 자원을 가장 적게/많이 잡았을 때의 부족액)";
  // 금액·기준일·판정기준은 판정 요약 카드로 올라갔다(2026-12-15).
  // 여기는 그 숫자가 무엇을 뜻하는지 설명하는 자리만 남긴다 — 같은 값을
  // 두 번 크게 보여주면 어느 쪽이 결론인지 흐려진다.
  return `
    <div class="range-note">${noteHtml}</div>
    ${formulaDetail(s.tau)}
  `;
}

// 2026-12-14 — 후보 식별자(name)가 아니라 사람이 읽는 라벨로 바꿔 메모에
// 넣는다. state의 investigated_names/remaining_candidates는 슬러그
// (예: "borrowing_commitment_borrowing_facility_0")라 그대로 PDF에 넣으면
// 읽을 수 없다.
function _candidateLabels(s, names) {
  const byName = {};
  for (const c of s.credit_facility_candidates || []) byName[c.name] = c.label || c.name;
  return (names || []).map(n => byName[n] || n);
}

// 2026-12-14 — 4개 메모 페이로드 빌더(공통/RRX/KR/TUP)가 공유한다.
// 전부 같은 state 모양을 쓰므로 빌더마다 복제하지 않는다.
function buildVerificationMemo(s) {
  const rf = s.roll_forward_verification;
  const falsifyStep = (s.trace || []).filter(t => t.stage === "falsify_conclusion").slice(-1)[0];
  if (!s.falsification_status && !rf && !s.terminal_reason) return null;
  return {
    falsification_status: s.falsification_status || null,
    falsification_note: falsifyStep ? falsifyStep.description : null,
    terminal_reason: s.terminal_reason || null,
    roll_forward: rf ? {
      classification: rf.classification || null,
      debt_scope: rf.debt_scope || null,
      epsilon: rf.epsilon === undefined ? null : rf.epsilon,
      pct_of_beginning: rf.pct_of_beginning === undefined ? null : rf.pct_of_beginning,
      source: rf.source || null,
      reasons: rf.reasons || [],
    } : null,
  };
}

// 미확인으로 남은 항목을 숨기지 않고 이름으로 적는다(사용자 요청,
// "선택적 조사로 생략한 항목들도 전체적으로 확인되도록").
function buildInvestigationScopeMemo(s) {
  const investigated = _candidateLabels(s, s.investigated_names);
  const remaining = _candidateLabels(s, s.remaining_candidates);
  if (!investigated.length && !remaining.length) return null;
  return {investigated, remaining, excluded: [], note: null};
}

function buildCommonMemoPayload(s, st) {
  const notes = [];
  for (const msg of (st.runMetadata && st.runMetadata.known_issues) || []) notes.push(`⚠ ${msg}`);
  const {currency, unit} = _commonCurrencyUnit(s);
  return {
    title: memoTitle({company: st.company, ticker: s.ticker}),
    subtitle: s.market === "kr-dart" ? "공통 OpenDART 경로 · 신용시설 탐색 실 발견" : "공통 EDGAR 경로 · 신용시설 탐색 실 발견",
    as_of: String(s.as_of || ""), final_verdict: s.final_verdict, tau: s.tau,
    currency, unit,
    g_min: s.final_g_min_unbounded ? null : s.final_g_min, g_min_label: s.final_g_min_unbounded ? "하한 미확정" : null,
    g_max: s.final_g_max_unbounded ? null : s.final_g_max, g_max_label: s.final_g_max_unbounded ? "상한 미확정" : null,
    basis_items: buildCommonBasisItems(s), notes,
    process_summary: {
      tool_calls: s.tool_calls_used, llm_calls: s.llm_calls_used, cost_usd: s.cost_usd_used,
      candidates_investigated: (s.investigated_names || []).length,
      candidates_total: (s.credit_facility_candidates || []).length,
    },
    // 2026-12-14 — 이전까지 종료 사유와 부채 증감 검증이 notes 문자열 하나로
    // 눌려 들어갔고, 반증 탐색 결과는 PDF에 아예 없었다. 전용 섹션으로 보낸다.
    verification: buildVerificationMemo(s),
    investigation_scope: buildInvestigationScopeMemo(s),
  };
}

// st({result, runMetadata, savedToHistory})를 인자로 받는다 — 이전엔
// analysis.js의 전역 issuerState.common을 직접 읽었는데(2026-12-13 수정),
// /new-analysis는 그 전역이 없으므로 호출부가 자기 상태를 넘기게 바꿨다.
function renderSaveToHistoryRow(st) {
  if (!st.result) return "";
  if (st.savedToHistory) {
    return `<div class="scope-note">이 분석은 로그인한 계정의 <a class="text-link" href="/account">내 분석</a>에 자동으로 저장되었습니다.</div>`;
  }
  return "";
}
function wireSaveToHistoryButton() { /* 저장은 서버가 완료 시점에 자동 처리 — 별도 버튼 없음 */ }

// ── 아래 세 렌더러는 2026-12-10 신규(DEFECT_LOG.md D-115~117).
// 전부 상태에 **값이 실제로 들어 있는데 화면에 읽는 코드가 없어서** 조용히
// 버려지던 것들이다(저장 89건 기준: 조사 판단 근거 36건, 실사 질의 12건,
// 데이터 품질 플래그 3건, 조사 전 상한 79건). 하필 "단순 LLM 호출이 아니라
// Agent 구조"를 보여주는 자료가 전부 여기 있었다.

const PROVENANCE_SOURCE_LABEL = {
  xbrl_tag: "XBRL 구조화 태그",
  account_fact: "DART 구조화 재무제표",
  filing_text: "공시 원문 추출(LLM)",
  code_calculation: "코드 계산",
};

// 각 수치가 **구조화 데이터에서 왔는지 원문 추출에서 왔는지**를 집계해
// 보여준다. "LLM이 어디에 개입했나"에 직접 답하는 자료인데(저장 89건 중
// 79건에 값이 있다) 읽는 코드가 없어 버려지고 있었다(DEFECT_LOG.md D-120).
function renderProvenanceSummary(s) {
  const rows = Array.isArray(s.provenance) ? s.provenance : [];
  if (!rows.length && !s.model_id) return "";
  const counts = {};
  for (const r of rows) {
    const k = (r && r.source) || "unknown";
    counts[k] = (counts[k] || 0) + 1;
  }
  const parts = Object.entries(counts)
    .map(([k, n]) => `${escapeHtml(PROVENANCE_SOURCE_LABEL[k] || k)} ${n}건`);
  return `
    <div class="sub-note" style="margin-top:8px;">
      ${parts.length ? `근거 출처: ${parts.join(" · ")}` : ""}
      ${s.model_id ? `${parts.length ? " · " : ""}원문 추출 모델 <code>${escapeHtml(s.model_id)}</code>` : ""}
    </div>
  `;
}

// 조사 전 → 조사 후로 범위가 얼마나 좁혀졌는지, 그리고 Agent가 **왜** 그
// 변수를 먼저 조사하기로 했는지. 후자(current_unknown_reason)는 과거 조사
// 이력 통계까지 근거로 든 판단문이라 "호출 한 번"과 가장 크게 갈리는 지점이다.
// 저장된 과거 결과에는 이미 태그가 섞여 있으므로(백엔드 수정은 새 실행에만
// 적용된다) 렌더 시점에도 한 번 더 털어낸다.
const SCAFFOLD_TAG_RE = /<\/?(?:reason|thinking|answer|output|result)\s*\/?>/g;
function stripScaffolding(text) {
  return typeof text === "string" ? text.replace(SCAFFOLD_TAG_RE, "").trim() : text;
}

function renderInvestigationEffect(s) {
  const reason = stripScaffolding(s.current_unknown_reason);
  const narrowed = s.pre_g_max !== null && s.pre_g_max !== undefined
    && s.final_g_max !== null && s.final_g_max !== undefined
    && Math.abs(s.pre_g_max - s.final_g_max) > 1e-9;
  if (!reason && !narrowed) return "";
  const {currency, unit} = _commonCurrencyUnit(s);
  const verdictMoved = s.pre_verdict && s.final_verdict && s.pre_verdict !== s.final_verdict;
  return `
    <div class="section-heading" style="margin-top:18px;">조사가 바꾼 것</div>
    <div class="scenario-card kind-followup">
      ${narrowed ? `
      <div class="scenario-condition">
        조사 전 상한 ${fmtNum(s.pre_g_max)} ${escapeHtml(currency)} ${escapeHtml(unit)}
        ${s.pre_verdict ? ` · 판정 ${escapeHtml(VERDICT_LABEL[s.pre_verdict] || s.pre_verdict)}` : ""}
        <br/>조사 후 상한 ${fmtNum(s.final_g_max)} ${escapeHtml(currency)} ${escapeHtml(unit)}
        ${s.final_verdict ? ` · 판정 ${escapeHtml(VERDICT_LABEL[s.final_verdict] || s.final_verdict)}` : ""}
        ${verdictMoved ? `<br/><span class="badge ok">조사로 판정이 확정됐습니다</span>` : ""}
      </div>` : ""}
      ${reason ? `
      <div class="sub-note" style="margin-top:${narrowed ? "8px" : "0"};">
        <strong>조사 순서를 정한 근거</strong><br/>${escapeHtml(reason)}
      </div>` : ""}
    </div>
  `;
}

// check_constraints가 남긴 데이터 품질 플래그. "만기 스케줄 태그와 대차대조표
// 유동성 분류 태그가 N% 차이" 같은 내용이라, 어느 수치를 왜 채택했는지를
// 설명하는 자료다 — 심사위원이 가장 먼저 물을 질문이기도 하다.
function renderDataQualityFlags(s) {
  const flags = s.constraint_flags;
  if (!Array.isArray(flags) || !flags.length) return "";
  return `
    <div class="section-heading" style="margin-top:18px;">데이터 품질 확인</div>
    <div class="scenario-card kind-followup">
      <div class="scenario-flag followup"><span class="badge warn">${flags.length}건 확인</span></div>
      <div class="scenario-condition">
        ${flags.map((f) => `<div style="margin-bottom:6px;">${escapeHtml(String(f))}</div>`).join("")}
      </div>
    </div>
  `;
}

// 판정이 미결로 끝났을 때, 무엇을 확인하면 결론이 나는지. 손익분기값은 코드가
// 계산하고 LLM은 문구만 쓴다(app/orchestration/dd_questions.py).
function renderDdQuestion(s) {
  const q = s.dd_question;
  if (!q) return "";
  const {currency, unit} = _commonCurrencyUnit(s);
  return `
    <div class="section-heading" style="margin-top:18px;">결론을 내려면 확인할 것</div>
    <div class="scenario-card kind-followup">
      <div class="scenario-flag followup">
        <span class="badge ${q.computable ? "ok" : "pending"}">${q.computable ? "임계값 계산됨" : "확인 항목만 제시"}</span>
      </div>
      <div class="scenario-condition">
        <div style="font-weight:600;margin-bottom:6px;">${escapeHtml(q.question_text || "")}</div>
        ${q.computable && q.breakeven_value !== null && q.breakeven_value !== undefined
          ? `<div class="sub-note">손익분기 ${fmtNum(q.breakeven_value)} ${escapeHtml(currency)} ${escapeHtml(unit)}
             — 이 값은 코드가 계산했고 LLM은 문구만 작성했습니다.</div>` : ""}
        ${q.if_yes ? `<div style="margin-top:8px;"><strong>예</strong> — ${escapeHtml(q.if_yes.replace(/^예\s*—\s*/, ""))}</div>` : ""}
        ${q.if_no ? `<div style="margin-top:4px;"><strong>아니오</strong> — ${escapeHtml(q.if_no.replace(/^아니오\s*—\s*/, ""))}</div>` : ""}
        ${Array.isArray(q.required_data) && q.required_data.length ? `
          <div class="sub-note" style="margin-top:8px;">
            필요한 자료: ${q.required_data.map((r) => escapeHtml(String(r))).join(" · ")}
          </div>` : ""}
      </div>
    </div>
  `;
}


// 2026-12-15 — 판정을 바꾸지 않는 보조 검증(부채 증감·준부채·데이터 품질)을
// 한 묶음으로 모은다. 실측에서 "부채 증감 검증 — 검증 불가" 한 블록이
// 226px을 차지해 결론·근거·반증과 같은 비중으로 읽혔기 때문이다.
//
// 접는 장치(details)는 완전히 걷어냈다(2026-12-15, 사용자 지시). 기본
// 펼침으로 바꿔도 "접을 수 있다"는 표시가 남아 있으면 눌러서 숨길 수 있고,
// 이 제품이 신뢰성 근거로 내세우는 것이 "검증 범위를 분모까지 공개한다"는
// 점이라 숨길 수단 자체를 두지 않는다. 묶음 제목과 요약 칩만 남겨 "이건
// 결론이 아니라 보조 확인"이라는 위계를 표시한다.
const _RF_SUMMARY = {match: "일치", mismatch: "불일치", verification_impossible: "검증 불가"};
function renderSupportingChecks(s) {
  const parts = [renderRollForwardStatus(s), renderQuasiDebtStatus(s), renderDataQualityFlags(s)]
    .filter(Boolean);
  if (!parts.length) return "";
  const chips = [];
  const rf = s.roll_forward_verification;
  if (rf) chips.push(`부채 증감 ${_RF_SUMMARY[rf.classification] || rf.classification}`);
  if (s.quasi_debt_status) chips.push(`준부채 ${QUASI_STATUS_LABEL[s.quasi_debt_status] || s.quasi_debt_status}`);
  const flags = Array.isArray(s.constraint_flags) ? s.constraint_flags.length : 0;
  if (flags) chips.push(`데이터 품질 ${flags}건`);
  return `
    <div class="supporting-checks">
      <div class="sc-head">
        <span class="sc-title">보조 검증</span>
        <span class="sc-chips">${chips.map(c => `<span class="sc-chip">${escapeHtml(c)}</span>`).join("")}</span>
      </div>
      <div class="sc-body">${parts.join("")}</div>
    </div>
  `;
}

function renderCommonResult(st) {
  const s = st.result;
  if (!s) return;
  // 2026-12-10 재배치 — 이전에는 PDF 버튼이 헤드라인 바로 뒤, 범위·근거
  // 표보다 앞에 있었다(사용자 지침 위반: "판정 → 부족액 범위 → 판정을
  // 가른 근거 → 공시 원문·PDF" 순으로 읽혀야 함). 후보목록·실행단계는
  // 핵심 4단 다음의 보충 조사 내역으로 한 단 낮춘다.
  const secondaryHtml = [renderCommonCandidates(s), renderSteps(s.trace)].filter(Boolean).join("");
  const evidenceAvailable = hasStoredEvidence(s);
  $("result-panel").innerHTML = `
    <div class="panel">
      ${renderProvenance(st.runMetadata)}
      ${renderVerdictCard(s, st.company)}
      ${evidenceAvailable ? renderCommonRange(s) : renderDataCompletenessNotice(s)}
      ${renderMissingProvenanceNotice(s)}
      ${evidenceAvailable ? renderBasisTable(buildCommonBasisItems(s), "판정을 가른 공시 근거") : ""}
      ${evidenceAvailable ? renderProvenanceSummary(s) : ""}
      <div class="btn-row" style="margin-top:14px;"><button id="common-pdf-btn">신용 메모 PDF 다운로드</button></div>
      ${evidenceAvailable ? renderInvestigationEffect(s) : ""}
      ${evidenceAvailable ? renderDdQuestion(s) : ""}
      ${evidenceAvailable ? renderFalsifyStatus(s) : ""}
      ${evidenceAvailable ? renderSupportingChecks(s) : ""}
      ${secondaryHtml ? `<div class="result-secondary">${secondaryHtml}</div>` : ""}
      ${renderTrace(s.trace)}
      ${renderSaveToHistoryRow(st)}
    </div>
  `;
  wireSaveToHistoryButton();
  $("common-pdf-btn").addEventListener("click", async () => {
    try {
      // 실시간 실행에는 st.company가 없다 — 카탈로그에서 한 번 찾아 본다.
      if (!st.company) st.company = await lookupCompanyName(s.ticker);
      await downloadMemo(buildCommonMemoPayload(s, st), {company: st.company, ticker: s.ticker, asOf: s.as_of});
    } catch (e) { alert("PDF 생성 실패: " + e.message); }
  });
}
