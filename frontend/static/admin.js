// /admin 전용 — 회원 목록·활성화/비활성화, 서비스 운영 현황. 이 파일은
// analysis.js/cases.js에 의존하지 않는 완전히 독립된 스크립트다.

const $ = (id) => document.getElementById(id);
function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
}

async function loadStats() {
  try {
    const resp = await fetch("/api/admin/stats");
    if (resp.status === 403) { $("stats-box").innerHTML = `<div class="error-box">관리자 권한이 필요합니다.</div>`; return; }
    if (resp.status === 401) { window.location.href = "/login?next=/admin"; return; }
    if (!resp.ok) { $("stats-box").innerHTML = `<div class="error-box">현황을 불러오지 못했습니다(${resp.status}).</div>`; return; }
    const s = await resp.json();
    const budgetPct = s.budget.daily_budget_usd > 0 ? (s.budget.total_cost_usd / s.budget.daily_budget_usd * 100).toFixed(1) : "0.0";
    $("stats-box").innerHTML = `
      <div class="stat-grid">
        <div class="stat-box">
          <div class="label">오늘 예산 사용 현황(${escapeHtml(s.budget.date)})</div>
          <div class="value">$${s.budget.total_cost_usd.toFixed(2)} <span style="font-size:14px; color:var(--text-muted);">/ $${s.budget.daily_budget_usd.toFixed(2)}</span></div>
          <div class="sub">${budgetPct}% 사용 · 서버 전역 가드 실측 기록</div>
        </div>
        <div class="stat-box">
          <div class="label">전체 회원 수</div>
          <div class="value">${s.users.total}명</div>
        </div>
        <div class="stat-box">
          <div class="label">회원 분석 건수(이 기능 도입 이후)</div>
          <div class="value">${s.analyses.total}건</div>
          <div class="sub">판정 유지 ${s.analyses.success}건 · 실패·미결 ${s.analyses.failure_or_pending}건</div>
        </div>
      </div>
      <div class="muted" style="font-size:12.5px;">회원 분석 건수는 로그인 회원이 "신규 발행사" 분석을 실행해 개인 이력에 저장된 기록만 집계합니다 — 그 이전 /screen 실행이나 RRX·국도화학·Tupperware 큐레이션 데모 실행 횟수는 사용자에 연결된 적이 없어 포함되지 않습니다(집계 범위 밖, 지어낸 0이 아니라 추적하지 않는 값).</div>
    `;
  } catch (e) {
    $("stats-box").innerHTML = `<div class="error-box">현황을 불러오지 못했습니다: ${escapeHtml(e.message)}</div>`;
  }
}

async function loadUsers() {
  try {
    const resp = await fetch("/api/admin/users");
    if (resp.status === 403) { $("users-box").innerHTML = `<div class="error-box">관리자 권한이 필요합니다.</div>`; return; }
    if (resp.status === 401) { window.location.href = "/login?next=/admin"; return; }
    if (!resp.ok) { $("users-box").innerHTML = `<div class="error-box">회원 목록을 불러오지 못했습니다(${resp.status}).</div>`; return; }
    const data = await resp.json();
    renderUsers(data.users || []);
  } catch (e) {
    $("users-box").innerHTML = `<div class="error-box">회원 목록을 불러오지 못했습니다: ${escapeHtml(e.message)}</div>`;
  }
}

// 한 번에 그리는 회원 수. 전체를 한 번에 그리면 회원이 늘어난 만큼
// 문서가 무한히 길어진다 — 2026-12-11 실측에서 2,336명이 한 화면에
// 그려져 문서 높이가 131,733px이 됐다(스크롤로는 쓸 수 없는 상태).
const USERS_PAGE_SIZE = 25;
let _usersShown = USERS_PAGE_SIZE;
let _allUsers = [];

function renderUsers(users) {
  _allUsers = users;
  _usersShown = USERS_PAGE_SIZE;
  renderUsersPage();
}

function renderUsersPage() {
  const users = _allUsers;
  if (!users.length) { $("users-box").innerHTML = `<div class="empty-box">가입한 회원이 없습니다.</div>`; return; }
  const shown = users.slice(0, _usersShown);
  const rows = shown.map(u => `
    <tr>
      <td>${escapeHtml(u.email)}</td>
      <td>${escapeHtml(u.display_name || "—")}</td>
      <td>${u.is_admin ? '<span class="badge ok">관리자</span>' : '<span class="muted">일반회원</span>'}</td>
      <td>${u.is_active ? '<span class="badge ok">활성</span>' : '<span class="badge bad">비활성</span>'}</td>
      <td>${escapeHtml((u.created_at || "").toString().slice(0, 19).replace("T", " "))}</td>
      <td>
        ${u.is_active
          ? `<button type="button" class="ghost user-toggle-btn" data-id="${escapeHtml(u.user_id)}" data-action="deactivate">비활성화</button>`
          : `<button type="button" class="ghost user-toggle-btn" data-id="${escapeHtml(u.user_id)}" data-action="activate">활성화</button>`}
      </td>
    </tr>
  `).join("");
  const more = users.length > shown.length
    ? `<button type="button" class="secondary" id="users-more" style="display:block;margin:16px auto 0;min-width:180px;">더 보기 (${users.length - shown.length}명 남음)</button>`
    : "";
  $("users-box").innerHTML = `
    <div class="users-count" style="font-size:12.5px;color:var(--text-muted);margin-bottom:10px;">
      전체 ${users.length}명 · ${shown.length}명 표시
    </div>
    <div class="table-wrap">
      <table class="basis">
        <thead><tr><th>이메일</th><th>이름</th><th>권한</th><th>상태</th><th>가입일시</th><th>동작</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    </div>
    ${more}
  `;
  const moreBtn = $("users-more");
  if (moreBtn) {
    moreBtn.addEventListener("click", () => {
      _usersShown += USERS_PAGE_SIZE;
      renderUsersPage();
    });
  }
  document.querySelectorAll(".user-toggle-btn").forEach(btn => {
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const resp = await fetch(`/api/admin/users/${encodeURIComponent(btn.dataset.id)}/${btn.dataset.action}`, {
          method: "POST",
          headers: { "X-Requested-With": "brink-fetch", "X-CSRF-Token": window.brinkCsrfToken() },
        });
        if (!resp.ok) { const t = await resp.json().catch(() => ({})); throw new Error(t.detail || `HTTP ${resp.status}`); }
        await loadUsers();
      } catch (e) {
        alert("처리 실패: " + e.message);
        btn.disabled = false;
      }
    });
  });
}

loadStats();
loadUsers();
