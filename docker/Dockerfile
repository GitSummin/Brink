FROM python:3.11-slim AS base

WORKDIR /app

# /api/meta가 보여주는 커밋 — 이미지 안에는 .git이 없어(아래 COPY 목록 참고)
# 컨테이너 안에서 `git rev-parse`를 실행할 수 없다. 빌드 시점에 호스트의
# 커밋을 build-arg로 받아 이미지에 ENV로 구워 넣는다(표준 Docker 패턴).
# docker-compose.dev.yml이 호스트 셸의 GIT_COMMIT 환경변수를 전달한다 —
# 안 넘기면 "unknown"(로컬 git 서브프로세스 방식으로의 폴백은
# app/api/templating.py가 담당).
ARG GIT_COMMIT=unknown
ENV GIT_COMMIT=${GIT_COMMIT}

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY frontend ./frontend
# eval/results/{case_index.json,landing_samples,new_issuer_pilot}는 카탈로그·
# 저장결과 조회 API가 런타임에 읽는 정적 데이터다(app/api/main.py,
# app/api/routes_cases.py) — 이전 이미지는 eval/ 전체를 복사하지 않아 이
# 엔드포인트들이 컨테이너 안에서 깨졌다(2026-12-08 실제 빌드로 처음 확인).
# eval/ 전체(568KB, eval/cases/ 등 빌드 스크립트 포함)를 통째로 복사해도
# 이미지 크기에 미치는 영향은 무시할 만하다.
COPY eval ./eval
COPY scripts ./scripts

ENV PYTHONUNBUFFERED=1
# 컨테이너 로케일과 무관하게 UTF-8 고정 — schema.sql·fixture JSON·eval YAML이
# 전부 한글을 담고 있어, 비(非)UTF-8 로케일에서는 읽는 순간 UnicodeDecodeError가
# 난다(실측: 한글 Windows에서 DB 연결 자체가 cp949로 실패).
ENV PYTHONUTF8=1
EXPOSE 8000

# concept_tag_candidates 시드를 기동 시 1회 실행한다(멱등).
# 이게 없으면 컨테이너의 DB가 비어 resolve_concept_tags()가 []를 돌려주고,
# 모든 ingest가 알려진 태그를 건너뛴 채 **유료 LLM 폴백**으로 빠진다 —
# 조용히 비용만 늘고 정확도는 떨어진다. README와 CI는 이미 필수 단계로
# 다루고 있었는데 이미지만 빠져 있었다.
CMD ["sh", "-c", "python -m scripts.seed_concept_tags && uvicorn app.api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
