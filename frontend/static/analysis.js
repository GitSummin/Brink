// /analysis 전용 — RRX·국도화학·Tupperware(큐레이션 데모) + "새 발행사
// 분석"(공통 경로, 임의 티커·시장 선택) 네 탭을 한 페이지에서 전환한다.
// 분석 API 호출·판정 로직은 전혀 바꾸지 않았다 — 카탈로그(cases.js, 별도
// 페이지)만 분리됐고, 여기서는 그 카탈로그가 넘겨주는 ?view=/?ticker=/
// ?tab=/?market= 딥링크를 받아 처리한다.
//
// 2026-12-13 — 공용 유틸·"공통 경로" 렌더링(escapeHtml...downloadMemo,
// buildCommonBasisItems...renderCommonResult)을 analysis-common.js로
// 추출했다. analysis.html이 그 파일을 이 스크립트보다 먼저 로드해야 한다.
// 2026-12-14 — "새 발행사 분석"을 별도 /new-analysis 페이지로 뗐다가,
// "3개 예시만 있는 전용 페이지가 왜 따로 있는지 모르겠다, 일반적인 형태로
// 만들려면 전부 선택 가능하게 하라"는 지적에 따라 이 페이지의 네 번째 탭
// (common)으로 다시 합쳤다 — 그 페이지가 쓰던 시장 선택(MARKET_CONFIG)만
// 이 탭 안으로 옮겨왔다.


// =====================================================================
// 발행사별 설정 — 선택 탭, 입력 필드, 실행/후속 액션, 렌더링
// =====================================================================

let activeIssuer = "rrx";
const issuerState = {rrx: {}, kr: {}, tup: {}, common: {}};
const _TODAY = new Date().toISOString().slice(0, 10);

// "새 발행사 분석" 탭(common) 전용 — 시장(미국/한국)에 따라 티커 입력
// 형식·예시가 달라진다(옛 /new-analysis 페이지에서 그대로 옮김).
const MARKET_CONFIG = {
  us: {
    label: "미국 발행사", market: "us-gaap", tickerLabel: "티커(영문)", tickerPlaceholder: "예: NDSN",
    examples: [{label: "NDSN (Nordson)", ticker: "NDSN"}, {label: "ROP (Roper Technologies)", ticker: "ROP"}],
  },
  kr: {
    label: "한국 발행사", market: "kr-dart", tickerLabel: "종목코드(숫자 6자리)", tickerPlaceholder: "예: 004430",
    examples: [{label: "004430 (송원산업)", ticker: "004430"}, {label: "004980 (성신양회)", ticker: "004980"}],
  },
};
let activeMarket = "us";

let appMeta = {commit: null};
(async () => {
  try {
    const r = await fetch("/api/meta");
    if (r.ok) appMeta = await r.json();
  } catch (e) { /* 메타 조회 실패는 치명적이지 않음 — 버전 표시만 생략 */ }
})();

function switchIssuer(id) {
  activeIssuer = id;
  for (const tabId of Object.keys(ISSUERS)) {
    $(`tab-${tabId}`).classList.toggle("active", tabId === id);
  }
  renderRunPanel();
  $("result-panel").innerHTML = "";
}

// "새 발행사 분석" 탭 전용 — 시장 전환 시 티커 필드 형식·예시만 다시
// 그린다(다른 탭으로 갈아타는 게 아니므로 switchIssuer는 쓰지 않는다).
function setActiveMarket(market) {
  activeMarket = market;
  document.querySelectorAll(".common-market-btn").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.market === activeMarket);
  });
  renderCommonFields();
  $("result-panel").innerHTML = "";
}

function renderCommonFields() {
  const mcfg = MARKET_CONFIG[activeMarket];
  $("run-panel-fields").innerHTML = `
    <div class="field"><label>${escapeHtml(mcfg.tickerLabel)}</label><input id="field-common-ticker" placeholder="${escapeHtml(mcfg.tickerPlaceholder)}" size="10" /></div>
    <div class="field"><label>공시 조회 기준일</label><input id="field-common-asof" value="${_TODAY}" size="12" /></div>
    <div class="field"><label>판정 기준(τ)</label><input id="field-common-tau" value="0.0" size="6" /></div>
    <div class="field">
      <label title="공급망금융 등 재무제표에 부채로 계상되지 않은 준부채를 D에 반영할지 여부">준부채 점검</label>
      <label style="display:flex;align-items:center;gap:6px;font-weight:400;">
        <input type="checkbox" id="field-common-quasi" />
        <span style="font-size:13px;">공급망금융 등 포함</span>
      </label>
    </div>
    <div class="field" style="align-self:flex-end;">
      <label>예시로 채우기</label>
      <div>${mcfg.examples.map((ex, i) => `<button type="button" class="ghost example-btn" data-idx="${i}" style="margin-right:6px;">${escapeHtml(ex.label)}</button>`).join("")}</div>
    </div>
  `;
  document.querySelectorAll(".example-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      const ex = mcfg.examples[parseInt(btn.dataset.idx, 10)];
      $("field-common-ticker").value = ex.ticker;
    });
  });
}

function renderRunPanel() {
  const cfg = ISSUERS[activeIssuer];
  $("run-panel-title").textContent = cfg.name;
  $("run-panel-sub").textContent = cfg.subtitle;
  if (activeIssuer === "common") {
    $("common-market-row").innerHTML = `
      <div class="issuer-tabs common-market-tabs" role="tablist" aria-label="시장 선택">
        <div class="issuer-tab${activeMarket === "us" ? " active" : ""} common-market-btn" data-market="us" role="tab"><div class="name">미국 발행사</div></div>
        <div class="issuer-tab${activeMarket === "kr" ? " active" : ""} common-market-btn" data-market="kr" role="tab"><div class="name">한국 발행사</div></div>
      </div>
    `;
    document.querySelectorAll(".common-market-btn").forEach(btn => {
      btn.addEventListener("click", () => setActiveMarket(btn.dataset.market));
    });
    renderCommonFields();
  } else {
    $("common-market-row").innerHTML = "";
    $("run-panel-fields").innerHTML = cfg.fields.map(f => `
      <div class="field"><label>${escapeHtml(f.label)}</label><input id="field-${f.id}" value="${escapeHtml(f.default)}" size="${f.size || 10}" /></div>
    `).join("");
  }
  $("run-btn").textContent = cfg.runLabel;
  clearBox("run-state-box");
}

const ISSUERS = {
  rrx: {
    name: "Regal Rexnord (RRX)",
    shortName: "RRX", market: "큐레이션 데모 · 미국 SEC EDGAR",
    subtitle: "FY2025 10-K · 12개월 내 상환 의무 vs 리볼빙·Term Facility 가용액 · USD 백만 달러",
    fields: [
      {id: "rrx-asof", label: "공시 조회 기준일", default: "2026-12-03"},
      {id: "rrx-tau", label: "판정 기준(τ)", default: "0.0", size: 6},
    ],
    runLabel: "분석 실행",
  },
  kr: {
    name: "국도화학 (KukDo Chemical, 007690)",
    shortName: "국도화학", market: "큐레이션 데모 · 한국 OpenDART",
    subtitle: "FY2023 사업보고서 · 유동성장기부채 vs 원화대출한도 미사용액 · KRW 백만원",
    fields: [
      {id: "kr-code", label: "종목코드", default: "007690", size: 8},
      {id: "kr-year", label: "사업연도", default: "2023", size: 6},
      {id: "kr-asof", label: "공시 조회 기준일", default: "2024-04-01"},
      {id: "kr-tau", label: "판정 기준(τ)", default: "0.0", size: 6},
    ],
    runLabel: "분석 실행",
  },
  tup: {
    name: "Tupperware Brands (TUP)",
    shortName: "Tupperware", market: "큐레이션 데모 · 미국 SEC EDGAR",
    subtitle: "FY2022 10-K(접수 2023-10-13) · DebtCurrent vs 신용한도(약정/비약정 분리) · USD 백만 달러 · going-concern 발행사",
    fields: [
      {id: "tup-asof", label: "공시 조회 기준일", default: "2023-10-16"},
      {id: "tup-tau", label: "판정 기준(τ)", default: "0.0", size: 6},
    ],
    runLabel: "분석 실행",
  },
  common: {
    name: "새 발행사 분석 (공통 경로)",
    shortName: "새 발행사 분석", market: "큐레이션 없음 · 시장 선택",
    subtitle: "미국(SEC EDGAR)·한국(OpenDART) 중 시장을 고르고 티커를 입력하면, 큐레이션된 후보 목록 없이 신용시설 탐색부터 조사·판정까지 실제로 실행합니다. 완료되면 내 분석 이력에 자동 저장됩니다.",
    runLabel: "분석 실행",
  },
};

function buildIssuerTabs() {
  // /account처럼 이슈어탭 없이 analysis.js의 렌더 함수만 재사용하는
  // 페이지에서도 안전하게 로드될 수 있도록 방어한다.
  if (!$("issuer-tabs")) return;
  $("issuer-tabs").innerHTML = Object.entries(ISSUERS).map(([id, cfg]) => `
    <div class="issuer-tab" id="tab-${id}">
      <div class="name">${escapeHtml(cfg.shortName)}</div>
      <div class="desc">${escapeHtml(cfg.market)}</div>
    </div>
  `).join("");
  for (const id of Object.keys(ISSUERS)) {
    $(`tab-${id}`).addEventListener("click", () => switchIssuer(id));
  }
}

// ---- RRX ----
function buildRrxBasisItems(s) {
  const items = [];
  const baseUrl = edgarDocumentUrl(s.cik, s.filing_accession, s.filing_primary_document);
  items.push({label: "D (12개월 내 상환 의무)", value: s.d_value, period_end: s.cash_period_end, filed_at: s.filing_filed_at, accession: s.filing_accession, url: baseUrl});
  items.push({label: "현금성 자산", value: s.cash_value, period_end: s.cash_period_end, filed_at: s.filing_filed_at, accession: s.filing_accession, url: baseUrl});
  const resolved = resolvedWithBranchGroups(s);
  const sources = s.resolved_resource_sources || {};
  const labels = {revolving_facility_availability: "리볼빙 가용액 (2025 Revolving Facility)", term_facility_availability: "Term Facility 가용액"};
  for (const name of Object.keys(resolved)) {
    const src = sources[name] || {};
    items.push({
      label: (labels[name] || name) + branchGroupNote(s, name), value: resolved[name], period_end: src.period_end, filed_at: src.as_of,
      accession: src.accession, url: edgarDocumentUrl(s.cik, src.accession, src.primary_document),
    });
  }
  return items;
}

function buildRrxMemoPayload(s, replay) {
  const notes = [];
  if (s.falsification_status && s.falsification_status !== "not_run") {
    notes.push(`후속 공시 재검토 결과: ${FALSIFY_STATUS_LABEL[s.falsification_status] || s.falsification_status}`);
  }
  const memo = {
    title: "Regal Rexnord (RRX) 신용 메모",
    subtitle: "SEC EDGAR FY2025 10-K · 12개월 내 상환 의무 vs 리볼빙·Term Facility 가용액",
    as_of: s.as_of,
    final_verdict: s.final_verdict,
    tau: parseFloat($("field-rrx-tau").value) || 0,
    currency: "USD", unit: "백만 달러",
    g_min: s.final_g_min_unbounded ? null : s.final_g_min,
    g_min_label: s.final_g_min_unbounded ? "하한 미확정" : null,
    g_max: s.final_g_max_unbounded ? null : s.final_g_max,
    g_max_label: s.final_g_max_unbounded ? "상한 미확정" : null,
    basis_items: buildRrxBasisItems(s),
    notes,
    process_summary: {
      tool_calls: s.tool_calls_used, llm_calls: s.llm_calls_used, cost_usd: s.cost_usd_used,
      candidates_investigated: (s.investigated_names || []).length,
      candidates_total: (s.credit_facility_candidates || []).length,
    },
    // 2026-12-14 — 공통 경로(analysis-common.js)와 같은 두 섹션을 RRX
    // 경로에도 보낸다. 지금까지 반증 탐색 결과와 미조사 항목이 PDF에
    // 전혀 들어가지 않았다.
    verification: buildVerificationMemo(s),
    investigation_scope: buildInvestigationScopeMemo(s),
  };
  if (replay) {
    const a = replay.after;
    memo.notes.push(
      `8-K 재생(2025-11-25 신용계약, 보너스 시연): 접수 전(10-Q) 가용액 ${fmtNum(replay.before.available_amount)}백만 달러 -> ` +
      `접수 후(8-K) ${a.available_amount === null ? "미확인(약정액 " + fmtNum(a.committed_amount) + "만 공시)" : fmtNum(a.available_amount)}`
    );
    memo.evidence_only = {
      label: "공시 근거만 적용한 결과(접수 후, 가정 없음)",
      g_min: a.g_min_unbounded ? null : a.g_min,
      g_min_label: a.g_min_unbounded ? "하한 미확정" : null,
      g_max: a.g_max_unbounded ? null : a.g_max,
      g_max_label: a.g_max_unbounded ? "상한 미확정" : null,
      verdict: a.verdict,
    };
    if (a.scenario) {
      memo.scenario = {
        label: "⚠ 가정 시나리오 — 검증된 사실 아님",
        assumption: a.scenario.assumption,
        available_amount_assumed: a.scenario.available_amount_assumed,
        g_max: a.scenario.g_max_unbounded ? null : a.scenario.g_max,
        g_max_label: a.scenario.g_max_unbounded ? "상한 미확정" : null,
        verdict: a.scenario.verdict,
      };
    }
  }
  return memo;
}

function renderRrxReplay(r) {
  const b = r.before, a = r.after;
  const evidenceOnlyBox = {
    label: `접수 후(${a.form} ${a.filed_at}, 공시 근거만)`,
    value: `가용액 ${a.available_amount === null ? "미확인" : fmtNum(a.available_amount)} · 부족액 상한 ${fmtBound(a.g_max, a.g_max_unbounded ? "상한 미확정" : null)} · ${verdictBadge(a.verdict)}`,
  };
  const boxes = [
    {label: `접수 전(${b.form} ${b.filed_at})`, value: `가용액 ${fmtNum(b.available_amount)} · 부족액 상한 ${fmtBound(b.g_max, b.g_max_unbounded ? "상한 미확정" : null)} · ${verdictBadge(b.verdict)}`},
    evidenceOnlyBox,
  ];
  if (a.scenario) {
    boxes.push({
      label: `접수 후(가정 적용 시)`,
      value: `가용액(가정) ${fmtNum(a.scenario.available_amount_assumed)} · 부족액 상한 ${fmtBound(a.scenario.g_max, a.scenario.g_max_unbounded ? "상한 미확정" : null)} · ${verdictBadge(a.scenario.verdict)}`,
    });
  }
  let html = renderScenarioCard({
    kind: "assumption",
    flagText: "보너스 시연 — 8-K 재생(가운데 칸은 공시 근거만, 마지막 칸은 가정 적용 — 둘을 섞지 않음)",
    condition: `재생 대상 8-K: <strong>${escapeHtml(a.accession)}</strong>(접수 ${escapeHtml(a.filed_at)}). D·현금은 ${escapeHtml(r.fixed_inputs.accession)}(접수 ${escapeHtml(r.fixed_inputs.as_of)}) 값으로 고정 — D=${fmtNum(r.fixed_inputs.d_value)}, 현금=${fmtNum(r.fixed_inputs.cash_value)}.<br/>접수 후 원문은 약정 한도만 공시하고 가용(미인출) 여부는 밝히지 않습니다 — 그래서 "공시 근거만" 칸은 가용액을 정직하게 미확인(미결)으로 남기고, "가정 적용 시" 칸만 약정액 전액이 가용하다고 <strong>가정</strong>했을 때의 결과를 별도로 보여줍니다.`,
    boxes,
  });
  if (r.other_filings_in_between && r.other_filings_in_between.length) {
    html += `<div class="muted" style="font-size:12.5px; margin-top:6px;">같은 기간 다른 공시: ${r.other_filings_in_between.map(f => `${escapeHtml(f.form)} ${escapeHtml(f.filed_at)}`).join(", ")}</div>`;
  }
  return html;
}

function renderRrxResult() {
  const st = issuerState.rrx;
  const s = st.result;
  if (!s) return;
  const stepsHtml = renderSteps(s.trace);
  $("result-panel").innerHTML = `
    <div class="panel">
      ${headlineBlock({
        verdict: s.final_verdict, gMin: s.final_g_min, gMinLabel: s.final_g_min_unbounded ? "하한 미확정" : null,
        gMax: s.final_g_max, gMaxLabel: s.final_g_max_unbounded ? "상한 미확정" : null,
        currency: "USD", unit: "백만 달러", asOf: s.as_of, tau: s.tau, terminalReason: s.terminal_reason,
      })}
      ${renderBasisTable(buildRrxBasisItems(s))}
      <div class="btn-row"><button id="rrx-pdf-btn" class="ghost">판정 메모 PDF 다운로드</button></div>
      <div id="rrx-replay-slot">${st.replay ? renderRrxReplay(st.replay) : ""}</div>
      <div class="secondary-action">
        <div class="hint">보너스 시연 — 2025-11-25 신용계약 8-K를 재생해, 그 접수 전/후로 가용액이 어떻게 바뀌는지 비교합니다(완료된 분석에 이어서 실행, 실제 판정과는 별개).</div>
        <button id="rrx-replay-btn" class="secondary">8-K 재생 실행</button>
        <div id="rrx-replay-state-box"></div>
      </div>
      ${stepsHtml ? `<div class="result-secondary">${stepsHtml}</div>` : ""}
      ${renderTrace(s.trace)}
      ${renderSaveToHistoryRow("rrx")}
    </div>
  `;
  wireSaveToHistoryButton("rrx");
  $("rrx-pdf-btn").addEventListener("click", async () => {
    try {
      await downloadMemo(buildRrxMemoPayload(s, st.replay), {company: "Regal Rexnord", ticker: "RRX", asOf: s.as_of});
    } catch (e) { alert("PDF 생성 실패: " + e.message); }
  });
  $("rrx-replay-btn").addEventListener("click", async () => {
    const btn = $("rrx-replay-btn");
    btn.disabled = true;
    setLoading("rrx-replay-state-box", "8-K 재생 실행 중...");
    try {
      const r = await apiPost(`/api/cases/${st.caseId}/replay-8k`, undefined);
      st.replay = r;
      clearBox("rrx-replay-state-box");
      renderRrxResult();
    } catch (e) {
      setError("rrx-replay-state-box", e.message);
    } finally {
      btn.disabled = false;
    }
  });
}

async function runRrx() {
  const st = issuerState.rrx;
  st.replay = null;
  setLoading("run-state-box", "공시 조회 중...");
  const asOf = $("field-rrx-asof").value, tau = parseFloat($("field-rrx-tau").value);
  const start = await apiPost("/api/cases", {ticker: "RRX", as_of: asOf, tau: tau});
  st.caseId = start.case_id;
  // HITL — 사용자가 실제로 승인할 때까지 멈춘다(여기까지 LLM 호출 0회).
  const ok = await awaitScopeApproval("run-state-box", start.interrupt);
  if (!ok) {
    await apiPost(`/api/cases/${st.caseId}/approve`, {approved: false});
    $("run-state-box").innerHTML = `<div class="error-box">분석 범위가 승인되지 않아 실행하지 않았습니다(비용 0).</div>`;
    return;
  }
  setLoading("run-state-box", "승인됨 — 실제 조사·판정 중...");
  const approved = await apiPost(`/api/cases/${st.caseId}/approve`, {approved: true});
  st.result = approved.state;
  clearBox("run-state-box");
  renderRrxResult();
}

// ---- 국도화학 ----
function buildKrBasisItems(r) {
  const items = [
    {label: "D (유동성장기부채)", value: r.d_value, period_end: r.period_end, filed_at: r.rcept_dt, accession: r.rcept_no, url: dartDocumentUrl(r.rcept_no)},
    {label: "현금및현금성자산", value: r.cash_value, period_end: r.period_end, filed_at: r.rcept_dt, accession: r.rcept_no, url: dartDocumentUrl(r.rcept_no)},
  ];
  if (r.facility_available_amount !== null && r.facility_available_amount !== undefined) {
    items.push({label: "신용한도 미사용액 (원화대출한도)", value: r.facility_available_amount, period_end: r.period_end, filed_at: r.rcept_dt, accession: r.rcept_no, url: dartDocumentUrl(r.rcept_no)});
  }
  return items;
}

function buildKrMemoPayload(r) {
  const notes = [`종료 사유: ${terminalReasonText(r.terminal_reason)}`];
  const rf = r.roll_forward_verification;
  if (rf) {
    const rfLabel = ROLLFORWARD_CLASS_LABEL[rf.classification] || rf.classification;
    let rfNote = `부채 증감 검증: ${rfLabel} — 비교 범위 ${rf.debt_scope || "장기차입금 합계(유동성 대체분 포함, 사채 제외)"}`;
    if (rf.epsilon !== null && rf.epsilon !== undefined) {
      const withinTolerance = rf.pct_of_beginning <= ROLLFORWARD_MATERIALITY_PCT;
      rfNote += ` (잔차 ε=${fmtNum(rf.epsilon)}, 기초 대비 ${(rf.pct_of_beginning * 100).toFixed(2)}%, 허용 기준 ${(ROLLFORWARD_MATERIALITY_PCT * 100).toFixed(0)}% 이하=일치 → ${withinTolerance ? "기준 이내" : "기준 초과"})`;
    }
    notes.push(rfNote);
  }
  const payload = {
    title: memoTitle({company: r.corp_name, ticker: "007690"}),
    subtitle: `OpenDART ${r.report_nm} · 유동성장기부채 vs 원화대출한도 미사용액`,
    as_of: String(r.as_of || ""),
    final_verdict: r.final_verdict,
    tau: parseFloat($("field-kr-tau").value) || 0,
    currency: r.currency, unit: r.unit,
    g_min: r.final_g_min_unbounded ? null : r.final_g_min,
    g_min_label: r.final_g_min_unbounded ? "하한 미확정" : null,
    g_max: r.final_g_max_unbounded ? null : r.final_g_max,
    g_max_label: r.final_g_max_unbounded ? "상한 미확정" : null,
    basis_items: buildKrBasisItems(r),
    notes,
    // 2026-12-13 — 기존엔 범용 notes에 섞여 있던 범위 설명을 전용 필드로
    // (사용자 요청: 메모 내용 보강). r.scope_note는 case_pipeline_kr.py의
    // CaseResultKR.scope_note(기본값 있음, 항상 존재)를 그대로 전달.
    scope_note: r.scope_note || null,
    process_summary: {cost_usd: r.cost_usd},
    // 2026-12-14 — 공통 경로와 같은 두 섹션(검증 결과 / 조사 범위).
    verification: buildVerificationMemo(r),
    investigation_scope: buildInvestigationScopeMemo(r),
  };
  if (r.short_term_included_scenario) {
    const s = r.short_term_included_scenario;
    payload.scenario = {
      label: `단기차입금 ${fmtNum(s.short_term_borrowings_value)}${r.unit}을 상환 의무(D)에 포함할 경우 (병행 시나리오 — 방법론 변경 아님)`,
      assumption: s.assumption,
      available_amount_assumed: s.short_term_borrowings_value,
      g_max: s.g_max_unbounded ? null : s.g_max,
      g_max_label: s.g_max_unbounded ? "상한 미확정" : null,
      verdict: s.verdict,
    };
  }
  if (r.guarantee_scenario && r.guarantee_scenario.included_scenario) {
    const g = r.guarantee_scenario.included_scenario;
    payload.guarantee_scenario = {
      label: `지급보증을 상환 의무(D)에 포함할 경우(병행 시나리오 — 방법론 변경 아님, 적용 조건 아래 참고)`,
      assumption: g.assumption,
      g_max: g.g_max_unbounded ? null : g.g_max,
      g_max_label: g.g_max_unbounded ? "상한 미확정" : null,
      verdict: g.verdict,
    };
    notes.push(`지급보증 기본 판정(미반영) 근거: ${GUARANTEE_STATUS_SUMMARY(r.guarantee_scenario)}`);
  }
  return payload;
}

function GUARANTEE_STATUS_SUMMARY(g) {
  const parts = [];
  if (g.krw_excluded_total) parts.push(`KRW 완전연결 미반영 ${fmtNum(g.krw_excluded_total)}${g.unit}`);
  if (g.krw_unconfirmed_total) parts.push(`KRW 미확인 ${fmtNum(g.krw_unconfirmed_total)}${g.unit}`);
  for (const [cur, amt] of Object.entries(g.fx_totals_by_currency || {})) parts.push(`${cur} ${fmtNum(amt)}(환산 없음)`);
  if (g.trigger_condition_confirmed) parts.push("발동조건: 피보증인의 청구가 있을 경우(조건부)");
  return parts.join(" · ") || "해당 없음";
}

function renderGuaranteeCard(r, g) {
  const rows = g.rows.map(row => `
    <tr>
      <td>${escapeHtml(row.debtor)}</td>
      <td>${escapeHtml(row.guarantee_type)}</td>
      <td class="num">${row.currency === "KRW" ? fmtNum(row.amount) : `${escapeHtml(row.currency)} ${fmtNum(row.amount)}`}</td>
      <td>${escapeHtml(row.creditor)}</td>
      <td class="num">${row.ownership_pct === null ? "미확인" : row.ownership_pct + "%"}</td>
      <td>${escapeHtml(row.status_label || row.status)}</td>
    </tr>`).join("");
  const tableHtml = `
    <div class="table-wrap">
      <table class="basis">
        <thead><tr><th>피보증인(종속기업)</th><th>보증 내용</th><th>보증금액</th><th>채권자</th><th>지분율</th><th>판정</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;
  const conditionHtml = `지급보증은 단기차입금과 다른 항목입니다 — 기본 판정(D)에는 반영하지 않습니다.
    사유: 피보증 종속기업이 과반 지분으로 완전연결 대상이면 그 차입은 이미 연결재무상태표에 반영돼 있어
    추가로 더하면 중복 가산이 됩니다(지분율을 확인하지 못한 행은 '지급보증 확인 · D 반영 여부 미확인'으로
    유보). 발동조건: ${g.trigger_condition_confirmed ? "원문에 '피보증인의 청구가 있을 경우' 지급하는 조건부 의무로 명시됨." : "원문에서 조건부 문구를 확인하지 못함."}`;
  let scenarioHtml = "";
  if (g.included_scenario) {
    const s = g.included_scenario;
    scenarioHtml = renderScenarioCard({
      kind: "altscope",
      flagText: "지급보증 포함 시 (병행 계산 — 방법론 변경 아님, 적용 조건 있음)",
      condition: s.assumption,
      beforeLabel: "기본 판정(지급보증 미반영)", before: `상환 의무 ${fmtNum(r.d_value)} · 부족액 상한 ${fmtBound(r.final_g_max, r.final_g_max_unbounded ? "상한 미확정" : null)} · ${verdictBadge(r.final_verdict)}`,
      afterLabel: "지급보증 포함 시", after: `상환 의무 ${fmtNum(s.d_value_with_guarantee)} · 부족액 상한 ${fmtBound(s.g_max, s.g_max_unbounded ? "상한 미확정" : null)} · ${verdictBadge(s.verdict)}`,
    });
  }
  const fxLines = Object.entries(g.fx_totals_by_currency || {}).map(([cur, amt]) => `${escapeHtml(cur)} ${fmtNum(amt)}`).join(", ");
  return `
    <div class="steps">
      <div class="section-heading">지급보증 검토</div>
      ${tableHtml}
      <div class="scope-note">${conditionHtml}</div>
      ${fxLines ? `<div class="scope-note">외화 보증은 환산하지 않고 통화별로 기록: ${fxLines}</div>` : ""}
      ${scenarioHtml}
    </div>
  `;
}

function renderKrResult(r) {
  issuerState.kr.result = r;
  let scenarioHtml = "";
  if (r.short_term_included_scenario) {
    const s = r.short_term_included_scenario;
    scenarioHtml = renderScenarioCard({
      kind: "altscope",
      flagText: "단기차입금 포함 시 (실제 공시된 수치 — 병행 계산, 방법론 변경 아님)",
      condition: `${escapeHtml(s.assumption)} (기준일 ${escapeHtml(s.period_end)}, 접수 ${escapeHtml(s.rcept_no)})`,
      beforeLabel: "기본 범위(단기차입금 제외)", before: `상환 의무 ${fmtNum(r.d_value)} · 부족액 상한 ${fmtBound(r.final_g_max, r.final_g_max_unbounded ? "상한 미확정" : null)} · ${verdictBadge(r.final_verdict)}`,
      afterLabel: "단기차입금 포함 시", after: `상환 의무 ${fmtNum(s.d_value_with_short_term)} · 부족액 상한 ${fmtBound(s.g_max, s.g_max_unbounded ? "상한 미확정" : null)} · ${verdictBadge(s.verdict)}`,
    });
  }
  const guaranteeHtml = r.guarantee_scenario ? renderGuaranteeCard(r, r.guarantee_scenario) : "";
  const stepsHtml = renderSteps(r.trace);
  $("result-panel").innerHTML = `
    <div class="panel">
      ${headlineBlock({
        verdict: r.final_verdict, gMin: r.final_g_min, gMinLabel: r.final_g_min_unbounded ? "하한 미확정" : null,
        gMax: r.final_g_max, gMaxLabel: r.final_g_max_unbounded ? "상한 미확정" : null,
        currency: r.currency, unit: r.unit, asOf: r.as_of, tau: r.tau, terminalReason: r.terminal_reason,
      })}
      ${r.scope_note ? `<div class="scope-note">${escapeHtml(r.scope_note)}</div>` : ""}
      ${renderBasisTable(buildKrBasisItems(r))}
      <div class="btn-row"><button id="kr-pdf-btn" class="ghost">판정 메모 PDF 다운로드</button></div>
      ${renderRollForwardStatus(r)}
      ${scenarioHtml}
      ${guaranteeHtml}
      ${stepsHtml ? `<div class="result-secondary">${stepsHtml}</div>` : ""}
      ${renderTrace(r.trace)}
      ${renderSaveToHistoryRow("kr")}
    </div>
  `;
  wireSaveToHistoryButton("kr");
  $("kr-pdf-btn").addEventListener("click", async () => {
    try {
      await downloadMemo(buildKrMemoPayload(r), {company: "국도화학", ticker: "007690", asOf: r.as_of});
    } catch (e) { alert("PDF 생성 실패: " + e.message); }
  });
}

async function runKr() {
  setLoading("run-state-box", "실행 중 (실제 OpenDART 호출)...");
  const body = {
    stock_code: $("field-kr-code").value, bsns_year: $("field-kr-year").value,
    as_of: $("field-kr-asof").value, tau: parseFloat($("field-kr-tau").value),
  };
  const r = await apiPost("/api/cases/kr/run", body);
  clearBox("run-state-box");
  renderKrResult(r);
}

// ---- Tupperware ----
function buildTupBasisItems(r) {
  const edgarUrl = edgarDocumentUrl("0001008654", r.filing_accession, "tup-20221231.htm");
  return [
    {label: "D (DebtCurrent)", value: r.d_value, period_end: r.period_end, filed_at: "2023-10-13", accession: r.filing_accession, url: edgarUrl},
    {label: "현금및현금성자산", value: r.cash_value, period_end: r.period_end, filed_at: "2023-10-13", accession: r.filing_accession, url: edgarUrl},
    {label: "신용한도 가용액(비약정분만 — 약정은 코베넌트 위반으로 인출 불가)", value: r.credit_line_available_evidenced, period_end: r.period_end, filed_at: "2023-10-13", accession: r.filing_accession, url: edgarUrl},
  ];
}

function buildTupMemoPayload(r, f) {
  const notes = [`종료 사유: ${terminalReasonText(r.terminal_reason)}`];
  // 2026-12-13 — 범위 설명을 전용 scope_note로 분리(사용자 요청: 메모
  // 내용 보강, 범위 설명과 그 외 잡다한 사항을 섞지 않음).
  const scopeNote = "미사용 신용한도 중 약정(Credit Agreement)분은 원문이 코베넌트 위반으로 인출 불가를 명시해 제외 — 비약정분만 가용자원으로 반영.";
  const rf = r.roll_forward_verification;
  if (rf) {
    const rfLabel = ROLLFORWARD_CLASS_LABEL[rf.classification] || rf.classification;
    let rfNote = `부채 증감 검증: ${rfLabel} — 비교 범위 ${rf.debt_scope || "장기부채 합계(유동성 대체분 포함)"}`;
    if (rf.epsilon !== null && rf.epsilon !== undefined) {
      const withinTolerance = rf.pct_of_beginning <= ROLLFORWARD_MATERIALITY_PCT;
      rfNote += ` (잔차 ε=${fmtNum(rf.epsilon)}, 기초 대비 ${(rf.pct_of_beginning * 100).toFixed(2)}%, 허용 기준 ${(ROLLFORWARD_MATERIALITY_PCT * 100).toFixed(0)}% 이하=일치 → ${withinTolerance ? "기준 이내" : "기준 초과"})`;
    }
    notes.push(rfNote);
  }
  const payload = {
    title: "Tupperware Brands (TUP) 신용 메모",
    subtitle: "SEC EDGAR FY2022 10-K · DebtCurrent vs 신용한도(약정/비약정 분리)",
    as_of: String(r.as_of || ""),
    final_verdict: r.verdict,
    tau: parseFloat($("field-tup-tau").value) || 0,
    currency: "USD", unit: "백만 달러",
    g_min: r.g_min_unbounded ? null : r.g_min,
    g_min_label: r.g_min_unbounded ? "하한 미확정" : null,
    g_max: r.g_max_unbounded ? null : r.g_max,
    g_max_label: r.g_max_unbounded ? "상한 미확정" : null,
    basis_items: buildTupBasisItems(r),
    notes,
    scope_note: scopeNote,
    process_summary: {cost_usd: r.cost_usd},
    // 2026-12-14 — 공통 경로와 같은 두 섹션(검증 결과 / 조사 범위).
    verification: buildVerificationMemo(r),
    investigation_scope: buildInvestigationScopeMemo(r),
  };
  if (f && f.subsequent_filing_accession) {
    const followupUrl = edgarDocumentUrl("0001008654", f.subsequent_filing_accession, f.subsequent_filing_primary_document);
    const investigateStep = (f.trace || []).find(t => t.stage === "investigate");
    payload.followup = {
      heading: "후속 공시 재검토",
      summary: `재검토 전/후 부족액 상한 ${fmtNum(r.g_max)} → ${fmtNum(f.g_max)}, 판정 ${VERDICT_LABEL[r.verdict] || r.verdict} → ${VERDICT_LABEL[f.verdict] || f.verdict} (${FALSIFY_STATUS_LABEL[f.falsification_status] || f.falsification_status})`
        + (investigateStep ? ` — ${investigateStep.description}` : ""),
      basis_items: [
        {label: "D (DebtCurrent, 후속 10-Q)", value: f.d_value, period_end: f.subsequent_period_end, filed_at: f.subsequent_filing_filed_at, accession: f.subsequent_filing_accession, url: followupUrl},
        {label: "현금및현금성자산 (후속 10-Q)", value: f.cash_value, period_end: f.subsequent_period_end, filed_at: f.subsequent_filing_filed_at, accession: f.subsequent_filing_accession, url: followupUrl},
        {label: "신용한도 가용액(후속 10-Q, 구성은 위 요약 참고)", value: f.credit_line_available_evidenced, period_end: f.subsequent_period_end, filed_at: f.subsequent_filing_filed_at, accession: f.subsequent_filing_accession, url: followupUrl},
      ],
    };
  }
  return payload;
}

function renderTupResult() {
  const st = issuerState.tup;
  const r = st.result, f = st.falsify;
  if (!r) return;
  let followupHtml = "";
  if (f && f.subsequent_filing_accession) {
    const investigateStep = (f.trace || []).find(t => t.stage === "investigate");
    followupHtml = renderScenarioCard({
      kind: "followup",
      flagText: "후속 공시 재검토 완료 — 실제로 접수된 공시로 재확인한 사실",
      condition: investigateStep ? escapeHtml(investigateStep.description) : `후속 ${escapeHtml(f.subsequent_filing_filed_at)} 접수 공시(기준일 ${escapeHtml(f.subsequent_period_end)})로 재확인.`,
      beforeLabel: "재검토 전", before: `부족액 상한 ${fmtNum(r.g_max)} · ${verdictBadge(r.verdict)}`,
      afterLabel: "재검토 후", after: `부족액 상한 ${fmtNum(f.g_max)} · ${verdictBadge(f.verdict)}`,
    });
  } else if (f && !f.subsequent_filing_accession) {
    followupHtml = `<div class="scope-note">후속 공시 없음 — 공시 조회 기준일 이전에 접수된 후속 10-Q가 없어 판정을 그대로 유지합니다.</div>`;
  }
  const combinedTrace = f ? (r.trace || []).concat(f.trace || []) : r.trace;
  const stepsHtml = renderSteps(combinedTrace);
  $("result-panel").innerHTML = `
    <div class="panel">
      ${headlineBlock({
        verdict: r.verdict, gMin: r.g_min, gMinLabel: r.g_min_unbounded ? "하한 미확정" : null,
        gMax: r.g_max, gMaxLabel: r.g_max_unbounded ? "상한 미확정" : null,
        currency: "USD", unit: "백만 달러", asOf: r.as_of, tau: r.tau, terminalReason: r.terminal_reason,
      })}
      ${renderBasisTable(buildTupBasisItems(r))}
      <div class="btn-row"><button id="tup-pdf-btn" class="ghost">판정 메모 PDF 다운로드</button></div>
      ${renderRollForwardStatus(r)}
      <div id="tup-followup-slot">${followupHtml}</div>
      <div class="secondary-action">
        <div class="hint">최초 분석 이후 접수된 후속 공시를 조회해, 그 공시에 비춰도 판정이 그대로 유지되는지 재검토합니다.</div>
        <div class="field-row">
          <div class="field"><label>재검토 기준일</label><input id="tup-falsify-asof" value="2026-12-05" size="10" /></div>
        </div>
        <button id="tup-falsify-btn" class="secondary">후속 공시 재검토 실행</button>
        <div id="tup-falsify-state-box"></div>
      </div>
      ${stepsHtml ? `<div class="result-secondary">${stepsHtml}</div>` : ""}
      ${renderTrace(combinedTrace)}
      ${renderSaveToHistoryRow("tup")}
    </div>
  `;
  wireSaveToHistoryButton("tup");
  $("tup-pdf-btn").addEventListener("click", async () => {
    try {
      await downloadMemo(buildTupMemoPayload(r, f), {company: "Tupperware Brands", ticker: "TUP", asOf: r.as_of});
    } catch (e) { alert("PDF 생성 실패: " + e.message); }
  });
  $("tup-falsify-btn").addEventListener("click", async () => {
    const btn = $("tup-falsify-btn");
    btn.disabled = true;
    setLoading("tup-falsify-state-box", "실행 중 (후속 공시 조회)...");
    try {
      const body = {as_of: $("tup-falsify-asof").value, tau: parseFloat($("field-tup-tau").value) || 0};
      const resp = await apiPost("/api/cases/tup/falsify", body);
      st.falsify = resp.falsify;
      clearBox("tup-falsify-state-box");
      renderTupResult();
    } catch (e) {
      setError("tup-falsify-state-box", e.message);
    } finally {
      btn.disabled = false;
    }
  });
}

async function runTup() {
  const st = issuerState.tup;
  st.falsify = null;
  setLoading("run-state-box", "실행 중 (실제 SEC EDGAR 조회)...");
  const body = {as_of: $("field-tup-asof").value, tau: parseFloat($("field-tup-tau").value)};
  st.result = await apiPost("/api/cases/tup/run", body);
  clearBox("run-state-box");
  renderTupResult();
}


async function runCommon() {
  const st = issuerState.common;
  setLoading("run-state-box", "공시 조회 중...");
  const ticker = $("field-common-ticker").value.trim().toUpperCase();
  const asOf = $("field-common-asof").value, tau = parseFloat($("field-common-tau").value);
  const market = MARKET_CONFIG[activeMarket].market;
  let start;
  try {
    // 준부채 점검은 D(상환 의무)를 바꾸는 범위 결정이라 기본 비활성이다 —
    // 사용자가 명시적으로 켠 경우에만 보내고, 승인 화면에도 그대로 표시된다.
    const includeQuasi = Boolean($("field-common-quasi") && $("field-common-quasi").checked);
    start = await apiPost("/api/cases", {ticker, as_of: asOf, tau, market, include_quasi_debt: includeQuasi});
  } catch (e) {
    if (e.status === 401) {
      window.location.href = `/login?next=${encodeURIComponent(`/analysis?ticker=${ticker}&market=${activeMarket}`)}`;
      return;
    }
    throw e;
  }
  st.caseId = start.case_id;
  // HITL — 위 RRX 경로와 동일하게 사용자의 승인을 실제로 기다린다.
  const ok = await awaitScopeApproval("run-state-box", start.interrupt);
  if (!ok) {
    await apiPost(`/api/cases/${st.caseId}/approve`, {approved: false});
    $("run-state-box").innerHTML = `<div class="error-box">분석 범위가 승인되지 않아 실행하지 않았습니다(비용 0).</div>`;
    return;
  }
  setLoading("run-state-box", "승인됨 — 신용시설 탐색·조사·판정 중(real EDGAR·Claude 호출, 수 분 소요 가능)...");
  const approved = await apiPost(`/api/cases/${st.caseId}/approve`, {approved: true});
  st.result = approved.state;
  st.runMetadata = {as_of: asOf, tau, generated_at: new Date().toISOString(), commit: appMeta.commit, source: "fresh_run"};
  st.savedToHistory = Boolean(approved.saved_to_history);
  clearBox("run-state-box");
  renderCommonResult(issuerState.common);
}

const RUNNERS = {rrx: runRrx, kr: runKr, tup: runTup, common: runCommon};

// 실행 중 중복 클릭으로 같은 분석이 다시 시작되지 않도록 버튼 자체를
// 막는다(이미 있던 btn.disabled 패턴을 runCurrent 레벨에서도 보강).
let _runInFlight = false;
async function runCurrent() {
  if (_runInFlight) return;
  _runInFlight = true;
  const btn = $("run-btn");
  // 로그인하지 않은 상태에서 공통 경로를 누르면, 실행을 시도해 401을 받은
  // 뒤 돌려보내는 대신 **누른 즉시** 로그인으로 보낸다 — 기다렸다가 튕기는
  // 것보다 낫고, "로그인 필요"를 본문에 경고로 적어 둘 이유도 없어진다.
  if (activeIssuer === "common" && window.brinkSignedIn === false) {
    const tk = ($("field-common-ticker") && $("field-common-ticker").value.trim().toUpperCase()) || "";
    const q = tk ? `/analysis?ticker=${encodeURIComponent(tk)}&market=${activeMarket}` : "/analysis";
    window.location.href = `/login?next=${encodeURIComponent(q)}`;
    return;
  }
  btn.disabled = true;
  $("result-panel").innerHTML = "";
  try {
    await RUNNERS[activeIssuer]();
  } catch (e) {
    setError("run-state-box", e.message);
  } finally {
    btn.disabled = false;
    _runInFlight = false;
  }
}

// rrx/kr/tup 결과 화면의 renderSaveToHistoryRow("rrx"|"kr"|"tup") 호출은
// analysis-common.js가 내보낸 renderSaveToHistoryRow(st)(상태 객체를
// 받음)로 그대로 흘러간다 — 문자열을 넘기면 st.result가 undefined라
// 항상 ""를 반환해 아무것도 안 그린다(의도된 동작: 이 세 탭은 로그인
// 없이도 실행되므로 "내 분석에 저장됨" 안내 자체가 해당 없음).
// 2026-12-14 — 여기 있던 동명 함수(문자열 tabId를 받는 버전)를 삭제했다.
// 전역 스코프에서 나중에 로드되는 쪽이 이긴다는 사실 때문에, 그 함수가
// analysis-common.js의 진짜 구현(공통 탭 결과에 실제로 저장 안내를
// 그려야 하는 쪽)을 덮어써 항상 ""만 반환하게 만들고 있었다 — common
// 탭이 탭 버튼 숨김으로 도달 불가능한 동안은 겉으로 드러나지 않았는데,
// 이제 그 탭을 다시 노출하므로 고쳐야 했다.

// =====================================================================
// 저장 결과 보기 / 샘플 메모 보기 / 새로 분석 프리필 — /cases, /home의
// 딥링크(?view=/?sample=/?tab=/?ticker=)를 받아 처리한다.
// =====================================================================


// ?view=/?sample= 로 들어오면 입력 폼을 접어 둔다. 결론을 보러 온 사람에게
// 가장 큰 화면 영역을 "새 분석 입력창"이 차지하고 있을 이유가 없다.
// 토글을 누르면 폼이 펼쳐지고 버튼은 사라진다(되돌릴 일이 없는 동작).
function collapseRunPanel() {
  const panel = $("run-panel"), btn = $("run-panel-toggle");
  if (!panel || !btn) return;
  panel.style.display = "none";
  // inline-flex라야 아이콘과 글자가 세로 중앙으로 맞는다(block이면
  // SVG가 베이스라인에 걸려 내려앉는다).
  btn.style.display = "inline-flex";
  btn.addEventListener("click", () => {
    panel.style.display = "";
    btn.style.display = "none";
    panel.scrollIntoView({behavior: "smooth", block: "start"});
  }, {once: true});
}

async function viewSavedResult(ticker) {
  activeIssuer = "common";
  activeMarket = /^\d+$/.test(ticker) ? "kr" : "us";
  for (const tabId of Object.keys(ISSUERS)) $(`tab-${tabId}`).classList.toggle("active", tabId === "common");
  renderRunPanel();
  $("field-common-ticker").value = ticker;
  setLoading("run-state-box", "저장된 결과 불러오는 중(재호출 없음)...");
  try {
    const resp = await fetch(`/api/cases/catalog/${encodeURIComponent(ticker)}/saved-result`);
    if (!resp.ok) { const t = await resp.json().catch(() => ({})); throw new Error(t.detail || `HTTP ${resp.status}`); }
    const data = await resp.json();
    issuerState.common.result = data.state;
    // 2026-12-14 — API가 돌려주는 company를 버리지 않는다(PDF 제목·파일명이
    // 종목코드만 보이던 원인).
    issuerState.common.company = data.company || "";
    issuerState.common.runMetadata = (data.run_metadata && Object.keys(data.run_metadata).length) ? data.run_metadata : null;
    issuerState.common.savedToHistory = false;
    clearBox("run-state-box");
    renderCommonResult(issuerState.common);
    // "다시 호출하지 않고 불러왔습니다" 배너는 제거했다(2026-12-15).
    // 바로 아래 renderProvenance가 "실행 출처: 저장된 전체 분석 결과 /
    // 52개사 코호트 배치 실행 / 홈페이지 샘플 재현"처럼 **어디서 온
    // 결과인지를 더 정확히** 말하고 조회 기준일·실행 시각까지 보여준다.
    // 재호출 여부는 개발 쪽 관심사이지 심사역이 알아야 할 정보가 아니다.
  } catch (e) {
    setError("run-state-box", e.message);
  }
  collapseRunPanel();
  window.scrollTo({top: 0, behavior: "auto"});
}

async function viewLandingSample(ticker) {
  activeIssuer = "common";
  activeMarket = /^\d+$/.test(ticker) ? "kr" : "us";
  for (const tabId of Object.keys(ISSUERS)) $(`tab-${tabId}`).classList.toggle("active", tabId === "common");
  renderRunPanel();
  $("field-common-ticker").value = ticker;
  setLoading("run-state-box", "샘플 메모 불러오는 중(재호출 없음)...");
  try {
    const resp = await fetch(`/api/landing/sample-memo/${encodeURIComponent(ticker)}`);
    if (!resp.ok) { const t = await resp.json().catch(() => ({})); throw new Error(t.detail || `HTTP ${resp.status}`); }
    const data = await resp.json();
    issuerState.common.result = data.state;
    // 2026-12-14 — API가 돌려주는 company를 버리지 않는다(PDF 제목·파일명이
    // 종목코드만 보이던 원인).
    issuerState.common.company = data.company || "";
    issuerState.common.runMetadata = (data.run_metadata && Object.keys(data.run_metadata).length) ? data.run_metadata : null;
    issuerState.common.savedToHistory = false;
    clearBox("run-state-box");
    renderCommonResult(issuerState.common);
    // "다시 호출하지 않고 불러왔습니다" 배너는 제거했다(2026-12-15).
    // 바로 아래 renderProvenance가 "실행 출처: 저장된 전체 분석 결과 /
    // 52개사 코호트 배치 실행 / 홈페이지 샘플 재현"처럼 **어디서 온
    // 결과인지를 더 정확히** 말하고 조회 기준일·실행 시각까지 보여준다.
    // 재호출 여부는 개발 쪽 관심사이지 심사역이 알아야 할 정보가 아니다.
  } catch (e) {
    setError("run-state-box", e.message);
  }
  collapseRunPanel();
  window.scrollTo({top: 0, behavior: "auto"});
}

// /analysis 페이지 전용 부트스트래핑 — issuer-tabs/run-btn이 있는
// 페이지(=/analysis)에서만 실행된다. /account처럼 렌더 함수만 재사용하는
// 페이지는 이 블록을 타지 않고 각자의 스크립트에서 직접 호출한다.
buildIssuerTabs();
if ($("issuer-tabs") && $("run-btn")) {
  const _homeLinkParams = new URLSearchParams(location.search);
  const _homeLinkView = _homeLinkParams.get("view");
  const _homeLinkSample = _homeLinkParams.get("sample");
  const _homeLinkTab = _homeLinkParams.get("tab");
  const _homeLinkTicker = _homeLinkParams.get("ticker");
  const _homeLinkMarket = _homeLinkParams.get("market");
  if (_homeLinkSample) {
    viewLandingSample(_homeLinkSample.toUpperCase());
  } else if (_homeLinkView) {
    viewSavedResult(_homeLinkView.toUpperCase());
  } else if (_homeLinkTicker) {
    // cases.js의 "새로 분석" 버튼 등이 쓰는 딥링크 — "새 발행사 분석" 탭을
    // 열고 시장·티커를 미리 채워 넣는다(실행은 사용자가 직접 버튼을 눌러야
    // 함, 자동 실행 안 함).
    activeMarket = (_homeLinkMarket === "kr-dart" || _homeLinkMarket === "kr" || /^\d+$/.test(_homeLinkTicker)) ? "kr" : "us";
    switchIssuer("common");
    $("field-common-ticker").value = _homeLinkTicker.toUpperCase();
  } else if (_homeLinkTab && ISSUERS[_homeLinkTab]) {
    switchIssuer(_homeLinkTab);
  } else {
    switchIssuer("rrx");
  }
  $("run-btn").addEventListener("click", runCurrent);
}
