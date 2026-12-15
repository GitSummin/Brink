// 실사 질의 모음 — /api/cases/open-questions(저장 결과만 읽음, 재호출 없음).
// 질의문을 서버가 조립해 주지 않고 구조화 필드를 받아 여기서 문장을
// 만든다: 저장된 question_text 일부는 통화가 "USD"로 굳어 있고(한국
// 발행사도 그랬다 — graph.py에서 2026-12-11 수정), 일부는 템플릿 폴백이라
// 통화 자체가 없다. 두 모양을 그대로 옮기면 화면이 들쭉날쭉해진다.

function $(id) { return document.getElementById(id); }

function escapeHtml(s) {
  return String(s === null || s === undefined ? "" : s)
    .replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

// 금액 — 소수 첫째 자리까지. 단위는 발행사 시장에서 온 것이지 문자열에서
// 뽑은 것이 아니다(근거 표와 같은 규칙: kr-dart면 백만원, 그 외 백만 달러).
function fmtAmount(v) {
  if (typeof v !== "number" || !isFinite(v)) return "—";
  return v.toLocaleString("ko-KR", {minimumFractionDigits: 1, maximumFractionDigits: 1});
}

function itemHtml(x) {
  const label = x.decisive_variable_label || "미확인 항목";
  const amount = fmtAmount(x.breakeven_value);
  const name = x.company || x.ticker;
  const needed = (x.required_data || [])[0];
  return `
    <div class="q-item">
      <div>
        <div class="q-issuer">${escapeHtml(name)}</div>
        <div class="q-meta">${escapeHtml(x.ticker)} · ${x.market === "kr-dart" ? "국내 공시" : "미국 공시"}</div>
      </div>
      <div>
        <div class="q-ask">
          <b>${escapeHtml(label)}</b>의 가용(미인출) 금액이
          <b>${amount} ${escapeHtml(x.unit_label)}</b> 이상입니까?
        </div>
        ${needed ? `<div class="q-var">확인처 — ${escapeHtml(needed)}</div>` : ""}
      </div>
      <div class="q-amount">
        <div class="label">이 금액 이상이면 충족확정</div>
        <div class="value">${amount}<span class="unit">${escapeHtml(x.unit_label)}</span></div>
        <a class="text-link link" href="/analysis?view=${encodeURIComponent(x.ticker)}">근거 보기 →</a>
      </div>
    </div>`;
}

async function load() {
  let data;
  try {
    const resp = await fetch("/api/cases/open-questions");
    if (!resp.ok) throw new Error(`서버 응답 ${resp.status}`);
    data = await resp.json();
  } catch (e) {
    $("q-list").innerHTML = `<div class="error-box">확인 목록을 불러오지 못했습니다: ${escapeHtml(e.message)}</div>`;
    return;
  }

  const withQ = data.with_question || [];
  const withoutQ = data.without_question || [];

  $("stat-row").innerHTML = `
    <div class="stat-cell">
      <div class="stat-val">${data.undetermined_total}<span class="unit">건</span></div>
      <div class="stat-cap">공시만으로 확정하지 못한 발행사</div>
    </div>
    <div class="stat-cell">
      <div class="stat-val">${withQ.length}<span class="unit">건</span></div>
      <div class="stat-cap">물어볼 항목과 금액까지 준비됨</div>
    </div>
    <div class="stat-cell">
      <div class="stat-val">${new Set(withQ.map(x => x.decisive_variable_label)).size}<span class="unit">종</span></div>
      <div class="stat-cap">서로 다른 결정 항목 — 공시마다 다른 자원을 읽어냅니다</div>
    </div>`;

  const note = $("intro-note");
  note.style.display = "block";
  note.innerHTML = "미결은 분석이 실패한 상태가 아닙니다. "
    + "<strong>확인해야 할 항목이 하나로 좁혀진 상태</strong>이고, 그 항목이 얼마 이상이면 "
    + "결론이 뒤집히는지까지 계산돼 있습니다.";

  $("q-list").innerHTML = withQ.length
    ? withQ.map(itemHtml).join("")
    : `<div class="empty-box">확인을 기다리는 미결 건이 없습니다.</div>`;

  if (withoutQ.length) {
    $("noq-section").style.display = "block";
    $("noq-list").innerHTML = withoutQ
      .map(x => `<span class="q-chip"><b>${escapeHtml(x.company || x.ticker)}</b> ${escapeHtml(x.ticker)}</span>`)
      .join("");
  }
}

load();
