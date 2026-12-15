# 52개사 코호트 — 원본 감사

이 저장소에 실행 결과만 들어 있는 52개사 코호트에 대해, **원본 선정
자료가 실제로 보존돼 있고 그것으로 라벨이 재현되는지**를 확인한 기록이다.

## 0. 원본의 위치

코호트 선정 원본은 이 저장소가 아니라 **형제 디렉터리** `brink_cohort_52/`에
있다(git 추적 대상이 아니다). 이 저장소에는 그 결과를 옮겨 온
`eval/cohort_52_derived/`만 포함된다 — 선정 과정의 입력 CSV와 재현
스크립트는 분석 코드가 아니라 데이터셋 구축 자료이기 때문이다.

원본 구성: `README.md`, `data/DATA_DICTIONARY.md`, CSV 5종
(`cohort.csv`·`xbrl_values_usd_millions.csv`·`labels.csv`·
`text_evidence.csv`·`summary_metrics.csv`), `code/`(재현 스크립트 3개 +
원 실측용 브라우저 JS).

## 1. 재현 확인(네트워크 불필요)

`code/02_ranges_and_labels.py`를 그대로 실행(`anaconda3` 환경의
pandas/numpy 사용 — 이 프로젝트 `.venv`에는 pandas가 없어 별도 환경
사용):

```
{'충족 확정': 26, '미결': 24, '입력 부족': 2} {'충족 확정': 47, '미결': 3, '입력 부족': 2}
naive 부족: 19 → 원문 반영 후 부족 확정: 0
```

→ **README.md·summary_metrics.csv가 인용한 숫자와 정확히 일치**(26/24/2,
47/3/2, 19→0). 재계산 결과(`labels_recomputed.csv`)를 배포된
`labels.csv`와 52행 전부 머지해 `label_xbrl_only`·`label_final_with_text`
두 열을 직접 비교한 결과 **불일치 0건** — 코드가 라벨을 그대로
재현함을 직접 확인했다(원본 폴더를 바꾸지 않기 위해, 이 재계산 결과
파일은 원본 `brink_cohort_52/data/`가 아니라 **이 저장소의
`eval/cohort_52_derived/labels_recomputed.csv`로 옮겨 저장**했다 —
원본은 그대로 보존).

## 2. cohort.csv — 발행사·CIK·표본 기준

- **52개 고유 발행사, 52개 고유 CIK** — 중복 없음.
- **표본 선정 기준**(README 2절): 무작위 표본이 아니라 "업종(기술·통신·
  필수소비재·유통·크루즈·항공·호텔·에너지·유틸리티·제약·산업재·소재)과
  차환 민감도를 고려"한 의도적 선정. 제외 사례 명시(PARA·WBA·WBE 티커
  매핑 문제, XOM은 신규 지주사 CIK 대신 기존 CIK 사용).
- **접수번호(accession) 보존**: 52개 중 **38개는 보존**, **14개는
  누락**(CMCSA·LUMN·KHC·DLTR·M·KSS·UAL·DAL·HLT·OXY·BAX·NWL·AA·CLF —
  README가 이미 명시한 한계와 정확히 일치, `accession_status` 열로
  구분돼 있음).
- **수치 기준일**: `fiscal_year_end`(회계연도 말, 52건 전부 보존) +
  `filed`(접수일, accession이 있는 38건은 보존) — 조회 기준일 자체(이
  실측을 수행한 날짜)는 README 1절에 **"2026-11-09"로 전체 공통
  고정**돼 있다(발행사별 조회일이 아니라 실측 세션 단위 기준일).

## 3. CSV 간 연결 키·누락 건수

| 키 | 결과 |
|---|---|
| cohort ↔ xbrl_values ↔ labels (ticker) | 52=52=52, 상호 누락 0건 |
| labels의 `미결`(XBRL only) ↔ text_evidence (ticker) | 24=24, 상호 누락 0건(정확히 1:1 대응) |
| text_evidence 24건 중 accession 누락 발행사와 겹침 | **0건**(text_evidence가 다루는 24개사는 전부 accession 보유) |

→ 연결 키는 전부 `ticker`이고 끊어지는 곳이 없다. accession 누락 14개사는
전부 "XBRL만으로 이미 확정"되는 쪽(26 충족+2 입력부족 중 일부)에
있어서, 정작 원문을 사람이 읽어 확정해야 했던 24개사에는 영향이 없다.

## 4. labels.csv 생성 방식 — "기존 스크립트" vs "독립 정답" 분류

사용자 기준(기존 스크립트 계산=과거 실험 재현 기준, 사람이 원문·계산을
교차검산=독립 정답)에 따라 52건을 둘로 나눈다:

- **28건(26 충족 확정 + 2 입력 부족)** — XBRL 구조화 값만으로 결정론적
  공식(코드)이 계산. **사람이 원문을 읽어 교차검산한 단계가 없다** —
  "과거 실험 재현 기준"으로만 쓴다(SEC 자체의 구조화 수치를 신뢰하는
  것과, 사람이 10-K 본문을 읽어 확인하는 것은 다른 종류의 보증이다).
- **24건(text_evidence.csv가 있는 미결 발행사)** — README가 명시:
  "원문 근거는 규칙 기반 후보 문장을 사람이 읽어 확정했다." 24건 전부
  `evidence_excerpt`(원문 발췌)·`source_section`·`rule_applied`이
  채워져 있고(공란 0건), `confirmed_capacity_usd_m`은 22건에서
  채워짐(2건은 **의도적으로 미결 유지** — MAR은 CP 잔액 미확인[손익분기
  CP≤3,649], WHR은 근거 자체를 못 찾음). **이 22건은 사람이 원문·계산을
  교차검산한 사례로 독립 정답 집계에 포함한다.** 단위는 열 이름 자체가
  `_usd_m`(백만 달러)로 고정 선언돼 있어 행별 단위 모호성이 없다.
  기준일은 `cohort.csv`를 ticker로 조인해 복구 가능(24건 전부 accession
  보유 — 위 3절 참고).

## 5. text_evidence.csv — 검색 평가 사용 가능 행

24행 전부 원문 구간(`evidence_excerpt`)·근거 규칙(`rule_applied`)·단위
(열 자체)가 확인되어 **24행 전부 검색 평가(Recall@K)의 정답 구간
후보로 사용 가능**하다 — 단, 시설명은 별도 열이 아니라 발췌문 본문
안에 자연어로 포함돼 있다(예: ABBV "new $3.0 billion five-year
revolving credit facility..."). RRX 행(위 §6 참고)도 포함돼 있어
기존 72건 정밀셋의 RRX 라벨과 직접 대조 가능하다.

## 6. 72건 정밀셋·5개사 파일럿과의 역할 구분 및 중복 발행사

| 자산 | 목적 | 발행사 수 | 검증 방식 |
|---|---|---|---|
| 72건 정밀 정답셋(`eval/cases/`) | 기본 36건(3개사×2시점×6과제) + 변형 36건, Brink 전체 Agent 루프(조사·반증·질의)를 코드로 직접 실행·검증 | 3(RRX·국도화학·Tupperware) | real_call/fixture, 사람이 원문·계산 직접 대조 |
| **52개사 실측 코호트(`brink_cohort_52/`)** | 결정론적 판정 코어(LLM 없이)만으로 넓은 발행사 스펙트럼의 분포 확인 — 기획서의 "공시 실측" 근거 자료 | 52(RRX 포함) | 28건 XBRL 재계산(사람 교차검산 없음) + 22건 사람이 원문 읽어 확정 + 2건 의도적 미결 |
| 신규 발행사 블라인드 파일럿(`eval/NEW_ISSUER_PILOT.md`) | Brink의 **공통 EDGAR 경로(graph.py, LLM 포함)** 자체가 생전 처음 보는 발행사에서 작동하는지 real로 검증 | 5(FLS·AOS·NDSN·ROP·DBD) | Brink 전체 파이프라인 real 실행 |

**중복 발행사**: RRX 1곳 — 52개사 코호트(결정론적 코어 실측)와 72건
정밀셋(Brink Agent 전체 루프) 양쪽에 모두 존재한다. 같은 10-K
(acc. 0000082811-26-000054)·같은 가용액($1,500.0M)을 코호트의
독립(결정론적) 계산과 Brink의 LLM 기반 조사가 **서로 다른 방법으로
같은 결론에 도달**함을 보여주는 교차검증 지점이다 — 아래 §7에서 직접
대조한다. 5개사 파일럿은 52개사·72건 어느 쪽과도 겹치지 않는다(완전히
새로운 5개사).

## 7. RRX 교차검증(52개사 코호트 vs 72건 정밀셋)

| | 52개사 코호트(결정론적, LLM 없음) | 72건 정밀셋(Brink, LLM 포함) |
|---|---|---|
| 가용액 | 1,500.0(USD M, "가용액 그대로") | 1,500.0(real Claude 호출로 확인) |
| 근거 | 원문 사람이 읽어 확정 | `locate_sections`+`extract_credit_facility` real 호출 |
| 판정 | (XBRL만으론 포함 안 됨, text_evidence로 반영 시 미결→충족) | sufficiency_confirmed, G_max=-897.6 |

완전히 다른 두 방법(결정론적 규칙 기반 사람 판독 vs LLM 기반 Agent
조사)이 같은 숫자에 도달 — 서로 독립된 경로에서 확인된 교차검증이다.
