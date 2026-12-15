// /cases 전용 — 저장 결과를 "찾고 읽는" 페이지(2026-12-08, 2026-12-09
// 태그·버튼 구조, 2026-12-13 국내/미국 탭 분리 + 상태 3종 통일). 저장
// 결과 조회는 재호출 없음(기존 /api/cases/catalog, /api/landing/
// sample-memo/RRX만 읽는다). 검색·필터·탭·페이지네이션은 전부 클라이언트
// 쪽에서 처리해 새 분석이 실수로 실행되지 않게 한다.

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

// 저장 메타데이터에 회사명이 비어 있는 신규 발행사 블라인드 파일럿
// 6개사 — 공개적으로 알려진 법인명을 보완한다(재무 판단 수치가 아니라
// 티커에 대응하는 회사명이라 추정이 아님). 한국 발행사는 2026-12-13부터
// build_case_index.py가 저장 파일 자체의 "company" 필드를 읽으므로
// 이 보완 목록이 필요 없다(근본 원인을 고침, 아래 참고).
const TICKER_COMPANY_OVERRIDES = {
  NDSN: "Nordson Corporation", DBD: "Diebold Nixdorf", STZ: "Constellation Brands",
  ROP: "Roper Technologies", AOS: "A. O. Smith Corporation", FLS: "Flowserve Corporation",
};

// 기획서(1차_기획서_제출물.pdf, p.5)가 정의한 3개 상태만 쓴다 — "미실행
// (데이터 누락)"은 제거(2026-12-13, 사용자 지침: 기획서의 3상태로만 구분).
// 데이터가 없거나(cohort_data만 있음) 아예 미실행(verdict="not_run")인
// 발행사는 이 배지 체계에 들어오지 않고 별도 토글 섹션으로 분리된다.
const VERDICT_BADGE_LABEL = {
  sufficiency_confirmed: {cls: "ok", text: "충족확정"},
  shortfall_confirmed: {cls: "bad", text: "부족확정"},
  undetermined: {cls: "warn", text: "미결"},
};
function verdictBadgeHtml(verdict) {
  const v = VERDICT_BADGE_LABEL[verdict];
  if (!v) return "";
  return `<span class="badge ${v.cls}">${escapeHtml(v.text)}</span>`;
}

// 결론 문장 — 홈페이지 미리보기(home.html CONCLUSION_SENTENCE)와 동일한
// 문구를 그대로 쓴다(화면마다 다른 말로 같은 판정을 설명하지 않도록).
const CONCLUSION_SENTENCE = {
  sufficiency_confirmed: "확인된 자원으로 12개월 상환 의무를 충당할 수 있습니다",
  shortfall_confirmed: "확인된 자원을 모두 반영해도 12개월 상환 의무를 충당하지 못합니다",
  undetermined: "공시만으로는 아직 12개월 상환 의무 충당 여부를 확정할 수 없습니다",
};
function conclusionLine(verdict) {
  return CONCLUSION_SENTENCE[verdict] || "판정을 확인하려면 저장 결과를 참고하세요";
}
// 판정을 가른 근거 한 줄 — 이미 카탈로그 응답에 들어있는 resolved_resources
// 만으로 구성한다(추가 호출 없음). unitLabel은 발행사 시장에 맞는 단위
// 표기(미국 "백만 달러" / 한국 "백만원", 2026-12-13 — 이전엔 "백만 달러"
// 하드코딩이라 한국 건에도 잘못 표시될 소지가 있었다).
function decisiveEvidenceLine(entry, state, unitLabel = "백만 달러") {
  if ((entry && entry.terminal_reason === "data_missing")) return null;
  const resolved = (entry && entry.resolved_resources) || (state && state.resolved_resources) || {};
  const names = Object.keys(resolved);
  if (!names.length) return "세부 근거는 저장 결과 화면에서 확인할 수 있습니다";
  const amount = resolved[names[0]];
  return `판정을 가른 근거 · 신용시설 가용액 ${fmtNum(amount)}${unitLabel} 확인`;
}

// 디렉터리 행의 판정 출처 — common_pilot(완료된 실행, verdict="not_run"은
// 제외— 데이터 누락으로 애초에 분석이 안 된 것이므로 cohort-only와 같이
// 취급) 또는 dedicated_demo(RRX·국도화학·Tupperware, eval/cases/*.yaml의
// 실측 ground truth에서 가져온 대표 판정, build_case_index.py 참고)
// 중 먼저 찾아지는 쪽을 쓴다. 둘 다 없으면 null — 토글 섹션행.
function verdictEntry(entries) {
  const pilot = entries.find(e => e.type === "common_pilot" && e.verdict && e.verdict !== "not_run");
  if (pilot) return pilot;
  return entries.find(e => e.type === "dedicated_demo" && e.verdict) || null;
}

const DEDICATED_DEMO_TAB = {RRX: "rrx", "007690": "kr", TUP: "tup"};

// "상태순" 정렬 — 심사역이 가장 먼저 봐야 할 것(부족확정) → 추가 확인이
// 필요한 것(미결) → 안전(충족확정) 순(2026-12-13, 3상태 전환과 함께
// 정렬 기준도 "확인된 사실 유무"에서 "실제 판정 심각도"로 바꿈).
const VERDICT_SORT_ORDER = {shortfall_confirmed: 0, undetermined: 1, sufficiency_confirmed: 2};
const DIRECTORY_SORTERS = {
  name: (a, b) => a.ticker.localeCompare(b.ticker),
  status: (a, b) => VERDICT_SORT_ORDER[a.verdict] - VERDICT_SORT_ORDER[b.verdict] || a.ticker.localeCompare(b.ticker),
};

const MARKET_TAB_MARKET = {kr: "kr-dart", us: "us-gaap"};
let activeMarket = "us";

let catalogData = null;
let rrxSample = null;
let _directoryShown = 12;
const DIRECTORY_PAGE_SIZE = 12;

async function loadCatalog() {
  try {
    const [catalogResp, rrxResp] = await Promise.all([
      fetch("/api/cases/catalog"),
      fetch("/api/landing/sample-memo/RRX").catch(() => null),
    ]);
    if (!catalogResp.ok) { $("directory-list").innerHTML = `<tr><td colspan="3"><div class="error-box">카탈로그를 불러오지 못했습니다(${catalogResp.status}).</div></td></tr>`; return; }
    catalogData = await catalogResp.json();
    if (rrxResp && rrxResp.ok) rrxSample = await rrxResp.json();

    renderFeatured();
    renderDirectory();
  } catch (e) {
    $("directory-list").innerHTML = `<tr><td colspan="3"><div class="error-box">카탈로그를 불러오지 못했습니다: ${escapeHtml(e.message)}</div></td></tr>`;
  }
}

function pilotEntry(ticker) {
  const t = catalogData.tickers[ticker];
  if (!t) return null;
  return t.entries.find(e => e.type === "common_pilot") || null;
}

// ---- 대표 사례 카드 — name·ticker → 결론(또는 자료 부족 사유) →
// 판정을 가른 근거 → 저장 결과 링크(명시적 요소로, 카드 전체 클릭과
// 별개로 눈에 보이게) 순서로 고정(2026-12-09). ----
function featuredCardHtml({ticker, company, verdict, asOf, decisiveLine, onclickHref}) {
  const conclusion = conclusionLine(verdict);
  return `
    <a class="featured-card" href="${escapeHtml(onclickHref)}">
      <div class="featured-card-head">
        <div>
          <div class="featured-ticker">${escapeHtml(ticker)}</div>
          <div class="featured-company">${escapeHtml(company || "—")}</div>
        </div>
        ${verdictBadgeHtml(verdict)}
      </div>
      <div class="featured-conclusion">${escapeHtml(conclusion)}</div>
      ${decisiveLine ? `<div class="featured-evidence">${escapeHtml(decisiveLine)}</div>` : ""}
      <div class="featured-footer">
        <span class="featured-asof">공시 조회 기준일 ${escapeHtml(asOf || "—")}</span>
        <span class="featured-link">저장 결과 보기 →</span>
      </div>
    </a>
  `;
}

// 시장 탭별 대표 사례 — 미국: RRX(큐레이션 데모)·NDSN(공통 경로 블라인드
// 파일럿). 국내: 국도화학(큐레이션 데모)·성신양회(공통 경로, 실제
// 부족확정 사례 — 2026-12-13 한국 발행사 확장에서 real 실행).
// DBD는 verdict="not_run"(데이터 누락)이 돼 더 이상 배지가 없으므로
// 대표 사례에서 제외(토글 섹션에서는 계속 보임).
function renderFeatured() {
  const cards = [];

  if (activeMarket === "us") {
    if (rrxSample && rrxSample.state) {
      const s = rrxSample.state;
      cards.push(featuredCardHtml({
        ticker: "RRX", company: "Regal Rexnord Corporation", verdict: s.final_verdict, asOf: s.as_of,
        decisiveLine: decisiveEvidenceLine(null, s),
        onclickHref: "/analysis?sample=RRX",
      }));
    }
    const entry = pilotEntry("NDSN");
    if (entry) {
      const t = catalogData.tickers.NDSN;
      cards.push(featuredCardHtml({
        ticker: "NDSN", company: t.company || TICKER_COMPANY_OVERRIDES.NDSN || "", verdict: entry.verdict,
        asOf: (entry.run_metadata && entry.run_metadata.as_of) || "—",
        decisiveLine: decisiveEvidenceLine(entry),
        onclickHref: "/analysis?view=NDSN",
      }));
    }
  } else {
    const kukdo = catalogData.tickers["007690"];
    const kukdoEntry = kukdo && kukdo.entries.find(e => e.type === "dedicated_demo");
    if (kukdo && kukdoEntry) {
      cards.push(featuredCardHtml({
        ticker: "007690", company: kukdo.company, verdict: kukdoEntry.verdict, asOf: "2024-04-01",
        decisiveLine: decisiveEvidenceLine(kukdoEntry, null, "백만원"),
        onclickHref: "/analysis?tab=kr",
      }));
    }
    const entry = pilotEntry("004980");
    if (entry) {
      const t = catalogData.tickers["004980"];
      cards.push(featuredCardHtml({
        ticker: "004980", company: t.company, verdict: entry.verdict,
        asOf: (entry.run_metadata && entry.run_metadata.as_of) || "—",
        decisiveLine: decisiveEvidenceLine(entry, null, "백만원"),
        onclickHref: "/analysis?view=004980",
      }));
    }
  }

  $("featured-list").innerHTML = cards.join("") || `<div class="empty-box">대표 사례를 불러오지 못했습니다.</div>`;
}

function renderDirectory() {
  if (!catalogData) return;
  const q = ($("directory-search").value || "").trim().toUpperCase();
  const statusFilter = $("directory-status-filter").value;
  const sortKey = $("directory-sort").value;
  const market = MARKET_TAB_MARKET[activeMarket];

  const inMarket = Object.values(catalogData.tickers)
    .filter(t => (t.market || "us-gaap") === market)
    .map(t => ({...t, company: t.company || TICKER_COMPANY_OVERRIDES[t.ticker] || "", verdictEntryFound: verdictEntry(t.entries)}));

  // 판정이 없는 발행사(verdict="not_run" 또는 cohort_data만 있음)는 목록에도
  // 집계에도 넣지 않는다(2026-12-11, 사용자 지침) — "판정 확정 N개사"는
  // 실제로 결론이 난 발행사만 센다.
  const withVerdict = inMarket.filter(t => t.verdictEntryFound).map(t => ({...t, verdict: t.verdictEntryFound.verdict}));

  const filtered = withVerdict.filter(t => {
    if (q && !t.ticker.toUpperCase().includes(q) && !t.company.toUpperCase().includes(q)) return false;
    if (statusFilter !== "all" && t.verdict !== statusFilter) return false;
    return true;
  }).sort(DIRECTORY_SORTERS[sortKey] || DIRECTORY_SORTERS.name);

  const shown = filtered.slice(0, _directoryShown);
  // 전체 일치 건수와 "지금 화면에 그려진" 건수를 분리해 둘 다 보여준다 —
  // 이전 버전은 12건만 그려놓고 "59개사 표시 중"이라고 써서 틀렸었다
  // (2026-12-09, 실제 화면 캡처로 발견된 버그).
  $("directory-count").textContent = q || statusFilter !== "all"
    ? `검색결과 ${filtered.length}개사 · ${shown.length}개 표시`
    : `판정 확정 ${withVerdict.length}개사 · ${shown.length}개 표시`;

  if (!shown.length) {
    $("directory-list").innerHTML = `
      <tr><td colspan="3">
        <div class="empty-box">
          검색 조건에 맞는 발행사가 없습니다.
          <div style="margin-top:10px;"><button type="button" class="secondary" id="directory-reset-btn">검색·필터 초기화</button></div>
        </div>
      </td></tr>`;
    $("directory-more").style.display = "none";
    const resetBtn = $("directory-reset-btn");
    if (resetBtn) resetBtn.addEventListener("click", () => {
      $("directory-search").value = "";
      $("directory-status-filter").value = "all";
      _directoryShown = DIRECTORY_PAGE_SIZE;
      renderDirectory();
    });
    return;
  }

  const rows = shown.map(t => {
    const pilot = t.verdictEntryFound.type === "common_pilot" ? t.verdictEntryFound : null;
    const dedicatedTab = DEDICATED_DEMO_TAB[t.ticker];
    let actionBtn;
    if (pilot) {
      actionBtn = `<button type="button" class="btn-row-action primary directory-view-btn" data-ticker="${escapeHtml(t.ticker)}">저장 결과 보기</button>`;
    } else if (t.ticker === "RRX" && rrxSample) {
      actionBtn = `<button type="button" class="btn-row-action primary directory-view-btn" data-sample="RRX">저장 결과 보기</button>`;
    } else if (dedicatedTab) {
      actionBtn = `<button type="button" class="btn-row-action directory-dedicated-btn" data-tab="${dedicatedTab}">분석 화면 열기</button>`;
    } else {
      actionBtn = `<button type="button" class="btn-row-action directory-rerun-btn" data-ticker="${escapeHtml(t.ticker)}" data-market="${escapeHtml(market)}">새로 분석</button>`;
    }
    return `
      <tr>
        <td><span class="directory-ticker">${escapeHtml(t.ticker)}</span><span class="directory-company">${escapeHtml(t.company || "—")}</span></td>
        <td><div class="directory-status-cell">${verdictBadgeHtml(t.verdict)}</div></td>
        <td class="directory-action-cell">${actionBtn}</td>
      </tr>
    `;
  }).join("");

  $("directory-list").innerHTML = rows;
  $("directory-more").style.display = filtered.length > _directoryShown ? "block" : "none";

  document.querySelectorAll(".directory-view-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      if (btn.dataset.sample) location.href = `/analysis?sample=${encodeURIComponent(btn.dataset.sample)}`;
      else location.href = `/analysis?view=${encodeURIComponent(btn.dataset.ticker)}`;
    });
  });
  document.querySelectorAll(".directory-rerun-btn").forEach(btn => {
    btn.addEventListener("click", () => { location.href = `/analysis?ticker=${encodeURIComponent(btn.dataset.ticker)}&market=${encodeURIComponent(btn.dataset.market)}`; });
  });
  document.querySelectorAll(".directory-dedicated-btn").forEach(btn => {
    btn.addEventListener("click", () => { location.href = `/analysis?tab=${btn.dataset.tab}`; });
  });
}

function setActiveMarket(market) {
  activeMarket = market;
  document.querySelectorAll(".market-tab-btn").forEach(btn => btn.classList.toggle("active", btn.dataset.market === market));
  _directoryShown = DIRECTORY_PAGE_SIZE;
  renderFeatured();
  renderDirectory();
}

document.querySelectorAll(".market-tab-btn").forEach(btn => {
  btn.addEventListener("click", () => setActiveMarket(btn.dataset.market));
});
$("directory-search").addEventListener("input", () => { _directoryShown = DIRECTORY_PAGE_SIZE; renderDirectory(); });
$("directory-status-filter").addEventListener("change", () => { _directoryShown = DIRECTORY_PAGE_SIZE; renderDirectory(); });
$("directory-sort").addEventListener("change", () => { _directoryShown = DIRECTORY_PAGE_SIZE; renderDirectory(); });
$("directory-more").addEventListener("click", () => { _directoryShown += DIRECTORY_PAGE_SIZE; renderDirectory(); });

loadCatalog();
