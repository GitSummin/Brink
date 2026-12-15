"""52개사 코호트 — 공통 파이프라인(discover_facilities+investigate) 배치
러너. Stage B-4(2026-12-09): resume(이미 끝난 티커 건너뜀)·dedup(한 실행
안에서 같은 티커 재실행 안 함)·비용 추적(배치 자체 상한 + 기존 서버 전역
일일 예산 둘 다 확인)을 갖춘 배치 인프라 — 지금까지 이런 배치 러너 자체가
없었다(eval/run_pilot.py는 채점 로직만 재생, 실제 파이프라인 실행 없음).

기본은 --rehearse(리허설) 모드: 실제 Claude 호출을 전혀 하지 않고, 무료
조회(CIK 해석, 기존 저장 결과 확인)만으로 "실행하면 무엇이 일어날지"를
보여준다 — 이미 몇 개가 끝났는지, 몇 개가 새로 실행돼야 하는지, 과거
실측 비용(new_issuer_pilot 6개사 평균)으로 추정한 총 비용 범위까지.

실제 유료 실행은 --execute 플래그 + --max-spend(이 배치 자체의 상한,
USD) + --max-retries(건당 재시도 횟수, 기본 1)를 명시해야만 동작한다 —
기본값 없음(실수로 과금 실행되는 걸 막기 위해 의도적으로 필수 인자).

2026-12-14 — 근거 저장 버그 수정 + 범용화. 이전까지 execute()는 실제
전체 상태(result.state)를 받아놓고도 진행 파일(cohort_52_batch_progress.json)
에는 판정 요약만 추려 썼다 — eval/results/new_issuer_pilot/<ticker>.json
에는 전혀 저장하지 않았다(45개사가 "판정만 있고 근거 없음"이 된 바로 그
버그). 이제 성공 시 전체 상태를 바로 그 파일에 저장한다. 또한:
- _has_full_evidence(ticker): "판정만 있음"과 "근거까지 있음"을 구분 —
  --upgrade-evidence-only 모드가 이걸로 재실행 대상을 고른다(기존
  _already_has_common_pilot_result는 판정만 있어도 건너뛰므로 그대로
  쓰면 45개사를 전부 건너뛰게 된다).
- --tickers-file: 고정된 52개사 CSV 대신 임의 티커 목록(한 줄에 하나)을
  받는다 — 신규 발행사 확장용. 생략하면 기존 동작 그대로.
"""

from __future__ import annotations

import argparse
import csv
import json
import time
from datetime import date, datetime, timezone
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LABELS_CSV = _REPO_ROOT / "eval" / "cohort_52_derived" / "labels_recomputed.csv"
_CASE_INDEX = _REPO_ROOT / "eval" / "results" / "case_index.json"
_PROGRESS_FILE = _REPO_ROOT / "eval" / "results" / "cohort_52_batch_progress.json"
_NEW_ISSUER_PILOT_DIR = _REPO_ROOT / "eval" / "results" / "new_issuer_pilot"

# new_issuer_pilot의 실측 cost_usd 6건(2026-12-06) — 티커당 평균 비용 추정에 사용.
_HISTORICAL_COSTS = [0.025097, 0.024234, 0.005236, 0.0, 0.024234002, 0.005236]  # STZ/NDSN/AOS/DBD/ROP/FLS 순서 무관, 그대로 평균만


def _market_for_ticker(ticker: str) -> str:
    """2026-12-14 — 시장 판별. 이 러너는 지금까지 미국 전용이었다:
    edgar.get_cik_for_ticker()를 fail-fast로 부르고 start_case()에
    market=을 넘기지 않아, 한국 종목코드(6자리 숫자)를 --tickers-file로
    주면 전부 "Ticker not found in SEC EDGAR company list"로 실패 기록만
    남았다(신규 발행사 확장에 한국 10여 개사를 포함하기로 한 계획과
    정면으로 어긋남). DART 종목코드는 6자리 숫자, SEC 티커는 영문이라
    모양만으로 안전하게 갈라진다."""
    return "kr-dart" if ticker.isdigit() and len(ticker) == 6 else "us-gaap"


def _load_cohort_tickers(tickers_file: str | None = None) -> list[str]:
    if tickers_file:
        # utf-8-sig — Windows 메모장으로 만든 목록은 BOM이 붙어 첫 티커가
        # "﻿MSFT"가 된다(아래 _LABELS_CSV는 이미 이렇게 읽고 있었다).
        with open(tickers_file, encoding="utf-8-sig") as f:
            return [line.strip() for line in f if line.strip() and not line.strip().startswith("#")]
    with open(_LABELS_CSV, encoding="utf-8-sig") as f:
        return [row["ticker"] for row in csv.DictReader(f)]


def _already_has_common_pilot_result(ticker: str) -> bool:
    if not _CASE_INDEX.exists():
        return False
    data = json.loads(_CASE_INDEX.read_text(encoding="utf-8"))
    entries = data.get("tickers", {}).get(ticker, {}).get("entries", [])
    return any(e["type"] in ("common_pilot", "dedicated_demo") for e in entries)


def _has_full_evidence(ticker: str) -> bool:
    """"판정만 있음"이 아니라 "근거(D·현금·근거표·trace)까지 저장돼
    있음"을 확인한다 — frontend/static/analysis-common.js의
    hasStoredEvidence()가 클라이언트에서 쓰는 것과 정확히 같은 기준
    (state.d_value가 있는지)을 서버 쪽에서도 재사용한다(새 기준을
    만들지 않음)."""
    path = _NEW_ISSUER_PILOT_DIR / f"{ticker.upper()}.json"
    if not path.exists():
        return False
    raw = json.loads(path.read_text(encoding="utf-8"))
    state = raw.get("state", raw)  # 구 평평한 형식 하위호환(build_case_index.py와 동일 관례)
    return state.get("d_value") is not None


def _resolve_company_name(ticker: str) -> str:
    """시장에 맞는 공개 getter로 정식 회사명을 얻는다. 어떤 이유로든
    실패하면 빈 문자열 — 회사명 하나 때문에 배치가 깨지면 안 된다(저장
    결과의 본체는 판정·근거이고, 빈 이름은 기존 동작과 같다)."""
    try:
        if _market_for_ticker(ticker) == "kr-dart":
            return _opendart().get_corp_name_for_stock_code(ticker)
        from app.ingestion.edgar_client import EdgarClient

        return EdgarClient().get_company_name_for_ticker(ticker)
    except Exception:  # noqa: BLE001 — 위 독스트링 참고
        return ""


def _save_full_result(ticker: str, state: dict, *, as_of: date, tau: float, source_label: str) -> None:
    """eval/results/new_issuer_pilot/<ticker>.json에 {"state", "run_metadata",
    "company"} 모양으로 저장한다 — case_catalog_saved_result_endpoint
    (app/api/routes_cases.py)가 돌려주는 것과 동일 직렬화를 거쳐야 화면·
    PDF가 기존 저장 결과와 같은 코드 경로로 렌더링된다."""
    from app.api.serialization import desensitize_case_result
    from app.api.templating import COMMIT

    _NEW_ISSUER_PILOT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "state": desensitize_case_result(state),
        "run_metadata": {
            "as_of": as_of.isoformat(), "tau": tau,
            "generated_at": datetime.now(timezone.utc).isoformat(), "commit": COMMIT,
            "source": source_label,
        },
        # 2026-12-14 — 이전까지 여기를 빈 문자열로 남겼고("공개 getter가
        # 없다"는 이유), 그 결과 카탈로그 화면에서 회사명이 안 보이고 이름
        # 검색도 안 됐다(프런트엔드의 TICKER_COMPANY_OVERRIDES 하드코딩이
        # 그 임시 보완이었다). 이제 두 클라이언트에 추가한 공개 getter로
        # 실제 이름을 채운다 — 둘 다 이미 디스크 캐시된 맵을 재사용하므로
        # 추가 네트워크 호출이 없다.
        "company": _resolve_company_name(ticker),
    }
    path = _NEW_ISSUER_PILOT_DIR / f"{ticker.upper()}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def _load_progress() -> dict:
    if _PROGRESS_FILE.exists():
        return json.loads(_PROGRESS_FILE.read_text(encoding="utf-8"))
    return {"runs": {}}


def _save_progress(progress: dict) -> None:
    _PROGRESS_FILE.write_text(json.dumps(progress, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


_opendart_client = None


def _opendart():
    """OpenDartClient는 생성 시점에 API 키를 요구하므로(키 없으면 즉시
    예외) 한국 티커가 실제로 나왔을 때만 늦게 만든다 — 미국 전용 실행에
    OPENDART_API_KEY를 요구하지 않기 위함."""
    global _opendart_client
    if _opendart_client is None:
        from app.ingestion.opendart_client import OpenDartClient

        _opendart_client = OpenDartClient()
    return _opendart_client


def rehearse(tickers_file: str | None = None, upgrade_evidence_only: bool = False) -> dict:
    """무료 — CIK/corp_code 해석 + 기존 결과 확인만. Claude 호출 없음."""
    from app.ingestion.edgar_client import EdgarClient

    edgar = EdgarClient()
    tickers = _load_cohort_tickers(tickers_file)
    progress = _load_progress()
    skip_check = _has_full_evidence if upgrade_evidence_only else _already_has_common_pilot_result

    already_done, needs_run, cik_resolve_failed = [], [], []
    for t in tickers:
        # upgrade_evidence_only 모드에서는 진행 파일의 과거 "done"을 신뢰하지
        # 않는다 — 그 "done"은 근거를 저장하지 않던(버그 있던) 과거 실행의
        # 흔적이라, 지금 알고 싶은 건 그게 아니라 "근거가 실제로 있는가"다.
        if not upgrade_evidence_only and t in progress["runs"] and progress["runs"][t].get("status") == "done":
            already_done.append(t)
            continue
        if skip_check(t):
            already_done.append(t)
            continue
        try:
            market = _market_for_ticker(t)
            issuer_ref = (
                _opendart().get_corp_code_for_stock_code(t) if market == "kr-dart"
                else edgar.get_cik_for_ticker(t)
            )
            needs_run.append({"ticker": t, "cik": issuer_ref, "market": market})
        except Exception as exc:  # noqa: BLE001 — rehearsal reports this, never raises
            cik_resolve_failed.append({"ticker": t, "error": str(exc)})

    avg_cost = sum(_HISTORICAL_COSTS) / len(_HISTORICAL_COSTS)
    n = len(needs_run)
    return {
        "mode": "rehearsal (no Claude calls made)",
        "total_cohort_size": len(tickers),
        "already_done": len(already_done), "already_done_tickers": already_done,
        "needs_fresh_run": n, "needs_fresh_run_tickers": [r["ticker"] for r in needs_run],
        "cik_resolve_failed": cik_resolve_failed,
        "cost_estimate_for_full_run": {
            "historical_avg_usd_per_ticker": round(avg_cost, 6),
            "historical_min_max_usd": [min(_HISTORICAL_COSTS), max(_HISTORICAL_COSTS)],
            "estimated_total_usd": round(avg_cost * n, 4),
            "estimated_range_usd": [round(min(_HISTORICAL_COSTS) * n, 4), round(max(_HISTORICAL_COSTS) * n, 4)],
            "worst_case_usd_at_per_case_ceiling": round(3.0 * n, 2),  # graph.py _DEFAULT_MAX_COST_USD=3.0 per case
        },
    }


def execute(
    max_spend_usd: float, max_retries: int, max_tickers: int | None = None, stop_after_consecutive_failures: int = 3,
    tickers_file: str | None = None, upgrade_evidence_only: bool = False,
    max_tool_calls: int | None = None, max_llm_calls: int | None = None,
    force_rerun: bool = False,
) -> dict:
    """실제 유료 실행 — 호출 전 반드시 --execute로 명시적 승인된 뒤에만 진입.

    max_tickers: 이번 호출에서 "새로" 실행할(= 이미 done인 건 건너뛰기 제외)
    티커 수 상한 — 45개 전체를 한 호출로 몰아 넣지 않고, 처음 N개 뒤 누적
    비용을 확인하고 이어가려는 사용자 요청(2026-12-09)에 맞춘 것. 상한에
    도달하면 "stopped_max_tickers_this_call"로 멈추고, 다음 호출에서
    (진행 파일 덕분에) 그대로 이어간다.

    stop_after_consecutive_failures: 연속으로 이만큼 실패하면(같은 유형의
    오류가 반복된다는 신호) 남은 티커를 비용 낭비하며 밀어붙이지 않고
    멈춘다 — 사용자 요청: "공통 오류가 반복되면 중단".

    max_tool_calls/max_llm_calls: 건당 조사 예산 상한(기본값은 graph.py의
    12/6). 2026-12-14 실측으로 필요해졌다 — 한국 발행사는 공시가 은행별
    한도를 개별 나열해 discover_facilities가 후보를 6~35건 돌려주는데,
    기본 12/6으로는 3라운드만 조사하고 budget_exhausted로 미확정 종료된다
    (후성 35건, 율촌화학 14건). 미국 쪽도 신용시설이 많은 업종(항공·크루즈)
    에서 같은 일이 생긴다(GT·RCL). None이면 graph.py 기본값 그대로.

    force_rerun: 이미 done/근거 있음이어도 다시 실행한다 — 위 예산 상향처럼
    "같은 티커를 다른 조건으로 다시 돌려보는" 용도. 기본값 False로 두어
    기존 resume 동작(이미 끝난 건 건너뜀)은 그대로다."""
    from app.api.global_guard import DailyBudgetExceeded, check_daily_budget, record_cost
    from app.ingestion.edgar_client import EdgarClient
    from app.orchestration.graph import resume_case, start_case

    edgar = EdgarClient()
    tickers = _load_cohort_tickers(tickers_file)
    progress = _load_progress()
    skip_check = _has_full_evidence if upgrade_evidence_only else _already_has_common_pilot_result
    spent_this_run = 0.0
    as_of = date.today()
    new_tickers_this_call = 0
    consecutive_failures = 0

    for t in tickers:
        # rehearse()와 동일한 이유로, upgrade_evidence_only 모드에서는 진행
        # 파일의 과거 "done"을 신뢰하지 않는다.
        if not force_rerun and not upgrade_evidence_only and progress["runs"].get(t, {}).get("status") == "done":
            continue
        if not force_rerun and skip_check(t):
            continue  # resume: 이미 끝남(근거까지 있음, 또는 기존 등록 있음)

        if max_tickers is not None and new_tickers_this_call >= max_tickers:
            break  # 상태 변경 없이 그냥 멈춤 — 다음 호출에서 이 티커부터 이어감

        try:
            check_daily_budget()
        except DailyBudgetExceeded as exc:
            progress["runs"][t] = {"status": "stopped_daily_budget", "reason": str(exc)}
            _save_progress(progress)
            break

        if spent_this_run >= max_spend_usd:
            progress["runs"][t] = {"status": "stopped_batch_max_spend", "spent_this_run": spent_this_run}
            _save_progress(progress)
            break

        if consecutive_failures >= stop_after_consecutive_failures:
            progress["runs"][t] = {"status": "stopped_repeated_failures", "consecutive_failures": consecutive_failures}
            _save_progress(progress)
            break

        new_tickers_this_call += 1
        t0 = time.time()
        attempt, last_error = 0, None
        while attempt <= max_retries:
            attempt += 1
            try:
                # fail fast on a bad ticker before spending anything
                market = _market_for_ticker(t)
                if market == "kr-dart":
                    _opendart().get_corp_code_for_stock_code(t)
                else:
                    edgar.get_cik_for_ticker(t)
                budget_kwargs = {}
                if max_tool_calls is not None:
                    budget_kwargs["max_tool_calls"] = max_tool_calls
                if max_llm_calls is not None:
                    budget_kwargs["max_llm_calls"] = max_llm_calls
                result = start_case(t, as_of, tau=0.0, market=market, **budget_kwargs)
                if result.status == "pending_approval":
                    result = resume_case(result.case_id, approved=True)
                state = result.state or {}
                # 비용은 반환되는 즉시 기록한다(이 아래 다른 코드가 던져도
                # 누락되지 않게) — pilot5.py와 같은 원칙. max_retries=0으로
                # 돌리면(이번 실행의 기본값) 이 블록이 성공하지 못한 시도는
                # 재시도 자체가 없으므로 이중과금 위험이 원천적으로 없다.
                cost = state.get("cost_usd_used", 0.0)
                spent_this_run += cost
                record_cost(cost)
                # 2026-12-14 — 이게 빠져 있던 게 45개사 "판정만 있고 근거
                # 없음" 버그의 전부였다: state(전체 상태)를 여기서 손에 들고
                # 있었으면서도 지금까지는 아래 진행 파일에만 요약을 남기고
                # eval/results/new_issuer_pilot/에는 저장한 적이 없었다.
                # 건당 예산을 기본값(12/6)에서 올려 돌린 경우 출처에 그대로
                # 남긴다 — 같은 카탈로그 안에 조사 깊이가 다른 결과가 섞이게
                # 되므로, 어느 조건으로 얻은 판정인지 화면에서 구분 가능해야
                # 한다(2026-12-14).
                budget_note = ""
                if max_tool_calls is not None or max_llm_calls is not None:
                    budget_note = (
                        f", 조사예산 상향(도구 {max_tool_calls or 12}회/LLM {max_llm_calls or 6}회)"
                    )
                _save_full_result(
                    t, state, as_of=as_of, tau=0.0,
                    source_label=(
                        f"52개사 배치 근거 보완 재실행(2026-12-14, cohort_52_batch_runner.py --upgrade-evidence-only{budget_note})"
                        if upgrade_evidence_only else
                        f"52개사 배치 실행(cohort_52_batch_runner.py, 비용 ${cost:.4f}{budget_note})"
                    ),
                )
                progress["runs"][t] = {
                    "status": "done", "market": market, "cost_usd": cost, "verdict": state.get("final_verdict"),
                    "terminal_reason": state.get("terminal_reason"),
                    "tool_calls_used": state.get("tool_calls_used"), "llm_calls_used": state.get("llm_calls_used"),
                    "case_id": result.case_id, "attempt": attempt, "elapsed_s": round(time.time() - t0, 1),
                    "ts": time.time(),
                }
                consecutive_failures = 0
                break
            except Exception as exc:  # noqa: BLE001 — retried up to max_retries, then recorded as failed (not silently dropped)
                last_error = str(exc)
        else:
            progress["runs"][t] = {"status": "failed", "error": last_error, "attempts": attempt, "elapsed_s": round(time.time() - t0, 1)}
            consecutive_failures += 1

        _save_progress(progress)  # persist after every ticker — safe to Ctrl-C and resume later

    return progress


def backfill_company_names() -> dict:
    """무료 — 이미 저장된 new_issuer_pilot/*.json의 빈 `company`를 채운다.
    2026-12-14: _save_full_result가 회사명을 비워 두던 기간에 저장된
    결과들(52개사 배치 + 신규 확장분)을 소급 보정하기 위한 1회성 모드.
    멱등 — 이미 이름이 있는 파일은 건드리지 않는다. Claude 호출 없음."""
    filled, skipped, failed = [], 0, []
    for path in sorted(_NEW_ISSUER_PILOT_DIR.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("company"):
            skipped += 1
            continue
        ticker = path.stem
        name = _resolve_company_name(ticker)
        if not name:
            failed.append(ticker)
            continue
        raw["company"] = name
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        filled.append(f"{ticker}={name}")
    return {"filled": len(filled), "filled_detail": filled, "already_had_name": skipped, "unresolved": failed}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="실제 유료 실행(기본은 무료 리허설)")
    parser.add_argument("--max-spend", type=float, default=None, help="--execute 시 필수: 이 배치의 USD 상한")
    parser.add_argument("--max-retries", type=int, default=1, help="--execute 시 티커당 추가 재시도 횟수")
    parser.add_argument("--max-tickers", type=int, default=None, help="--execute 시 이번 호출에서 새로 실행할 티커 수 상한(중간 점검용)")
    parser.add_argument("--tickers-file", type=str, default=None, help="고정된 52개사 CSV 대신 쓸 티커 목록 파일(한 줄에 하나) — 신규 발행사 확장용")
    parser.add_argument(
        "--upgrade-evidence-only", action="store_true",
        help="판정만 있고 근거(D·현금·근거표·trace)가 없는 티커만 재실행 대상으로 삼는다 — 45개사 근거 보완용",
    )
    parser.add_argument(
        "--backfill-company", action="store_true",
        help="무료 — 저장된 결과의 빈 회사명을 소급 보정(멱등, Claude 호출 없음)",
    )
    parser.add_argument("--max-tool-calls", type=int, default=None, help="건당 도구 호출 상한(기본 12) — 신용시설 후보가 많은 발행사용")
    parser.add_argument("--max-llm-calls", type=int, default=None, help="건당 LLM 호출 상한(기본 6) — 위와 함께 올려야 실효 있음")
    parser.add_argument("--force-rerun", action="store_true", help="이미 끝난 티커도 다시 실행(예산 상향 재시도용)")
    args = parser.parse_args()

    if args.backfill_company:
        print(json.dumps(backfill_company_names(), ensure_ascii=False, indent=2, default=str))
        return

    if args.execute:
        if args.max_spend is None:
            parser.error("--execute에는 --max-spend가 반드시 필요합니다(실수 과금 방지).")
        result = execute(
            args.max_spend, args.max_retries, max_tickers=args.max_tickers,
            tickers_file=args.tickers_file, upgrade_evidence_only=args.upgrade_evidence_only,
            max_tool_calls=args.max_tool_calls, max_llm_calls=args.max_llm_calls,
            force_rerun=args.force_rerun,
        )
    else:
        result = rehearse(tickers_file=args.tickers_file, upgrade_evidence_only=args.upgrade_evidence_only)

    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
