# Agent Service command contract. Python via uv, frontend via Yarn Classic.
SHELL := /bin/bash
UV := uv run --project backend --frozen
YARN := cd frontend && yarn

.PHONY: help setup start stop check worker samples setup-models model-up model-down model-recover dev build up down test test-db test-docker runner-image eval eval-retrieval eval-corpus eval-corpus-retrieval kapitsa-up kapitsa-down setup-kapitsa eval-corpus-kapitsa \
        db-up db-migrate db-down db-backup db-restore-check

help:
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk -F':.*?## ' '{printf "  %-18s %s\n", $$1, $$2}'

setup: ## 고정 의존성 설치 (uv.lock, yarn.lock)
	uv sync --project backend --frozen
	$(YARN) install --frozen-lockfile

start: ## 평소 실행: DB → 모델 서버 → 앱을 한 번에 켬 (처음 설치를 마친 뒤)
	@docker info >/dev/null 2>&1 || { echo "Docker가 꺼져 있습니다. Docker Desktop을 켠 뒤 다시 실행하세요." >&2; exit 1; }
	@$(MAKE) --no-print-directory db-up
	@$(MAKE) --no-print-directory model-up
	@$(MAKE) --no-print-directory up

stop: ## 앱·모델 서버·DB를 모두 끔 (데이터는 유지)
	@$(MAKE) --no-print-directory down
	@$(MAKE) --no-print-directory db-down

check: ## 읽기 전용 환경 검사 (다운로드·기동 없음)
	@$(UV) python -m agent_service.system.check

setup-models: ## 모델 다운로드·digest 잠금·능력 검증 (유일한 다운로드 경로)
	$(UV) python backend/scripts/setup_models.py; s=$$?; $(UV) python backend/scripts/setup_embeddings.py && exit $$s

KAPITSA := AGENT_SERVICE_CONFIG=config/app.kapitsa.yaml

kapitsa-up: ## Kapitsa 서버 127.0.0.1:11436 기동 (Qwen3.5-9B + DFlash, 이 Mac 전용). 모델은 kapitsa pull 9b로 미리
	./scripts/kapitsa_server.sh up

kapitsa-down: ## Kapitsa 서버 종료
	./scripts/kapitsa_server.sh down

setup-kapitsa: ## Kapitsa 모델 파일 해시 잠금 + 능력 검증 → .agent-service/model-lock.kapitsa.json (다운로드 없음)
	$(KAPITSA) $(UV) python backend/scripts/setup_kapitsa.py

eval-corpus-kapitsa: ## eval-corpus를 Kapitsa 모델로 (make kapitsa-up 후)
	$(KAPITSA) PYTEST_MARK="db and model and eval_long" ./scripts/db.sh test -q -s tests/db/test_eval_corpus.py

model-up: ## 전용 Ollama 서버 127.0.0.1:11435 기동
	./scripts/model_server.sh up

model-down: ## 전용 Ollama 서버 종료 (11434는 건드리지 않음)
	./scripts/model_server.sh down

model-recover: ## 취소된 추론의 완료 확인 후 새 추론 차단 해제 (REC-05)
	$(UV) python backend/scripts/model_recover.py

dev: ## 개발: API(8765, reload) + Vite(5173)
	@trap 'kill 0' EXIT; \
	$(UV) uvicorn agent_service.api.app:create_app --factory --host 127.0.0.1 --port 8765 --reload --reload-dir backend/src & \
	($(YARN) run dev) & \
	wait

worker: ## 영속 작업 워커 (색인 등, 포그라운드)
	$(UV) python -m agent_service.worker

samples: ## 통제용 샘플 Git 저장소 생성 (samples/)
	$(UV) python backend/scripts/make_samples.py

build: ## 프런트엔드 production 빌드
	$(YARN) run build

up: build ## 동일 출처 실행 (127.0.0.1:8765)
	./scripts/app_server.sh up

down: ## 앱·전용 모델 서버 종료 (DB와 볼륨은 유지)
	./scripts/app_server.sh down
	./scripts/model_server.sh down

test: ## 모델·DB 없이 도는 결정적 검사
	cd backend && uv run --frozen pytest -q
	$(YARN) run typecheck
	$(YARN) run test

test-db: ## 별도 agent_service_test DB로 통합 검사
	./scripts/db.sh test -q

test-docker: ## 실제 Docker 격리 실행 검사 (runner 이미지 + 테스트 DB 필요)
	PYTEST_MARK="docker" ./scripts/db.sh test -q

runner-image: ## 샘플 테스트 실행 이미지 빌드·digest 잠금 (빌드 때만 네트워크 사용)
	./scripts/runner_image.sh build

eval-retrieval: ## 합성 질의 18개로 검색 Recall@5 측정 (실행 중인 앱 필요, backend/eval/results에 기록)
	$(UV) python backend/scripts/eval_retrieval.py

eval: ## 실제 모델 실측·능력 검증 + 샘플 조사 평가 (모델·테스트 DB 필요)
	cd backend && uv run --frozen pytest -q -m model tests/model
	PYTEST_MARK="db and model and not eval_long" ./scripts/db.sh test -q -s

eval-corpus-retrieval: ## 합성 평가 저장소 2개에서 검색 질의 40개 Recall@5 (테스트 DB, LLM 불필요)
	PYTEST_MARK="db and eval_long and not model" ./scripts/db.sh test -q -s tests/db/test_eval_corpus.py

eval-corpus: ## 합성 실패 20건 + 근거 부족 5건을 실제 8B·Docker로 조사 (오래 걸림, EVAL_CASES=id,id로 일부만)
	PYTEST_MARK="db and model and eval_long" ./scripts/db.sh test -q -s tests/db/test_eval_corpus.py

db-up: ## DB 컨테이너 기동 (127.0.0.1:5433)
	./scripts/db.sh up

db-migrate: ## 역할·스키마·확장·마이그레이션·체크포인터 setup
	set -a; source .env; set +a; $(UV) python -m agent_service.storage.migrate

db-down: ## DB 종료 (볼륨 보존)
	./scripts/db.sh down

db-backup: ## pg_dump custom 백업 (backups/)
	./scripts/db.sh backup

db-restore-check: ## 최신 백업을 임시 DB에 복원해 대조
	./scripts/db.sh restore-check
