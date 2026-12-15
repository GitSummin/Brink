// /account 전용 — analysis-common.js(먼저 로드됨)의 렌더 함수
// (renderCommonResult, buildCommonMemoPayload, downloadMemo 등)와
// analysis.js의 issuerState를 그대로 재사용한다. 이 파일은 "내 분석
// 목록 조회 → 결과 열기/PDF" 두 동작만 추가한다.

const STATUS_LABEL = {
  verdict_stable: "판정 유지", evidence_exhausted: "근거 소진 — 미결", budget_exhausted: "예산 소진 — 중단",
  scope_rejected: "분석 범위 미승인", data_missing: "필수 데이터 누락", unknown: "알 수 없음",
};

let _historyItems = [];

async function loadHistory() {
  try {
    const resp = await fetch("/api/account/analyses");
    if (resp.status === 401) {
      window.location.href = "/login?next=/account";
      return;
    }
    if (!resp.ok) { $("history-list").innerHTML = `<div class="error-box">이력을 불러오지 못했습니다(${resp.status}).</div>`; return; }
    const data = await resp.json();
    _historyItems = data.analyses || [];
    renderHistoryList();
  } catch (e) {
    $("history-list").innerHTML = `<div class="error-box">이력을 불러오지 못했습니다: ${escapeHtml(e.message)}</div>`;
  }
}

function renderHistoryList() {
  if (!_historyItems.length) {
    $("history-list").innerHTML = `<div class="empty-box">아직 실행한 분석이 없습니다. <a class="text-link" href="/analysis?tab=common">발행사 분석</a>에서 발행사를 실행하면 여기에 자동으로 저장됩니다.</div>`;
    return;
  }
  const rows = _historyItems.map(item => `
    <tr>
      <td><strong>${escapeHtml(item.ticker)}</strong></td>
      <td>${escapeHtml(item.as_of || "—")}</td>
      <td>${verdictBadge(item.final_verdict)}</td>
      <td>${escapeHtml(STATUS_LABEL[item.status] || item.status || "—")}</td>
      <td>${escapeHtml((item.created_at || "").toString().slice(0, 19).replace("T", " "))}</td>
      <td>
        <button type="button" class="ghost history-open-btn" data-id="${escapeHtml(item.analysis_id)}">결과 열기</button>
        <button type="button" class="ghost history-pdf-btn" data-id="${escapeHtml(item.analysis_id)}">PDF 다운로드</button>
      </td>
    </tr>
  `).join("");
  $("history-list").innerHTML = `
    <div class="table-wrap">
      <table class="basis">
        <thead><tr><th>티커</th><th>조회 기준일</th><th>판정</th><th>상태</th><th>실행 일시</th><th>동작</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
  `;
  document.querySelectorAll(".history-open-btn").forEach(btn => {
    btn.addEventListener("click", () => openHistoryItem(btn.dataset.id, true));
  });
  document.querySelectorAll(".history-pdf-btn").forEach(btn => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const { s, st } = await fetchHistoryItem(btn.dataset.id);
        await downloadMemo(buildCommonMemoPayload(s, st), {company: st.company, ticker: s.ticker, asOf: s.as_of});
      } catch (e) {
        alert("PDF 생성 실패: " + e.message);
      } finally {
        btn.disabled = false;
      }
    });
  });
}

async function fetchHistoryItem(analysisId) {
  const resp = await fetch(`/api/account/analyses/${encodeURIComponent(analysisId)}`);
  if (resp.status === 401) { window.location.href = "/login?next=/account"; throw new Error("로그인이 필요합니다."); }
  if (resp.status === 404) throw new Error("본인 소유의 분석 결과만 열 수 있습니다.");
  if (!resp.ok) { const t = await resp.json().catch(() => ({})); throw new Error(t.detail || `HTTP ${resp.status}`); }
  const data = await resp.json();
  issuerState.common.result = data.state;
  issuerState.common.runMetadata = data.run_metadata || null;
  issuerState.common.savedToHistory = false;
  $("field-common-ticker").value = (data.run_metadata && data.run_metadata.ticker) || data.state.ticker || "";
  return { s: data.state, st: issuerState.common };
}

async function openHistoryItem(analysisId) {
  $("result-panel").innerHTML = `<div class="loading-box">불러오는 중...</div>`;
  try {
    await fetchHistoryItem(analysisId);
    // 인자를 반드시 넘긴다. renderCommonResult는 2026-12-13에 전역
    // issuerState.common을 직접 읽던 것에서 st를 받는 형태로 바뀌었는데
    // (/new-analysis에는 그 전역이 없어서) 이 호출부만 빈 괄호로 남아,
    // "결과 열기"가 st.result에서 TypeError를 내고 그 영어 메시지를
    // 사용자에게 그대로 보여주고 있었다(2026-12-16 발견, D-171).
    renderCommonResult(issuerState.common);
    document.getElementById("result-panel").scrollIntoView({ behavior: "smooth" });
  } catch (e) {
    $("result-panel").innerHTML = `<div class="error-box">${escapeHtml(e.message)}</div>`;
  }
}

loadHistory();
