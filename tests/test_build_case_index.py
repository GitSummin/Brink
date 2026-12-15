"""eval/build_case_index.py 회귀 — 2026-12-06에 바로잡은 두 가지를 고정한다:

1. "72건 정밀 평가셋"은 카탈로그의 장식용 3행짜리 발행사 리스트가 아니라
   eval/cases/*.yaml에 실제로 등록된 개별 사례(issuer×시점×과제) 수를
   가리켜야 한다 — 사용자가 "3건이 발행사 행인지 실제 등록 사례인지"를
   직접 물어본 지점.
2. RRX/국도화학(007690)/Tupperware(TUP)는 cohort_data("Brink 미실행")·
   roll_forward(좁은 단일 체크)와 별개로 전용 데모 탭의 "전체 분석" 실행
   이력(dedicated_demo)이 카탈로그에 명시적으로 떠야 한다 — 그래야 RRX의
   "미실행"과 "검증완료" 배지가 모순으로 안 읽힌다.
"""

from eval.build_case_index import _load_precision_set, build


def test_precision_set_counts_registered_cases_not_catalog_display_rows():
    ps = _load_precision_set()
    assert ps["target"] == 72
    # eval/cases/README.md(14차 갱신) 기준 — 3이 아니라 33이어야 한다.
    assert ps["registered"] >= 33
    assert sum(ps["by_verification"].values()) == ps["registered"]
    assert ps["blind_verified"] >= 19
    tickers = {p["ticker"] for p in ps["per_issuer"]}
    assert tickers == {"RRX", "007690", "TUP"}
    for p in ps["per_issuer"]:
        assert p["registered"] == p["real_call"] + p["fixture"] + p.get("synthetic_stress_test", 0) + p["both"]


def test_build_adds_dedicated_demo_entry_distinct_from_cohort_and_roll_forward():
    index = build()
    rrx = index["tickers"]["RRX"]
    types = [e["type"] for e in rrx["entries"]]
    assert "dedicated_demo" in types
    # RRX는 52-cohort 자료확보·부채증감검증도 동시에 갖고 있다(겹침) —
    # dedicated_demo가 그 둘을 대체하는 게 아니라 추가돼야 한다.
    assert "cohort_data" in types
    assert "roll_forward" in types
    dedicated = next(e for e in rrx["entries"] if e["type"] == "dedicated_demo")
    assert dedicated["registered"] > 0
    assert "scope_note" in dedicated

    kukdo = index["tickers"]["007690"]
    assert any(e["type"] == "dedicated_demo" for e in kukdo["entries"])
    tup = index["tickers"]["TUP"]
    assert any(e["type"] == "dedicated_demo" for e in tup["entries"])
