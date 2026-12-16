// 공시 반영 현황 — /api/cases/filing-coverage(스냅샷 파일만 읽음, 외부
// API 호출 없음). 재검토 대상이 0건인 것이 기본 상태라, 0건을 "빈 화면"이
// 아니라 "전부 반영됨"이라는 결과로 보여준다.

function $(id) { return document.getElementById(id); }

function escapeHtml(s) {
  return String(s === null || s === undefined ? "" : s)
    .replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

// "2026-12-11T07:12:32+00:00" → "2026-12-11". 시각까지는 과한 정보다.
function dayOf(iso) { return String(iso || "").slice(0, 10) || "—"; }

function marketLabel(m) { return m === "kr-dart" ? "국내 공시" : "미국 공시"; }

function reviewItemHtml(x) {
  const name = x.company || x.ticker;
  return `
    <div class="review-item">
      <div>
        <div class="who">${escapeHtml(name)}</div>
        <div class="meta">${escapeHtml(x.ticker)} · ${escapeHtml(marketLabel(x.market))}</div>
      </div>
      <div>
        <div class="what">
          분석 기준일 <b>${escapeHtml(dayOf(x.last_considered))}</b> 이후
          <b>${escapeHtml(x.new_filing_form || "새 공시")}</b>가
          <b>${escapeHtml(dayOf(x.new_filing_filed_at))}</b>에 접수됐습니다.
        </div>
        <div class="meta" style="margin-top:8px;">
          <a class="text-link" href="/analysis?view=${encodeURIComponent(x.ticker)}">저장된 판정 보기 →</a>
        </div>
      </div>
    </div>`;
}

// 한 번에 그리는 행 수. /admin이 회원 2,336명을 한 번에 그려 문서 높이가
// 131,733px이 됐던 것(D-161)과 같은 구조라, 발행사가 늘어나기 전에 같은
// 방식으로 끊는다 — "한 화면에서만 고치는" 반복을 피한다.
const COVERED_PAGE_SIZE = 25;
let _coveredShown = COVERED_PAGE_SIZE;
let _coveredRows = [];

function renderCovered() {
  $("covered-box").innerHTML = coveredTableHtml(_coveredRows.slice(0, _coveredShown), _coveredRows.length);
  const more = $("covered-more");
  if (more) {
    more.addEventListener("click", () => {
      _coveredShown += COVERED_PAGE_SIZE;
      renderCovered();
    });
  }
}

function coveredTableHtml(rows, total) {
  if (!total) return `<div class="empty-box">반영 완료로 확인된 발행사가 없습니다.</div>`;
  const body = rows.map(x => `
    <tr>
      <td class="name">${escapeHtml(x.company || x.ticker)}</td>
      <td class="tick">${escapeHtml(x.ticker)} · ${escapeHtml(marketLabel(x.market))}</td>
      <td class="date">${escapeHtml(dayOf(x.last_considered))}</td>
      <td><span class="cov-ok">이후 새 공시 없음</span></td>
    </tr>`).join("");
  const remaining = total - rows.length;
  const more = remaining > 0
    ? `<button type="button" class="secondary" id="covered-more" style="display:block;margin:16px auto 0;min-width:180px;">더 보기 (${remaining}개사 남음)</button>`
    : "";
  return `
    <div style="font-size:12.5px;color:var(--text-muted);margin-bottom:4px;">전체 ${total}개사 · ${rows.length}개 표시</div>
    <table class="cov-table">
      <thead><tr><th>발행사</th><th>티커</th><th>분석 기준일</th><th>확인 결과</th></tr></thead>
      <tbody>${body}</tbody>
    </table>
    ${more}`;
}

async function load() {
  let data;
  try {
    const resp = await fetch("/api/cases/filing-coverage");
    if (!resp.ok) {
      const detail = await resp.json().catch(() => ({}));
      throw new Error(detail.detail || `서버 응답 ${resp.status}`);
    }
    data = await resp.json();
  } catch (e) {
    $("covered-box").innerHTML = `<div class="error-box">공시 반영 현황을 불러오지 못했습니다: ${escapeHtml(e.message)}</div>`;
    return;
  }

  const review = data.needs_review || [];
  const covered = data.covered || [];
  const skipped = data.not_checked || [];

  $("stat-row").innerHTML = `
    <div class="stat-cell">
      <div class="stat-val">${covered.length + review.length}<span class="unit">개사</span></div>
      <div class="stat-cap">기준일 이후 공시를 실제로 대조한 발행사</div>
    </div>
    <div class="stat-cell${review.length ? " flag" : ""}">
      <div class="stat-val">${review.length}<span class="unit">건</span></div>
      <div class="stat-cap">${review.length ? "분석 이후 새 공시가 올라온 발행사" : "분석 이후 새 공시가 올라온 발행사 — 없음"}</div>
    </div>
    <div class="stat-cell">
      <div class="stat-val small">${escapeHtml(dayOf(data.generated_at))}</div>
      <div class="stat-cap">공시 대조 기준일</div>
    </div>`;

  const note = $("summary-note");
  note.style.display = "block";
  note.innerHTML = review.length
    ? `<strong>${review.length}개사</strong>에 분석 이후 접수된 공시가 있습니다. 아래에서 어떤 공시인지 확인하실 수 있습니다.`
    : `마지막 확인 시점 기준으로 <strong>저장된 판정 전부가 최신 공시까지 반영한 상태</strong>입니다. `
      + `낡은 결과를 그대로 보여주고 있지 않다는 뜻입니다.`;

  if (review.length) {
    $("review-section").style.display = "block";
    $("review-list").innerHTML = review.map(reviewItemHtml).join("");
  }

  _coveredRows = covered;
  _coveredShown = COVERED_PAGE_SIZE;
  renderCovered();

  if (skipped.length) {
    const names = skipped.map(x => escapeHtml((x.company || x.ticker).split(" (")[0])).join(" · ");
    const el = $("excluded-note");
    el.style.display = "block";
    el.innerHTML = `전용 분석 화면으로만 실행한 <b>${skipped.length}개사</b>(${names})는 `
      + `비교할 분석 기준일이 기록돼 있지 않아 제외했습니다 — 없는 날짜를 지어내 대조하지 않습니다.`;
  }
}

load();
