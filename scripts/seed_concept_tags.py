"""concept_tag_candidates 테이블 1회성 시딩(고도화 1단계, 2026-12-10).

지금까지 graph.py·case_pipeline_tup.py·case_pipeline_kr.py·
roll_forward_verification.py 네 곳에 하드코딩돼 있던 태그/계정명을 전부
confidence=1.0(SEED_CONFIDENCE), source='seed'로 데이터베이스에 옮긴다 —
새로 추측하는 게 아니라 이미 검증된 지식을 그대로 이전하는 것이다. 각 행의
출처(어느 파일의 어느 상수였는지)는 주석으로 남겨 추적 가능하게 한다.

실행: python -m scripts.seed_concept_tags
멱등(idempotent) — repo.insert_concept_tag_candidate가 이미 있는 행은
건너뛰므로 여러 번 실행해도 안전하다.
"""

from __future__ import annotations

from app.ledger import repo
from app.orchestration.concept_resolver import SEED_CONFIDENCE

# (concept, market, tag_or_account, combine_mode, priority, 출처)
_SEED_ROWS: list[tuple[str, str, str, str, int, str]] = [
    # --- graph.py:131-133 (공통 EDGAR 경로, ingest()) ---
    ("d_current_debt", "us-gaap", "LongTermDebtMaturitiesRepaymentsOfPrincipalInNextTwelveMonths", "first_match", 0, "graph.py:_MATURITY_TAG"),
    ("d_current_debt", "us-gaap", "LongTermDebtCurrent", "first_match", 1, "graph.py:_BALANCE_SHEET_CURRENT_TAG"),
    ("cash", "us-gaap", "CashAndCashEquivalentsAtCarryingValue", "first_match", 0, "graph.py:_CASH_TAG"),
    # --- case_pipeline_tup.py:65-69 (Tupperware 전용 모듈) — DebtCurrent를
    # d_current_debt의 3번째 폴백으로 흡수한다(앞 두 태그가 없는 임의의
    # 신규 발행사도 이제 자동으로 이 태그까지 시도하게 된다는 뜻 — 이게
    # 바로 "전용 모듈 없이도 공통경로가 더 넓게 커버하는" 일반화 효과). ---
    ("d_current_debt", "us-gaap", "DebtCurrent", "first_match", 2, "case_pipeline_tup.py:_D_TAG"),
    # cash는 Tupperware도 동일 태그라 중복 삽입 없음(이미 위에 있음).
    # --- case_pipeline_kr.py:102-103 (국도화학, OpenDART) ---
    ("d_current_debt", "kr-dart", "유동성장기부채", "first_match", 0, "case_pipeline_kr.py:_D_ACCOUNT_NAMES[0]"),
    ("d_current_debt", "kr-dart", "1년내상환예정장기차입금", "first_match", 1, "case_pipeline_kr.py:_D_ACCOUNT_NAMES[1]"),
    ("d_current_debt", "kr-dart", "단기차입금", "first_match", 2, "case_pipeline_kr.py:_D_ACCOUNT_NAMES[2]"),
    ("cash", "kr-dart", "현금및현금성자산", "first_match", 0, "case_pipeline_kr.py:_CASH_ACCOUNT_NAMES"),
    # --- roll_forward_verification.py:42-71 (미국, 부채 증감 검증 전용 —
    # d_current_debt와 개념은 겹쳐도 호출부가 달라 별도 concept으로 둔다) ---
    ("debt_noncurrent", "us-gaap", "LongTermDebtNoncurrent", "first_match", 0, "roll_forward_verification.py:_NONCURRENT_TAG"),
    ("debt_current", "us-gaap", "LongTermDebtCurrent", "first_match", 0, "roll_forward_verification.py:_CURRENT_TAG"),
    # 발행·상환은 sum 모드 — PFE 실제 공시로 확인된 제외 범위(ShortTermDebt·
    # NotesPayable 계열)를 그대로 유지한다, 추가하지 않는다(위 파일 56-61행
    # 주석 참고 — 넣으면 실제로 잔차가 악화된 사례가 있었음).
    ("debt_issuances", "us-gaap", "ProceedsFromIssuanceOfLongTermDebt", "sum", 0, "roll_forward_verification.py:_ISSUANCES_TAGS[0]"),
    ("debt_issuances", "us-gaap", "ProceedsFromLongTermLinesOfCredit", "sum", 0, "roll_forward_verification.py:_ISSUANCES_TAGS[1]"),
    ("debt_issuances", "us-gaap", "ProceedsFromOtherLongTermDebt", "sum", 0, "roll_forward_verification.py:_ISSUANCES_TAGS[2]"),
    ("debt_repayments", "us-gaap", "RepaymentsOfLongTermDebt", "sum", 0, "roll_forward_verification.py:_REPAYMENTS_TAGS[0]"),
    ("debt_repayments", "us-gaap", "RepaymentsOfLongTermLinesOfCredit", "sum", 0, "roll_forward_verification.py:_REPAYMENTS_TAGS[1]"),
    ("debt_repayments", "us-gaap", "RepaymentsOfOtherLongTermDebt", "sum", 0, "roll_forward_verification.py:_REPAYMENTS_TAGS[2]"),
    # --- case_pipeline_kr.py:118-121 (국도화학, 부채 증감 검증) ---
    ("debt_noncurrent", "kr-dart", "장기차입금", "first_match", 0, "case_pipeline_kr.py:_ROLLFORWARD_NONCURRENT_NAME"),
    ("debt_current", "kr-dart", "유동성장기부채", "first_match", 0, "case_pipeline_kr.py:_ROLLFORWARD_CURRENT_NAME"),
    ("debt_issuances", "kr-dart", "장기차입금의 증가", "sum", 0, "case_pipeline_kr.py:_ROLLFORWARD_ISSUANCE_NAMES[0]"),
    ("debt_issuances", "kr-dart", "장기차입금의증가", "sum", 0, "case_pipeline_kr.py:_ROLLFORWARD_ISSUANCE_NAMES[1]"),
    ("debt_repayments", "kr-dart", "장기차입금의 감소", "sum", 0, "case_pipeline_kr.py:_ROLLFORWARD_REPAYMENT_NAMES[0]"),
    ("debt_repayments", "kr-dart", "장기차입금의감소", "sum", 0, "case_pipeline_kr.py:_ROLLFORWARD_REPAYMENT_NAMES[1]"),
    ("debt_repayments", "kr-dart", "유동성장기부채의감소", "sum", 0, "case_pipeline_kr.py:_ROLLFORWARD_REPAYMENT_NAMES[2]"),
    ("debt_repayments", "kr-dart", "유동성장기부채의 감소", "sum", 0, "case_pipeline_kr.py:_ROLLFORWARD_REPAYMENT_NAMES[3]"),
]


def main() -> None:
    inserted = 0
    skipped = 0
    for concept, market, tag_or_account, combine_mode, priority, origin in _SEED_ROWS:
        candidate_id = repo.insert_concept_tag_candidate(
            concept=concept, market=market, tag_or_account=tag_or_account,
            combine_mode=combine_mode, priority=priority,
            confidence=SEED_CONFIDENCE, source="seed",
        )
        if candidate_id:
            inserted += 1
            print(f"+ {concept}/{market}: {tag_or_account!r} (priority={priority}, {combine_mode}) <- {origin}")
        else:
            skipped += 1
            print(f"= {concept}/{market}: {tag_or_account!r} already present, skipped")
    print(f"\n{inserted} inserted, {skipped} already present (of {len(_SEED_ROWS)} seed rows).")


if __name__ == "__main__":
    main()
