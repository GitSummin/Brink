// 모든 페이지(base.html)가 공유하는 헤더 동작 — 모바일 메뉴 토글, 로그아웃.
// 기존 analysis.js/cases.js의 $() 헬퍼와 겹치지 않도록 이 파일 안에서만
// 쓰는 이름은 전부 _chrome 접두사를 붙인다.

// CSRF 더블 서브밋 쿠키(brink_csrf, app/auth/service.py의 ensure_csrf_cookie가
// 모든 페이지 응답에 발급)를 읽어 상태 변경 요청의 X-CSRF-Token 헤더로
// 되돌려 보낸다 — site-chrome.js가 각 페이지의 다른 스크립트(analysis.js
// 등)보다 먼저 로드되므로 전역 함수로 공개해 둔다(2026-12-10).
function brinkCsrfToken() {
  const match = document.cookie.match(/(?:^|; )brink_csrf=([^;]*)/);
  return match ? decodeURIComponent(match[1]) : "";
}
window.brinkCsrfToken = brinkCsrfToken;

// 공시 원문 링크 — 접수번호 문자열 자체를 링크 텍스트로 쓰지 않는다
// (실사용자는 "0000082811-26-000054"를 클릭 가능한 텍스트로 알아보기
// 어렵다, 2026-12-13 지적). home.html이 이미 쓰던 아이콘+라벨 패턴을
// 공용 헬퍼로 승격 — analysis.js의 근거 테이블 등 다른 화면도 재사용.
// site-chrome.js는 각 페이지 스크립트보다 먼저 로드되므로 그 local
// escapeHtml에 의존할 수 없다 — 이 파일 안에서만 쓰는 최소 escape를 둔다.
function brinkFilingLinkHtml(url, options) {
  if (!url) return "";
  const opts = options || {};
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const label = opts.label || "공시 원문 보기";
  const titleAttr = opts.accession ? ` title="접수번호 ${esc(opts.accession)}"` : "";
  return `<a class="memo-evidence-link" href="${esc(url)}" target="_blank" rel="noopener"${titleAttr}>` +
    `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 3h7v7M10 14 21 3M21 14v6a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h6"/></svg>` +
    `${esc(label)}</a>`;
}
window.brinkFilingLinkHtml = brinkFilingLinkHtml;

// 해/달 테마 토글(2026-12-11). CSS는 이미 3상태로 준비돼 있다 —
// :root(라이트 기본) / @media prefers-color-scheme + :not([data-theme="light"])
// (시스템 다크) / :root[data-theme="dark"](명시 선택). 여기서는 html의
// data-theme만 세우고 localStorage에 남긴다. 첫 페인트 전 적용은
// base.html <head>의 인라인 스크립트가 담당한다(여기서 하면 번쩍인다).
(function () {
  const btn = document.getElementById("theme-toggle");
  if (!btn) return;
  const root = document.documentElement;

  function currentIsDark() {
    const explicit = root.dataset.theme;
    if (explicit === "dark") return true;
    if (explicit === "light") return false;
    // 명시 선택이 없으면 시스템 설정을 따른다.
    return window.matchMedia("(prefers-color-scheme: dark)").matches;
  }

  function syncLabel() {
    btn.setAttribute("aria-label", currentIsDark() ? "밝은 화면으로 전환" : "어두운 화면으로 전환");
    btn.setAttribute("aria-pressed", currentIsDark() ? "true" : "false");
  }

  btn.addEventListener("click", () => {
    const next = currentIsDark() ? "light" : "dark";
    root.dataset.theme = next;
    try {
      localStorage.setItem("brink-theme", next);
    } catch (e) { /* 저장 못 해도 이번 방문에는 적용된다 */ }
    syncLabel();
  });

  // 사용자가 명시 선택을 하지 않은 상태에서 OS 테마가 바뀌면 따라간다.
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (!root.dataset.theme) syncLabel();
  });

  syncLabel();
})();

(function () {
  const toggle = document.getElementById("mobile-menu-toggle");
  const nav = document.getElementById("mobile-nav");
  if (toggle && nav) {
    toggle.addEventListener("click", () => {
      const isOpen = nav.classList.toggle("open");
      toggle.setAttribute("aria-expanded", isOpen ? "true" : "false");
      toggle.textContent = isOpen ? "✕" : "☰";
    });
  }

  async function _chromeLogout() {
    try {
      await fetch("/api/auth/logout", {
        method: "POST",
        headers: { "X-Requested-With": "brink-fetch", "X-CSRF-Token": brinkCsrfToken() },
      });
    } catch (e) {
      // 네트워크 오류여도 쿠키 삭제·리다이렉트는 그대로 진행 — 로그아웃은
      // 사용자 입장에서 "즉시 빠져나가기"가 우선이다.
    }
    window.location.href = "/";
  }

  const logoutBtn = document.getElementById("logout-btn");
  if (logoutBtn) logoutBtn.addEventListener("click", _chromeLogout);
  const mobileLogoutBtn = document.getElementById("mobile-logout-btn");
  if (mobileLogoutBtn) mobileLogoutBtn.addEventListener("click", _chromeLogout);
})();
