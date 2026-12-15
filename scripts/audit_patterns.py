"""DEFECT_LOG.md §1의 결함 패턴을 기계적으로 점검한다.

왜 스크립트인가: 같은 패턴의 결함이 반복해서 나왔고, 그때마다 "다음엔
체크리스트를 돌리겠다"고 했지만 사람이 기억해야 하는 절차는 건너뛰어졌다.
CI에서 매번 돌려 **건너뛸 수 없게** 만든다.

점검 항목:
  P1  CaseState에 선언됐지만 직렬화·화면 어디서도 읽지 않는 필드
      → 계산해 놓고 조용히 버리는 값. dd_question·constraint_flags·
        pre_g_max가 실제로 이렇게 버려지고 있었다(D-115~117).
  P4  화면·문서에 박힌 숫자 vs eval/results 실측
      → 발행사 수가 52/86/89/91로 갈라졌던 것(D-009·D-102~104).
  P5  구조적으로 실패할 수 없는 테스트
      → 이름은 "DB 호출을 건너뛴다"인데 예외만 안 나면 통과했던 것(D-119).
  철회 한 번 철회한 주장이 트리 어딘가에서 되살아났는지
      → 레거시 랜딩이 /home-preview로 무효 수치를 계속 서빙했다(D-127).
  의존 테스트가 import하는 서드파티가 requirements에 선언돼 있는지
      → pypdf를 선언 없이 쓰다 CI에서만 터졌다(D-143). 이건 **로컬에서
        절대 안 잡힌다** — 내 venv에 깔려 있으면 통과하기 때문이다.

P3(주장-구현 불일치)는 사람이 문서의 단언문을 코드와 대조하는 것이 점검
방법이라 여기선 다루지 않는다. P2(환경 의존)는 CI의 pytest 실행이 대부분을
맡지만, **의존성 선언 누락만은 CI가 터진 뒤에야 알 수 있어** 위 검사로
따로 뺐다.

사용: python -m scripts.audit_patterns      (문제 발견 시 exit 1)

출력은 ASCII만 쓴다 — PYTHONUTF8이 꺼진 한글 Windows(cp949)에서 체크표시
문자 하나 때문에 점검 스크립트 자체가 UnicodeEncodeError로 죽었다
(DEFECT_LOG.md D-122). 패턴 점검 스크립트가 P2에 걸린 셈이다.
"""

from __future__ import annotations

import ast
import csv
import json
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# P1 — 읽는 쪽이 없어도 되는 필드(내부 루프 변수·예산 입력·테스트 배선).
# 여기에 넣는다는 것은 "화면에 안 보여도 되는 값"이라고 **명시적으로**
# 선언하는 것이다. 새 필드를 추가했는데 이 목록에 없고 읽는 곳도 없으면
# 둘 중 하나다 — 화면에 붙이는 걸 잊었거나, 애초에 필요 없는 값이거나.
#
# 항목마다 "**어느 시장에서도** 안 보여도 되는가"를 물어야 한다. filing_ref를
# 여기 넣어 뒀다가 D-134를 놓쳤다 — 미국 경로에서는 filing_accession이 따로
# 있어 불필요한 값이 맞지만, 한국 경로에서는 **접수번호의 유일한 보유처**였다.
# 면제 목록은 사각지대를 명시적으로 만드는 장치라, 선언이 틀리면 그대로
# 구멍이 된다(DEFECT_LOG.md D-135).
_P1_INTERNAL_OK = {
    "_balance_sheet_value", "_maturity_value", "_route_after_investigate",
    "fixture_plan", "max_cost_usd", "max_llm_calls", "max_tool_calls",
    "rank_round", "ready_for_recompute", "round_start_cost_usd_used",
    "round_start_llm_calls_used", "round_start_tool_calls_used",
    "is_first_real_run", "candidate_upper_bounds", "d_tag", "d_value_anchor",
    "current_unknown_name", "filing_form", "resolved_spans",
    "d_value_pre_quasi_debt",
    # 내부 식별자(EDGAR CIK / DART 고유번호) — 공시 링크를 만들 때
    # 쓰이지만 그 자체를 사람에게 보여줄 값은 아니다.
    "issuer_id",
}


def _fail(items: list[str], title: str) -> int:
    if not items:
        print(f"  [OK]   {title}")
        return 0
    print(f"  [FAIL] {title} - {len(items)}건")
    for it in items:
        print(f"      {it}")
    return len(items)


def check_p1() -> int:
    """선언됐는데 아무도 읽지 않는 상태 필드."""
    graph = (ROOT / "app/orchestration/graph.py").read_text(encoding="utf-8")
    m = re.search(r"class CaseState\(TypedDict[^)]*\):(.*?)\n\n\n", graph, re.S)
    if not m:
        print("  [FAIL] CaseState 정의를 찾지 못했다 - 이 점검이 무력화됐다")
        return 1
    declared = set(re.findall(r"^\s{4}(\w+)\s*:", m.group(1), re.M))

    readers = ""
    for rel in ("app/api/serialization.py", "app/api/routes_cases.py",
                "app/api/routes_memo.py", "app/api/routes_cases_tup.py",
                "app/memo/render.py"):
        p = ROOT / rel
        if p.exists():
            readers += p.read_text(encoding="utf-8")
    for pat in ("*.js", "*.html"):
        for p in (ROOT / "frontend").rglob(pat):
            readers += p.read_text(encoding="utf-8")

    dead = sorted(
        f for f in declared
        if f not in _P1_INTERNAL_OK and not re.search(rf"\b{re.escape(f)}\b", readers)
    )
    return _fail(
        [f"{f} - 계산하지만 직렬화/화면 어디서도 읽지 않는다"
         f" (의도한 내부값이면 _P1_INTERNAL_OK에 추가할 것)" for f in dead],
        "P1 죽은 상태 필드 없음",
    )


def _measure() -> dict[str, int]:
    saved_dir = ROOT / "eval/results/new_issuer_pilot"
    states = {p.stem: json.loads(p.read_text(encoding="utf-8")).get("state", {})
              for p in saved_dir.glob("*.json")}
    verdicts = Counter(s.get("final_verdict") for s in states.values())
    cohort_csv = ROOT / "eval/cohort_52_derived/cohort.csv"
    cohort: list[str] = []
    if cohort_csv.exists():
        with cohort_csv.open(encoding="utf-8-sig") as f:
            cohort = [r["ticker"] for r in csv.DictReader(f)]
    cv = Counter(states[t].get("final_verdict") for t in cohort if t in states)
    idx = json.loads((ROOT / "eval/results/case_index.json").read_text(encoding="utf-8"))
    return {
        "saved": len(states),
        "saved_kr": sum(1 for t in states if t.isdigit()),
        "saved_us": sum(1 for t in states if not t.isdigit()),
        "catalog": len(idx["tickers"]),
        "cohort_confirmed": cv["sufficiency_confirmed"],
        "cohort_shortfall": cv["shortfall_confirmed"],
        "cohort_undetermined": cv["undetermined"],
        "labels": len(list((ROOT / "eval/cases").glob("*.yaml"))),
        "real_call": sum(
            1 for f in (ROOT / "eval/cases").glob("*.yaml")
            if "verified_via: real_call" in f.read_text(encoding="utf-8")
        ),
        "v_confirmed": verdicts["sufficiency_confirmed"],
        "v_shortfall": verdicts["shortfall_confirmed"],
        # 미결/미실행도 반드시 센다 - 전에는 이 둘이 빠져 있어 "판정 분포를
        # CI가 대조한다"고 적어 두고도 4버킷 중 2개만 보고 있었다(D-132).
        "v_undetermined": verdicts["undetermined"],
        "v_not_run": verdicts["not_run"],
        "cohort_not_run": cv["not_run"],
        # 접수번호가 **어디에도** 없는 레코드 수. README가 이 수를 본문에
        # 인용하는데(§출처 추적의 예외 문단) 검사 대상이 아니어서, 재실행으로
        # 출처가 채워지면 조용히 낡는다(DEFECT_LOG.md D-141).
        # 렌더 폴백과 같은 순서로 찾는다 - filing_accession -> filing_ref.id
        # -> resolved_resource_sources[].accession.
        # 조사로 확정된 자원 항목 수와 그중 접수번호 보유 수. 랜딩·
        # VERIFICATION·분석 방법 페이지가 "N/N"으로 인용한다.
        # (2026-12-11: 여기 적혀 있던 "DEFECT_LOG.md D-146" 참조를 지웠다 —
        #  그 번호는 로그인 next 절단 결함에 배정돼 있어 읽는 사람을 엉뚱한
        #  항목으로 보낸다. 원래 가리키려던 항목은 로그에 없다.)
        "resolved_items": sum(len(s.get("resolved_resource_sources") or {}) for s in states.values()),
        "resolved_with_acc": sum(
            1 for s in states.values()
            for v in (s.get("resolved_resource_sources") or {}).values()
            if (v or {}).get("accession")
        ),
        "no_accession": sum(
            1 for s in states.values()
            if not (
                s.get("filing_accession")
                or (s.get("filing_ref") or {}).get("id")
                or any((v or {}).get("accession")
                       for v in (s.get("resolved_resource_sources") or {}).values())
            )
        ),
        # 판정이 실제로 난 발행사 수. 저장 89건에는 ingest에서 멈춘 2건이
        # 섞여 있어 64+3+20=87과 맞지 않는다 - 분석 방법 페이지가 판정
        # 분포와 나란히 인용하므로 합이 맞는 쪽 분모를 따로 센다.
        "judged": verdicts["sufficiency_confirmed"] + verdicts["shortfall_confirmed"]
                  + verdicts["undetermined"],
        "median_elapsed_s": _median_elapsed_s(),
    }


def _median_elapsed_s() -> float:
    """배치 실행 기록의 건당 소요 시간 중앙값. 분석 방법 페이지가 인용한다."""
    path = ROOT / "eval/results/cohort_52_batch_progress.json"
    if not path.exists():
        return 0.0
    runs = json.loads(path.read_text(encoding="utf-8")).get("runs", {})
    values = [r["elapsed_s"] for r in runs.values()
              if isinstance(r, dict) and r.get("status") == "done" and r.get("elapsed_s")]
    return statistics.median(values) if values else 0.0


# 한 번 철회한 주장은 저장소 **어디에도** 다시 나타나면 안 된다.
# 이 검사가 생긴 이유: P4가 "점검 대상 파일 목록"만 보던 탓에,
# templates/home.html은 고쳐 놓고 레거시 랜딩(frontend/home.html)이
# `/home-preview`로 **무효 판정된 수치를 계속 서빙**하고 있었다
# (DEFECT_LOG.md D-127). 목록 방식은 새 파일이 생기면 자동으로 사각지대가
# 되므로, 금지 문자열을 트리 전체에서 찾는 쪽으로 바꾼다.
_RETRACTED_CLAIMS = {
    "12/12·23/23": "D-101 placeholder accession - 무효 연결률",
    "23/23=100%": "D-101 - 같은 무효 연결률",
    "독립 블라인드 재검증": "D-101 - run_blind_pilot은 재실행하지 않는다",
    # 방금 철회한 문장이 가장 되살아나기 쉽다 - 누가 §1을 다시 쓰면 이
    # 표현이 자연스럽게 나온다.
    "모든 수치는 `python -m scripts.audit_patterns`로": "D-128 - P4는 일부 수치만 검사한다",
    "키 없이도 수집": "D-123 - 서버 경로는 승인 시점에 503으로 실패한다",
    "서로 다른 상용 모델": "D-010 - 같은 공급자의 두 모델이다",
}

# 문자열 하나로는 구분할 수 없는 것들. D-009가 그랬다 - 철회된 것은
# "3개사×2시점×6과제"라는 **표현**이 아니라 그걸 **72와 등치시킨 산수**다.
#   틀림: "72건 = 3개사×2시점×6과제"            (3x2x6=36이지 72가 아니다)
#   맞음: "72건(3개사 × 2시점 × 6과제 + 변형 36건)"  (36+36=72)
# 처음에는 "3개사 × 2시점 × 6과제 정밀"이라는 문자열을 등록했는데 공백·
# 꼬리말이 달라 D-009의 원문조차 못 잡았고(D-137), 공백을 지워 넓히니
# 이번엔 정상 용법 3곳을 잡았다. 금지 목록은 등록 전에 **원문으로 양성
# 시험 + 정상 용법으로 음성 시험**을 둘 다 해야 한다.
_RETRACTED_PATTERNS = {
    re.compile(r"72건[^\n]{0,40}?3개사\s*[×x]\s*2시점\s*[×x]\s*6과제(?![^\n]{0,24}변형)"):
        "D-009 - 3x2x6=36이지 72가 아니다(72 = 기본 36 + 변형 36)",
}


# "2026-12-14까지 23/23=100%로 적혀 있었다"처럼 철회 사실을 **설명하는**
# 문장은 잡으면 안 된다. 그런 기록까지 금지하면 왜 철회했는지를 쓸 수 없다.
#
# 역사 기록으로 인정하는 조건은 **명시적 결함 ID 참조**(D-101 같은)뿐이다.
# 처음에는 "무효"/"철회" 같은 흔한 단어를 400자 창에서 찾았는데, 심사용
# 페이지가 "무효 사례 없음" 같은 표현을 자연스럽게 쓰면 검사가 통째로
# 무력화됐다 - 실제로 랜딩에 철회 수치를 되살리고 "무효" 한 단어를 같은
# 블록에 넣으니 통과했다(DEFECT_LOG.md D-131).
#
# 단어 경계는 쓰지 않는다. 한 번 넣었다가 소스에 **실제 백스페이스
# 문자(0x08)**로 들어가 정규식이 아무것도 매치하지 못했고, 그 결과 모든
# 역사 기록이 위반으로 잡혔다. 더 나쁜 건 그 상태로 돌린 우회 시험이
# "막혔다"로 보였다는 점이다 - 전부 잡고 있었으니 당연히 막힌다.
# 올바른 이유로 통과하는지 보려면 **음성 대조군**(정상 통과해야 하는
# 입력)이 반드시 필요하다(DEFECT_LOG.md D-133, P5).
# 앞에 영문자가 붙은 것(USD-150, BOND-202)은 결함 ID가 아니다. 경계가
# 없을 때 랜딩에 철회 수치를 되살리고 "평균 USD-150 백만"을 같은 블록에
# 넣으면 통과했다(DEFECT_LOG.md D-136).
_HISTORICAL_REF_RE = re.compile("(?<![A-Za-z])D-[0-9]{3}")
_CONTEXT_CHARS = 200


def check_retracted() -> int:
    """철회된 주장이 **주장으로서** 되살아났는지 트리 전체에서 본다."""
    found = []
    for pattern in ("frontend/**/*.html", "frontend/**/*.js", "*.md", "eval/**/*.md"):
        for path in ROOT.glob(pattern):
            if ".venv" in path.parts or path.name == "DEFECT_LOG.md":
                continue  # 대장은 "무엇을 철회했는지"가 본문이라 통째로 예외
            text = path.read_text(encoding="utf-8", errors="replace")
            hits: list[tuple[int, str, str]] = []
            for claim, why in _RETRACTED_CLAIMS.items():
                start = 0
                while (i := text.find(claim, start)) != -1:
                    start = i + len(claim)
                    hits.append((i, claim, why))
            for pattern, why in _RETRACTED_PATTERNS.items():
                for m in pattern.finditer(text):
                    hits.append((m.start(), m.group(0)[:40], why))

            for i, shown, why in hits:
                window = text[max(0, i - _CONTEXT_CHARS): i + _CONTEXT_CHARS]
                if _HISTORICAL_REF_RE.search(window):
                    continue  # 철회를 설명하는 문장
                rel = path.relative_to(ROOT).as_posix()
                line = text.count(chr(10), 0, i) + 1
                found.append(f"{rel}:{line} \"{shown}\" - {why}")
    return _fail(found, "철회된 주장이 되살아나지 않음")


def check_requirements_ascii() -> int:
    """requirements 파일에 비ASCII가 없는지.

    pip은 requirements를 **로케일 인코딩**으로 읽는다. 한글 주석이 한 줄만
    있어도 한글 Windows(cp949)에서 `pip install -r requirements.txt`가
    UnicodeDecodeError로 죽는다 - 심사위원이 가장 먼저 치는 명령이다.

    가장 아픈 건 이게 **uvloop 주석 때문에 터졌다**는 것이다. "환경 마커가
    없으면 심사위원이 Windows에서 pip install조차 실패한다"고 한글로 적어
    둔 그 경고가, 한글이라서 같은 실패를 일으켰다(DEFECT_LOG.md D-144).
    설명은 영문 ASCII로 쓰고 자세한 사정은 DEFECT_LOG의 결함 ID로 넘긴다.
    """
    bad = []
    for req in sorted(ROOT.glob("requirements*.txt")):
        for lineno, line in enumerate(req.read_text(encoding="utf-8").splitlines(), 1):
            if any(ord(ch) > 127 for ch in line):
                bad.append(f"{req.name}:{lineno} 비ASCII - cp949에서 pip install이 죽는다")
    return _fail(bad, "requirements가 ASCII 전용")


def check_declared_deps() -> int:
    """테스트가 import하는 서드파티가 requirements에 선언돼 있는지.

    P2의 한 갈래인데 **로컬에서는 절대 안 잡힌다**. 내 venv에 깔려 있으면
    테스트가 통과하고, CI에서만 ModuleNotFoundError로 터진다. 실제로
    `pypdf`가 그랬다 - 메모 PDF 테스트 3개를 추가하면서 선언을 빠뜨렸고,
    내가 돌린 "CI 재현"조차 **같은 venv를 썼기 때문에** 못 잡았다
    (환경변수와 네트워크만 재현했지 의존성 집합은 재현하지 않았다).
    uvloop(D-001)의 정확한 거울상이다 - 그쪽은 선언됐지만 미설치,
    이쪽은 설치됐지만 미선언.
    """
    declared = set()
    for req in ROOT.glob("requirements*.txt"):
        for line in req.read_text(encoding="utf-8").splitlines():
            name = line.split("#")[0].split(";")[0].strip()
            if name:
                declared.add(name.split("==")[0].split(">=")[0].split("[")[0].strip().lower())

    stdlib = set(sys.stdlib_module_names)
    local = {"app", "eval", "scripts", "tests", "conftest"}
    missing = []
    for path in sorted((ROOT / "tests").rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module.split(".")[0]]
            for mod in names:
                if mod in stdlib or mod in local or mod.startswith("_"):
                    continue
                if mod.lower() not in declared:
                    missing.append(f"{path.name}: '{mod}' - requirements에 없다(CI에서만 터진다)")
    return _fail(sorted(set(missing)), "테스트 의존성이 전부 선언됨")


def check_p4() -> int:
    """화면에 박힌 숫자가 실측과 맞는지."""
    t = _measure()
    home = (ROOT / "frontend/templates/home.html").read_text(encoding="utf-8")
    val = (ROOT / "frontend/templates/validation.html").read_text(encoding="utf-8")

    expected = [
        (home, f"{t['saved']}개사", "home.html 공통 경로 발행사 수"),
        (home, f"미국 {t['saved_us']} · 한국 {t['saved_kr']}", "home.html 미국/한국 분할"),
        (home, f"{t['labels']}건", "home.html 정답셋 라벨 수"),
        (home, f"{t['resolved_with_acc']}/{t['resolved_items']}", "home.html 확정 근거 접수번호 연결"),
        (val, f"89건(미국 {t['saved_us']} · <strong>한국 {t['saved_kr']}</strong>)"
              if t["saved"] == 89 else f"미국 {t['saved_us']}", "validation.html 저장 결과 분할"),
        (val, f"충족확정 {t['cohort_confirmed']} · 부족확정 {t['cohort_shortfall']}",
         "validation.html 52개사 코호트 판정"),
    ]
    ver = (ROOT / "VERIFICATION.md").read_text(encoding="utf-8")
    expected += [
        (ver, f"**{t['saved']}개사** (미국 {t['saved_us']} · 한국 {t['saved_kr']})",
         "VERIFICATION 공통 경로 분할"),
        (ver, f"| 충족확정 | {t['v_confirmed']}건 |", "VERIFICATION 충족확정"),
        (ver, f"| 부족확정 | {t['v_shortfall']}건 |", "VERIFICATION 부족확정"),
        (ver, f"충족확정 {t['cohort_confirmed']} · 부족확정 {t['cohort_shortfall']}(RCL) · "
              f"미결 {t['cohort_undetermined']}", "VERIFICATION 52개사 코호트"),
        (ver, f"| 미결 | {t['v_undetermined']}건 |", "VERIFICATION 미결"),
        (ver, f"| 미실행 | {t['v_not_run']}건 |", "VERIFICATION 미실행"),
        (ver, f"미실행 {t['cohort_not_run']}(XOM", "VERIFICATION 코호트 미실행"),
        (ver, f"| 등록된 라벨 | {t['labels']}건", "VERIFICATION 정답셋 라벨"),
        # README도 실측값을 본문에 인용한다 - 대상 파일 목록에서 빠져 있었다.
        ((ROOT / "README.md").read_text(encoding="utf-8"),
         f"저장된 {t['saved']}건 중 {t['no_accession']}건은 접수번호가",
         "README 접수번호 전무 건수"),
        (ver, f"| 그중 real_call | {t['real_call']}건 |", "VERIFICATION real_call"),
    ]
    bad = [f"{label}: 실측과 맞는 문구를 찾지 못함" for src, needle, label in expected
           if needle not in src]

    # 검증 결과 페이지의 숫자판도 태그로 갈라져 있다("33<span>건</span>").
    val_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", val))
    for needle, label in [
        (f"{t['labels']}건 지금까지 등록", "validation 정답셋 등록 건수"),
        (f"{t['real_call']}건 그중 실제 공시로 실행", "validation 실제 공시 실행 건수"),
        (f"{t['resolved_with_acc']}/{t['resolved_items']} 조사로 확정된 근거의 공시 원문 연결",
         "validation 접수번호 연결"),
        (f"{t['median_elapsed_s']:.1f}초 발행사 한 곳당 소요 시간 중앙값",
         "validation 건당 소요 시간 중앙값"),
    ]:
        if needle not in val_text:
            bad.append(f"{label}: 실측과 맞는 문구를 찾지 못함(기대: {needle})")

    # 분석 방법 페이지는 숫자와 단위가 태그로 갈라져 있어("87<span>개사</span>")
    # 원문 문자열 검색이 안 듣는다 - 태그를 걷어낸 뒤 평문으로 대조한다.
    meth = (ROOT / "frontend/templates/methodology.html").read_text(encoding="utf-8")
    meth_text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", meth))
    for needle, label in [
        # 같은 수가 제목과 숫자판 두 곳에 나온다 - 한 군데만 고쳐도 통과하면
        # 검사가 아니다(교란 시험으로 실제로 확인: 숫자판만 88로 바꿨는데
        # 제목의 "87개사"에 걸려 통과했다). 두 위치를 각각 짚는다.
        (f"{t['judged']}개사를", "methodology 판정 완료 수(제목)"),
        (f"{t['judged']}개사 판정 완료", "methodology 판정 완료 수(숫자판)"),
        (f"{t['v_confirmed']} · {t['v_shortfall']} · {t['v_undetermined']}",
         "methodology 판정 분포"),
        (f"{t['resolved_with_acc']}/{t['resolved_items']}", "methodology 접수번호 연결"),
        (f"{t['median_elapsed_s']:.1f}초", "methodology 건당 소요 시간 중앙값"),
    ]:
        if needle not in meth_text:
            bad.append(f"{label}: 실측과 맞는 문구를 찾지 못함(기대: {needle})")
    print(f"    (실측: 저장 {t['saved']}건 = 미국 {t['saved_us']}·한국 {t['saved_kr']}, "
          f"카탈로그 {t['catalog']}, 라벨 {t['labels']}, "
          f"코호트 충족 {t['cohort_confirmed']}·부족 {t['cohort_shortfall']})")
    return _fail(bad, "P4 화면 수치가 실측과 일치")


def check_p5() -> int:
    """실패할 수 없는 테스트 — assert도 pytest.raises도 warning-as-error도 없는 것."""
    weak = []
    for p in sorted((ROOT / "tests").glob("*.py")):
        src = p.read_text(encoding="utf-8")
        lines = src.splitlines()
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name.startswith("test_")):
                continue
            body = "\n".join(lines[node.lineno - 1:node.end_lineno])
            has_assert = any(isinstance(n, ast.Assert) for n in ast.walk(node))
            # pytest.raises / warnings를 예외로 승격 / mock 호출 검증도
            # 모두 정당한 실패 경로다.
            has_other = any(k in body for k in (
                "pytest.raises", 'simplefilter("error")', "assert_called",
                "assert_not_called", "assert_awaited",
            ))
            if not has_assert and not has_other:
                weak.append(f"{p.name}::{node.name} - 실패할 경로가 없다")
    return _fail(weak, "P5 실패할 수 없는 테스트 없음")


def check_issuer_names() -> int:
    """문서가 종목코드와 함께 적은 회사명이 카탈로그와 맞는지.

    2026-12-16(D-172): VERIFICATION.md와 발표용 대시보드가 091700을
    "삼화페인트"로 적고 있었다. 공식 DART 등록부·카탈로그·저장된 상태
    파일은 전부 "파트론"이다(삼화페인트는 애초에 091700이 아니다).
    숫자가 아니라 **이름**이라 P4 수치 대조에 걸리지 않았고, 하필 발표
    대본의 대표 사례 셋 중 하나였다 — 심사위원 앞에서 다른 회사를
    말할 뻔했다.

    `010140(삼성중공업)`과 `삼성중공업(010140)` 두 표기를 다 본다."""
    idx = json.loads((ROOT / "eval/results/case_index.json").read_text(encoding="utf-8"))
    names = {t: (v.get("company") or "").strip()
             for t, v in idx.get("tickers", {}).items() if (v.get("company") or "").strip()}

    # 괄호 안이 회사명인지 설명인지 갈라야 한다. 실제로 문서에는
    # `004980(안내문 유지)`·`010140(접수번호·접수일 열 복원)`처럼 설명을
    # 단 표기가 흔하다 — 공백이나 가운뎃점이 있으면 설명으로 본다.
    # "Royal Caribbean"처럼 공백 있는 회사명은 놓치지만(거짓 음성),
    # 설명을 회사명으로 오인해 멀쩡한 문서를 고치게 만드는 쪽보다 낫다.
    looks_like_name = re.compile(r"^[가-힣A-Za-z][가-힣A-Za-z0-9.&-]{1,19}$")

    bad: list[str] = []
    for path in sorted(ROOT.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        pairs = [(m.group(1), m.group(2)) for m in re.finditer(r"(\d{6})\(([^)]{1,30})\)", text)]
        pairs += [(m.group(2), m.group(1)) for m in re.finditer(r"([가-힣A-Za-z][가-힣A-Za-z0-9.&-]{1,19})\((\d{6})\)", text)]
        for code, cited in pairs:
            cited = cited.strip()
            actual = names.get(code)
            # 카탈로그에 없는 코드는 판단하지 않는다(후보 목록 등 다른 맥락일 수 있음).
            if actual and looks_like_name.match(cited) and cited != actual:
                bad.append(f"{path.name}: {code}을 '{cited}'로 적었으나 카탈로그는 '{actual}'")

    label = "문서의 종목코드-회사명 짝이 카탈로그와 일치"
    if bad:
        print(f"  [FAIL] {label}")
        for b in sorted(set(bad)):
            print(f"    {b}")
        return len(set(bad))
    print(f"  [OK]   {label}")
    return 0


def check_js_render_arity() -> int:
    """인자를 받는 공용 렌더 함수가 빈 괄호로 불리는 곳이 없는지.

    2026-12-16(D-171): renderCommonResult가 전역 issuerState.common을
    직접 읽던 것에서 st를 받는 형태로 바뀔 때(/new-analysis에는 그 전역이
    없어서) account.js의 호출부만 `renderCommonResult()`로 남았다.
    /account "결과 열기"가 통째로 죽고 사용자에게 "Cannot read properties
    of undefined" 영어 원문이 그대로 떴는데, try/catch가 삼켜서 콘솔에는
    아무것도 안 찍혔다 — pageerror 수집으로도 안 잡힌다.

    `node --check`는 문법만 보므로 이런 인자 개수 불일치를 못 잡는다.
    정의부가 인자를 선언한 함수만 대상으로, 같은 디렉터리의 모든 호출을
    훑어 빈 괄호 호출을 찾는다."""
    static_dir = ROOT / "frontend/static"
    sources = {p: p.read_text(encoding="utf-8") for p in sorted(static_dir.glob("*.js"))}
    all_text = "\n".join(sources.values())

    # 정의부에 인자가 하나라도 있는 함수 이름만 모은다.
    needs_arg = {
        m.group(1) for m in re.finditer(r"\bfunction\s+(\w+)\s*\(\s*\w", all_text)
    }
    bad: list[str] = []
    for path, text in sources.items():
        for m in re.finditer(r"\b(\w+)\s*\(\s*\)", text):
            name = m.group(1)
            if name not in needs_arg:
                continue
            # 정의부 자신(`function f()`)은 위 정규식에 안 걸리지만,
            # 혹시 모를 중복 정의를 대비해 한 번 더 거른다.
            if re.search(rf"\bfunction\s+{re.escape(name)}\s*\(\s*\)", text):
                continue
            line = text[: m.start()].count("\n") + 1
            bad.append(f"{path.name}:{line} {name}() — 정의부는 인자를 받는다")

    label = "인자를 받는 렌더 함수가 빈 괄호로 불리지 않음"
    if bad:
        print(f"  [FAIL] {label}")
        for b in bad:
            print(f"    {b}")
        return len(bad)
    print(f"  [OK]   {label}")
    return 0


def main() -> int:
    print("DEFECT_LOG 1절 패턴 점검")
    # 하나가 예외로 죽어도 나머지는 반드시 돈다. 이전에는 합산식 한 줄이라
    # 앞 검사에서 예외가 나면 뒤 검사가 실행조차 되지 않았다 - cp949에서
    # P5가 걸리면 철회 검사가 통째로 침묵했다(DEFECT_LOG.md D-129).
    total = 0
    for check in (check_p1, check_p4, check_p5, check_retracted,
                  check_declared_deps, check_requirements_ascii,
                  check_js_render_arity, check_issuer_names):
        try:
            total += check()
        except Exception as exc:  # noqa: BLE001 - 점검기는 절대 멈추면 안 된다
            print(f"  [FAIL] {check.__name__} 실행 중 예외: {type(exc).__name__}: {exc}")
            total += 1
    if total:
        print(f"\n{total}건 발견 - DEFECT_LOG.md 2절에 등재하고 고칠 것.")
        return 1
    print("\n전부 통과.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
