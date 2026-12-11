# Agent Service

CI에서 실패한 Python 테스트의 원인을 조사하고 수정안까지 검증하는 로컬 AI 에이전트입니다.
모델, DB, 테스트 실행이 모두 내 컴퓨터 안에서 돌아가며 코드를 외부 LLM API로 보내지 않습니다.

## 하는 일

1. Git 저장소의 특정 커밋을 스냅샷으로 고정하고 색인합니다.
2. 실패 로그를 넣으면 로컬 8B 모델이 관련 코드와 문서를 찾아 원인 가설을 세웁니다.
3. 가설 두 개를 같은 조건에서 시간대(TZ)만 바꿔 반복 실행하며 비교합니다.
4. 수정안을 네트워크가 차단된 Docker 컨테이너에서 수정 전후로 테스트합니다.
5. 검증을 통과한 수정안만 보여 주고, 사람이 승인해야 원본에 반영합니다. 커밋과 푸시는 하지 않습니다.

근거, 가설, 실험, 수정, 승인의 관계는 조사 캔버스에서 볼 수 있습니다. 새 커밋이 생기면 어떤 결과를 다시 확인해야 하는지도 알려 줍니다.

모델은 가설과 수정안만 제안합니다. 실행 권한, 비교 조건, 승인 유효성은 Python 규칙이 판단합니다.

## 기술 스택

| 영역 | 사용 기술 |
| --- | --- |
| 백엔드 | Python 3.13, FastAPI, LangGraph, uv |
| 프런트엔드 | React 19, TypeScript, Vite, React Flow, Yarn |
| DB·검색 | PostgreSQL 17, pgvector, 전문 검색 |
| 모델 | Ollama(Qwen3 8B Q4), multilingual-e5-small(CPU 임베딩) |
| 테스트 격리 | Docker |

## 폴더 구조

```text
backend/
  src/agent_service/
    api/         HTTP 라우트, Host·Origin 검사
    worker/      색인·조사·비교 작업 처리
    agent/       LangGraph 조사 흐름과 도구
    domain/      DB·모델 없이 테스트하는 판단 규칙
    llm/         로컬 모델 어댑터, 모델 잠금, 능력 검증
    retrieval/   스냅샷, 청크, 임베딩, 하이브리드 검색
    execution/   Docker 격리 실행, 원본 반영
    storage/     PostgreSQL 저장소
    system/      준비 상태 검사, 공용 리소스
    core/        설정, 오류, 해시, 계약 검증
  config/        앱 설정
  contracts/     JSON Schema와 도메인 규칙
  migrations/    SQL 마이그레이션
  eval/          합성 평가 데이터
  tests/         unit, db, docker, model
frontend/src/
  app/           앱 셸과 내비게이션
  features/      readiness, sources, runs, investigation
  shared/        API 클라이언트, 공용 컴포넌트, 스타일
docker/          테스트 실행 이미지
scripts/         DB·서버 실행 스크립트
docs/            사용 설명
```

## 시작하기

Apple silicon Mac에서 개발했습니다. uv, Node 22.12 이상, Yarn Classic, Docker, Ollama가 필요합니다.

```bash
make setup          # 의존성 설치
make db-up          # .env 생성 후 DB 실행
make db-migrate     # 스키마 생성
make model-up       # 전용 Ollama 서버 실행
make setup-models   # 모델 다운로드와 검증
make runner-image   # 테스트 실행 이미지 빌드
make samples        # 예제 저장소 생성
make up             # http://127.0.0.1:8765
```

설치를 마친 뒤에는 두 명령만 쓰면 됩니다.

```bash
make start          # DB, 모델 서버, 앱을 한 번에 실행
make stop           # 모두 종료 (데이터는 유지)
```

준비 상태는 `make check`로 확인합니다. 자세한 사용법은 [docs/usage.md](docs/usage.md)에 있습니다.

## 테스트

```bash
make test           # 백엔드 단위 테스트, 타입 검사, 프런트 테스트
make test-db        # PostgreSQL 통합 테스트
make test-docker    # Docker 격리 테스트
make eval           # 실제 모델 평가
```

## 보안

- 앱, DB, 모델 서버는 `127.0.0.1`에만 연결합니다. 인증 기능이 없으므로 외부에 공개하지 마세요.
- DB 비밀번호는 `make db-up`이 무작위로 만들어 `.env`에 저장합니다. `.env`는 커밋하지 않습니다.
