"""워치리스트 — 탐지만(비용 $0). 고도화 로드맵 7단계(a)의 "탐지 vs
자동 트리거" 중 탐지 절반만 구현한다 — 자동 재실행(무인 유료 실행)은
의도적으로 만들지 않았다(사용자 확인 필요, project 메모리 참고).

카탈로그(eval/results/case_index.json)의 각 발행사에 대해, 그 발행사의
기존 분석이 "최신"이라고 전제한 날짜보다 더 늦게 접수된 공시가 있는지만
확인한다. Tool/LLM 호출 없이 공시 목록 조회(EDGAR·OpenDART 둘 다 무료
API)만 하므로 비용이 전혀 들지 않는다 — 어떤 발행사를 실제로 재분석할지는
이 스크립트가 아니라 사용자가 직접 결정한다.

사용법(저장소 루트에서, 다른 스크립트들과 동일하게 -m으로 실행 — app
패키지가 sys.path에 잡히려면 직접 경로 실행이 아니라 모듈 실행이어야
한다, eval/cohort_52_batch_runner.py와 동일한 제약):
    python -m scripts.watchlist_check                  # 카탈로그 전체
    python -m scripts.watchlist_check --tickers RRX,004430
"""

from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timezone
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CASE_INDEX = _REPO_ROOT / "eval" / "results" / "case_index.json"


def _last_considered_date(entries: list[dict]) -> date | None:
    """이 발행사의 기존 분석이 "최신"이라고 전제한 가장 늦은 날짜 — entry
    유형마다 날짜가 들어있는 필드가 달라(common_pilot은 run_metadata.as_of,
    cohort_data는 fiscal_year_end) 전부 모아 최댓값을 쓴다. 추출 가능한
    날짜가 하나도 없으면 None을 돌려줘 호출부가 "비교 불가, 건너뜀"으로
    처리하게 한다 — 날짜를 추측해서 지어내지 않는다."""
    found: list[date] = []
    for entry in entries:
        as_of_str = (entry.get("run_metadata") or {}).get("as_of")
        if as_of_str:
            try:
                found.append(date.fromisoformat(as_of_str))
            except ValueError:
                pass
        fy_end_str = entry.get("fiscal_year_end")
        if fy_end_str:
            try:
                found.append(date.fromisoformat(fy_end_str))
            except ValueError:
                pass
    return max(found) if found else None


def _adapter_for_market(market: str):
    if market == "kr-dart":
        from app.ingestion.opendart_adapter import OpenDartAdapter

        return OpenDartAdapter()
    from app.ingestion.edgar_adapter import EdgarAdapter

    return EdgarAdapter()


def check_ticker(ticker: str, info: dict) -> dict:
    """find_latest_subsequent_filing을 그대로 재사용한다(graph.py의
    falsify_conclusion이 "접수 후 더 최신 공시가 있는가"를 확인할 때 쓰는
    것과 동일한 함수) — 새 비교 로직을 따로 만들지 않는다."""
    market = info.get("market", "us-gaap")
    last_considered = _last_considered_date(info.get("entries", []))
    if last_considered is None:
        return {"ticker": ticker, "market": market, "status": "skipped_no_reference_date"}

    adapter = _adapter_for_market(market)
    try:
        issuer_id = adapter.resolve_issuer(ticker)
        candidate = adapter.find_latest_subsequent_filing(issuer_id, date.today(), last_considered)
    except Exception as exc:  # noqa: BLE001 — a lookup failure is reported per-ticker, not fatal to the whole run
        return {"ticker": ticker, "market": market, "status": "lookup_error", "error": str(exc)}

    if candidate is None:
        return {"ticker": ticker, "market": market, "status": "up_to_date", "last_considered": last_considered.isoformat()}
    return {
        "ticker": ticker, "market": market, "status": "watchlist_candidate",
        "last_considered": last_considered.isoformat(),
        "new_filing_form": candidate.form_label,
        "new_filing_filed_at": candidate.filed_at.isoformat(),
        "new_filing_accession": candidate.id,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tickers", type=str, default=None, help="쉼표로 구분한 티커 목록(생략 시 카탈로그 전체)")
    # 화면은 이 스냅샷을 읽는다 — 페이지 로드마다 돌리면 발행사 수만큼
    # (지금 91회) EDGAR/DART를 호출하게 된다. 무료지만 느리고 레이트
    # 리밋에 걸린다. 주기 실행 -> 파일 저장 -> 화면은 파일만 읽기.
    parser.add_argument("--out", type=str, default=None,
                        help="결과를 이 경로에 JSON으로 저장(예: eval/results/watchlist.json)")
    args = parser.parse_args()

    data = json.loads(_CASE_INDEX.read_text(encoding="utf-8"))
    all_tickers: dict = data["tickers"]
    target_tickers = args.tickers.split(",") if args.tickers else list(all_tickers.keys())

    results = [check_ticker(t, all_tickers[t]) for t in target_tickers if t in all_tickers]
    candidates = [r for r in results if r["status"] == "watchlist_candidate"]

    payload = {
        # 언제 찍은 스냅샷인지 — 화면이 "N일 전 기준"이라고 밝힐 수 있어야
        # 한다. 생성 시각 없이 신선도를 말하는 화면은 신뢰할 수 없다.
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "checked": len(results),
        "candidates": len(candidates),
        "candidate_tickers": [r["ticker"] for r in candidates],
        "details": results,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        print(f"wrote {out_path} — {len(results)}건 확인, 재검토 후보 {len(candidates)}건")
    else:
        print(text)


if __name__ == "__main__":
    main()
