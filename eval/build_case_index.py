"""/screen의 "전체 사례" 카탈로그에 쓰는 색인을 만든다 — 재호출 없이
조회 가능한 저장 결과를 한곳에서 찾을 수 있게(사용자 지침, 2026-12-06).
실행: .venv/bin/python eval/build_case_index.py (출력: eval/results/case_index.json)

겹치는 발행사(예: RRX·NDSN·ROP)는 한 ticker 아래 entries 배열에 실행
종류별로 각각 기록한다 — 날짜·검증 종류가 다르면 각각 별도 entry로
남겨 "어느 실행을 보고 있는지" 구분한다.
"""

import csv
import json
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
COHORT_DIR = ROOT.parent / "brink_cohort_52"  # 구 경로(저장소 바깥) — 하위호환용
_COHORT_CSV_IN_REPO = ROOT / "eval" / "cohort_52_derived" / "cohort.csv"
RESULTS_DIR = ROOT / "eval" / "results"
CASES_DIR = ROOT / "eval" / "cases"

sys.path.insert(0, str(ROOT))  # eval.run_blind_pilot을 모듈로 import하기 위함
from app.ingestion.edgar_client import EdgarClient  # noqa: E402 — 표시용 회사명 정규화(한 곳 정의)
from eval.run_blind_pilot import _CASE_TO_RUN  # noqa: E402 — 블라인드 재검증 등록 여부(라벨 집합)

# eval/cases/*.yaml의 issuer 필드는 사람이 읽는 전체 명칭이라(예: "국도화학
# (KukDo Chemical, 007690)") 카탈로그의 티커 키와 다르다 — 부분 문자열로
# 정규화한다(사용자 지침: "72건 정밀셋"이 실제 등록 사례 33건을 가리키게
# 하고, 카탈로그의 3행짜리 장식용 리스트와 혼동하지 않게 함, 2026-12-06).
_ISSUER_TO_TICKER = [
    (re.compile(r"\bRRX\b"), "RRX", "Regal Rexnord Corporation", "미국·SEC EDGAR"),
    (re.compile(r"007690"), "007690", "국도화학 (KukDo Chemical)", "국내·OpenDART"),
    (re.compile(r"\bTUP\b|Tupperware"), "TUP", "Tupperware Brands", "미국·SEC EDGAR"),
]


def _normalize_issuer(issuer_field: str) -> tuple[str, str, str] | None:
    for pattern, ticker, company, market in _ISSUER_TO_TICKER:
        if pattern.search(issuer_field):
            return ticker, company, market
    return None

# 부채 증감 검증 1차(XBRL 확장 후 최종) + 공시 주석 보완 2차 — real 실행
# 결과(eval/results/roll_forward/*.txt)에서 확인한 값을 그대로 옮긴다.
ROLL_FORWARD_RESULTS = {
    "RRX": {"classification": "match", "pct": 0.74, "source": "xbrl"},
    "DUK": {"classification": "match", "pct": 0.35, "source": "xbrl"},
    "CHTR": {"classification": "match", "pct": 0.14, "source": "xbrl"},
    "PFE": {"classification": "match", "pct": 0.92, "source": "xbrl"},
    "NEE": {"classification": "match", "pct": 0.54, "source": "xbrl"},
    "NDSN": {"classification": "match", "pct": 0.69, "source": "xbrl"},
    "HCA": {"classification": "mismatch", "pct": 5.70, "source": "xbrl", "note": "비유동 장기부채 합계만 비교(유동성 대체분 미보고)"},
    "WMB": {"classification": "verification_impossible", "source": "filing_text", "note": "모회사·보증 자회사 현금흐름표가 섞여 검색이 자회사 쪽을 집어옴"},
    "ROP": {"classification": "verification_impossible", "source": "filing_text", "note": "증감 구성요소(발행·상환) 집계 공시 없음"},
    "CCL": {"classification": "verification_impossible", "source": "filing_text"},
    "RCL": {"classification": "verification_impossible", "source": "filing_text"},
    "NCLH": {"classification": "verification_impossible", "source": "filing_text"},
    "AAL": {"classification": "verification_impossible", "source": "filing_text"},
    "VZ": {"classification": "verification_impossible", "source": "filing_text"},
}

# Recall@5 측정에 쓴 8개 티커(사전 등록: eval/RECALL5_PILOT.md) — 검색
# 전용(비용 없음) 또는 검색+추출 둘 다 real로 실행.
RECALL5_TESTED = {"RRX", "DUK", "CHTR", "DIS", "PFE", "WMB", "NEE", "MAR"}

# 72건 정밀 평가셋 — fixture/합성 기반(실제 공시 분석과 구분해 표시).
def _load_precision_set() -> dict:
    """eval/cases/*.yaml을 직접 읽어 "72건 정밀 평가셋"의 실제 등록 현황을
    계산한다 — 이전에는 이 자리에 3개 발행사 이름만 나열한 장식용
    리스트(PRECISION_SET)가 있었는데, "72건 중 3건만 등록됐고 전부
    fixture"라고 잘못 읽힐 위험이 있었다(실제로 2026-12-06 사용자가 이
    혼동을 지적함) — 등록된 개별 사례(issuer×시점×과제) 수는 33건이고
    그중 26건이 실제 공시 real_call이다. eval/cases/README.md(14차 갱신)가
    1차 자료이며, 이 함수는 그 수치를 화면에서도 재검증 없이 그대로
    보여주기 위해 YAML을 직접 센다(하드코딩 복붙으로 다시 어긋나지 않게)."""
    per_issuer: dict[str, dict] = {}
    # 키는 각 YAML의 verified_via 리터럴 값 그대로(eval/cases/README.md
    # 스키마: real_call|fixture|synthetic_stress_test|both) — "synthetic"으로
    # 줄여 쓰면 실제 값과 안 맞아 집계가 조용히 어긋난다(처음 구현에서
    # 실제로 겪음, 2026-12-06).
    totals = {"registered": 0, "real_call": 0, "fixture": 0, "synthetic_stress_test": 0, "both": 0}
    blind_case_ids = set(_CASE_TO_RUN.keys())

    for path in sorted(CASES_DIR.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not data or "case_id" not in data:
            continue
        resolved = _normalize_issuer(str(data.get("issuer", "")))
        if resolved is None:
            continue
        ticker, company, market = resolved
        bucket = per_issuer.setdefault(ticker, {
            "ticker": ticker, "company": company, "market": market,
            "registered": 0, "real_call": 0, "fixture": 0, "synthetic_stress_test": 0, "both": 0, "blind_verified": 0,
            "tasks": set(), "representative_verdict": None, "_verdict_rank": -1,
        })
        verified_via = data.get("verified_via", "fixture")
        bucket["registered"] += 1
        bucket[verified_via] = bucket.get(verified_via, 0) + 1
        bucket["tasks"].add(data.get("task"))
        totals["registered"] += 1
        totals[verified_via] = totals.get(verified_via, 0) + 1
        if data["case_id"] in blind_case_ids:
            bucket["blind_verified"] += 1

        # 고도화(분석 사례 페이지 3상태 통일, 2026-12-13) — dedicated_demo
        # 이슈어(RRX·국도화학·Tupperware)는 common_pilot처럼 단일 저장
        # 실행 결과가 없어 디렉터리 행에 판정 배지를 못 띄우고 있었다
        # ("전용 분석 화면 있음"이라는 별개 라벨로만 표시 — 사용자가 지적한
        # 바로 그 라벨). 이미 파싱 중인 eval/cases/*.yaml 자체가 각 사례의
        # label_status·expected_verdict를 갖고 있으므로(실측 ground truth,
        # 새로 지어내는 값 아님) 여기서 재사용한다.
        #
        # 우선순위가 필요한 이유(실측으로 확인): 많은 이슈어가 "조사 전"과
        # "조사 후" 두 체크포인트를 각각 별도 등록 사례로 갖고 있어(같은
        # real 실행의 서로 다른 단계), 단순히 "_base_"가 들었는지만 보면
        # RRX의 경우 rrx_base_pre_investigation_undetermined(조사 전,
        # undetermined)와 rrx_base_revolver_confirmed(조사 후,
        # sufficiency_confirmed)가 둘 다 "_base_"를 포함해 먼저 읽히는
        # 쪽이 이겨버린다 — 대표값은 항상 "조사 후 최종" 쪽이어야 한다.
        # pre_investigation·draft_dd_question(둘 다 "아직 확정 전" 체크
        # 포인트를 가리키는 명명 규칙)이 아닌 "_base_" 사례를 최우선으로
        # 하고, 그런 사례가 없는 이슈어(Tupperware — _base_ 파일 자체가
        # 없음)는 그 다음으로 pre_investigation·draft_dd_question이 아닌
        # 사례를 쓴다(Tupperware는 해당하는 모든 사례가 shortfall_confirmed
        # 로 일치해 어느 걸 골라도 결과가 같음, 실측 확인).
        expected_verdict = data.get("expected_verdict")
        if data.get("label_status") == "confirmed" and expected_verdict in {
            "sufficiency_confirmed", "shortfall_confirmed", "undetermined",
        }:
            case_id = data["case_id"]
            is_base = "_base_" in case_id
            is_checkpoint = "pre_investigation" in case_id or "draft_dd_question" in case_id
            rank = 3 if (is_base and not is_checkpoint) else 2 if is_base else 1 if not is_checkpoint else 0
            # 동점이면 먼저 읽힌 파일이 이겼는데(알파벳 순 — "8k_replay"처럼
            # 숫자로 시작하는 case_id가 글자보다 먼저 정렬돼 실제로 이 문제가
            # 났다, 2026-12-13 실측: Tupperware의 "8k_replay_restructuring"
            # 사례(G 자체를 계산하지 않는 시나리오라 expected_verdict=
            # undetermined)가 뒤에 오는 진짜 shortfall_confirmed 사례들보다
            # 먼저 읽혀 대표값을 undetermined로 잘못 고정시켰다). 매 시나리오
            # 이름을 일일이 배제 목록에 추가하는 대신, "동점이면 미결보다
            # 확정값을 우선"이라는 일반 규칙으로 해결 — undetermined는
            # 정의상 거의 항상 의도적인 중간/경계 시나리오이고, sufficiency_
            # confirmed·shortfall_confirmed는 실제 결론을 보여주는 사례다.
            better_tie = rank == bucket["_verdict_rank"] and expected_verdict != "undetermined" and bucket["representative_verdict"] == "undetermined"
            if rank > bucket["_verdict_rank"] or better_tie:
                bucket["representative_verdict"] = expected_verdict
                bucket["_verdict_rank"] = rank

    for bucket in per_issuer.values():
        bucket["tasks"] = sorted(t for t in bucket["tasks"] if t)
        bucket.pop("_verdict_rank", None)

    return {
        "target": 72,
        "registered": totals["registered"],
        "by_verification": {k: v for k, v in totals.items() if k != "registered"},
        "blind_verified": len(blind_case_ids),
        "source": "eval/cases/*.yaml (eval/cases/README.md 14차 갱신 기준)",
        "per_issuer": list(per_issuer.values()),
    }


def _load_pilot_result(path: Path) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))
    # 2026-12-06: eval/regenerate_pilot_result.py로 재생성한 파일은
    # {"state": desensitize_case_result(...), "run_metadata": {...}} 모양 —
    # 과거의 손실 있는 평평한 수동 덤프 형식과 둘 다 받아들인다.
    data = raw["state"] if "state" in raw and "run_metadata" in raw else raw
    return {
        "verdict": data.get("final_verdict"),
        "g_max": data.get("final_g_max_label") or data.get("final_g_max"),
        "terminal_reason": data.get("terminal_reason"), "cost_usd": data.get("cost_usd_used"),
        "resolved_resources": data.get("resolved_resources"),
        "run_metadata": raw.get("run_metadata"),
        # 고도화(2026-12-13) — 파일 최상위 "company"를 실제로 읽는다. 이전까지는
        # 이 루프가 _get(ticker)를 company 인자 없이 불러(실측 확인) NDSN 등
        # common_pilot 전용 티커의 회사명이 항상 빈 문자열로 남았었다(그래서
        # cases.js에 TICKER_COMPANY_OVERRIDES라는 하드코딩 보완 리스트가 따로
        # 있었음) — 근본 원인을 고친다.
        "company": raw.get("company", ""),
    }


def build() -> dict:
    tickers: dict[str, dict] = {}

    def _get(ticker: str, company: str = "") -> dict:
        # 회사명이 들어오는 경로가 셋(코호트 CSV·파일럿 저장 결과·정밀셋)이라
        # 진입점인 여기서 한 번만 정규화한다 — 호출부마다 따로 걸면 한 곳을
        # 빠뜨린다(2026-12-11 실제로 그랬다: 파일럿 쪽만 고쳤더니 코호트에서
        # 온 MAR "…INC /MD/", DIS "WALT DISNEY CO/"가 그대로 남았다).
        company = EdgarClient.normalize_company_name(company)
        if ticker not in tickers:
            # 고도화(분석 사례 페이지 국내/미국 분리, 2026-12-13) — market을
            # 여기서 한 번만 계산해 둔다. "티커가 전부 숫자인가"는 이미
            # cases.js의 DEDICATED_DEMO_TAB(007690)이 쓰던 것과 같은 규칙 —
            # 새로 발명한 구분이 아니라 기존 암묵 규칙을 명시적 필드로 승격.
            market = "kr-dart" if ticker.isdigit() else "us-gaap"
            tickers[ticker] = {"ticker": ticker, "company": company, "market": market, "entries": []}
        elif company and not tickers[ticker]["company"]:
            tickers[ticker]["company"] = company
        return tickers[ticker]

    # 1) 52개사 코호트 — 자료 확보 기본 레이어.
    #
    # 2026-12-14 — 저장소 **안**의 사본을 우선 쓴다. 이전에는 저장소
    # 바깥(`../brink_cohort_52/data/cohort.csv`)만 봤는데, 그 디렉터리는
    # git에 없어서 clone한 환경에서는 조용히 건너뛰어졌다 — 색인을
    # 재생성하면 cohort_data 엔트리가 전부 사라지는데 에러도 안 난다.
    # CI에서 test_build_case_index가 깨지며 드러났지만, 본질은 테스트
    # 문제가 아니라 **재현성 결함**이었다(같은 스크립트가 환경에 따라 다른
    # 색인을 만든다). 원자료가 10KB 공개 데이터(티커·CIK·공시번호)라
    # 저장소에 그대로 넣는 것이 가장 단순한 해결이다.
    cohort_csv = _COHORT_CSV_IN_REPO
    if not cohort_csv.exists():
        cohort_csv = COHORT_DIR / "data" / "cohort.csv"  # 구 경로 하위호환
    if cohort_csv.exists():
        with cohort_csv.open(encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                t = _get(row["ticker"], row.get("company", ""))
                t["entries"].append({
                    "type": "cohort_data", "status": "자료 확보", "label": "52개사 코호트 — XBRL 원자료만 확보(Brink 미실행)",
                    "fiscal_year_end": row.get("fiscal_year_end"), "accession": row.get("accession") or None,
                    "source": "brink_cohort_52/data/cohort.csv",
                })

    # 2) Recall@5 측정 — 검색(일부는 추출까지) real 실행.
    for ticker in RECALL5_TESTED:
        t = _get(ticker)
        t["entries"].append({
            "type": "recall5", "status": "완료", "label": "Recall@5 검색 적중 측정(일부 추출 정확도 포함)",
            "source": "eval/results/recall5/recall5_final.json",
        })

    # 3) 부채 증감 검증 — XBRL 1차 + 공시 주석 보완 2차.
    for ticker, info in ROLL_FORWARD_RESULTS.items():
        t = _get(ticker)
        label = {"match": "부채 증감 검증 — 일치", "mismatch": "부채 증감 검증 — 불일치(범위 제한 있음)",
                 "verification_impossible": "부채 증감 검증 — 검증 불가"}[info["classification"]]
        t["entries"].append({
            "type": "roll_forward", "status": "완료", "label": label,
            "classification": info["classification"], "pct_of_beginning": info.get("pct"),
            "note": info.get("note"), "verification_source": info["source"],
            "source": "eval/results/roll_forward/",
        })

    # 4) 공통 EDGAR 경로 5개사 블라인드 파일럿 — 전체 분석(discover_facilities+
    # investigate+falsify_conclusion) real 실행 완료, 결과 JSON 그대로 보유.
    pilot_dir = RESULTS_DIR / "new_issuer_pilot"
    if pilot_dir.exists():
        for path in sorted(pilot_dir.glob("*.json")):
            ticker = path.stem
            result = _load_pilot_result(path)
            t = _get(ticker, result.get("company", ""))
            t["entries"].append({
                "type": "common_pilot", "status": "완료", "label": "공통 EDGAR 경로 — 전체 분석(신규 발행사 블라인드 파일럿)",
                "verdict": result["verdict"], "g_max": result["g_max"], "terminal_reason": result["terminal_reason"],
                "cost_usd": result["cost_usd"], "resolved_resources": result["resolved_resources"],
                "source": f"eval/results/new_issuer_pilot/{path.name}",
                "run_metadata": result.get("run_metadata"),
                # 고도화(2026-12-13) — 실제 run_metadata의 as_of/tau를 쓰도록 수정.
                # 예전엔 "2026-12-03" 하드코딩이라, 그 뒤에 추가된 파일(예: 한국
                # 발행사 배치, as_of=2026-12-08)의 "다시 분석" 프리필이 실제 실행
                # 조건과 어긋났다 — run_metadata 없는 과거 파일만 기존값 폴백.
                "rerun_inputs": {
                    "ticker": ticker, "market": t["market"],
                    "as_of": (result.get("run_metadata") or {}).get("as_of", "2026-12-03"),
                    "tau": (result.get("run_metadata") or {}).get("tau", 0.0),
                },
            })

    # 5) 72건 정밀 평가셋 — eval/cases/*.yaml 실측(target/registered/real_call/
    # fixture/synthetic/both/blind_verified 전부 분리). RRX·국도화학·TUP은
    # "자료 확보"(cohort_data)·"부채 증감 검증"(roll_forward)과는 완전히
    # 별개로, 전용 탭이 공통 graph.py 파이프라인을 curated 후보로 실행한
    # 전체 분석 이력이다 — 이 entry가 빠져 있으면 RRX가 "Brink 미실행"
    # (cohort_data)과 "검증완료"(roll_forward, 좁은 단일 체크)만 보여
    # 모순처럼 읽힌다(2026-12-06 사용자 지적). 아래에서 명시적으로 추가한다.
    precision_set = _load_precision_set()
    for issuer in precision_set["per_issuer"]:
        t = _get(issuer["ticker"], issuer["company"])
        t["entries"].append({
            "type": "dedicated_demo",
            "status": "완료",
            "label": (
                f"전용 데모 탭 — 공통 파이프라인 전체 분석({issuer['registered']}건 등록, "
                f"{issuer['blind_verified']}건 블라인드 재검증 완료)"
            ),
            "scope_note": (
                "cohort_data(자료 확보만)·roll_forward(부채 증감 검증 단일 체크)와"
                " 별개 — investigate/falsify_conclusion/sweep_debt_like 등 전체"
                " 분석 과제를 covered(아래 tasks)."
            ),
            "registered": issuer["registered"], "real_call": issuer["real_call"],
            "fixture": issuer["fixture"], "blind_verified": issuer["blind_verified"],
            "tasks": issuer["tasks"],
            # 고도화(2026-12-13) — eval/cases/*.yaml의 실측 label_status=
            # confirmed 사례에서 가져온 판정(날조 아님, 위 _load_precision_set
            # 주석 참고). 디렉터리 행이 "전용 분석 화면 있음" 대신 실제
            # 3상태 배지를 띄울 수 있게 한다.
            "verdict": issuer.get("representative_verdict"),
            "source": "eval/cases/*.yaml + eval/run_blind_pilot.py",
        })

    cases = {"tickers": tickers, "precision_set": precision_set}
    return cases


if __name__ == "__main__":
    index = build()
    out_path = RESULTS_DIR / "case_index.json"
    out_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    ps = index["precision_set"]
    print(
        f"wrote {out_path} — {len(index['tickers'])} unique issuers, "
        f"72건 정밀셋: {ps['registered']}/72 등록(real_call {ps['by_verification']['real_call']}, "
        f"blind_verified {ps['blind_verified']})"
    )
