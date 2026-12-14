# Agent Service

CI에서 실패한 Python 테스트의 원인을 찾고, 고친 코드가 정말 테스트를 통과하는지까지 확인해 주는 로컬 AI 에이전트입니다.
모델, DB, 테스트 실행이 모두 내 Mac 안에서 돌아갑니다. 코드를 외부 LLM API로 보내지 않습니다.

## 이렇게 씁니다

### 1. 실패 로그를 붙여 넣습니다

![실패 로그를 붙여 넣는 첫 화면](docs/images/new-investigation.png)

pytest 출력을 붙여 넣고 조사할 저장소를 고른 뒤 **조사 시작**을 누릅니다. 실패한 테스트 이름은 로그에서 자동으로 찾습니다.
저장소는 왼쪽 아래 **저장소**에서 폴더 경로를 넣으면 한 번에 준비됩니다.

### 2. 에이전트가 원인을 찾고 수정안을 시험합니다

로컬 8B 모델이 관련 코드와 테스트를 검색해 원인 가설을 세웁니다. 실패를 격리된 Docker 컨테이너에서 다시 돌려 보고, 원인 후보가 나오면 작은 수정안을 만들어 수정 전과 후의 테스트를 실제로 실행합니다.
조사 한 건에 보통 2~7분 걸립니다. 화면을 닫아도 계속되고, 맨 위 문장이 지금 무엇을 하는지 알려 줍니다.

### 3. 결과를 보고 승인합니다

![수정안이 테스트를 통과해 승인을 기다리는 화면](docs/images/review-fix.png)

테스트를 통과한 수정안만 승인을 요청합니다. 바뀌는 코드(diff)와 수정 전후 테스트 결과를 보고 **이 수정 승인**을 누르면 됩니다. 마음에 들지 않으면 거절합니다.
승인만으로는 파일이 바뀌지 않습니다. **원본에 반영**을 눌러야 작업 트리에 적용되며, 그 직전에 원본이 그사이 바뀌지 않았는지 다시 확인합니다. 커밋, stage, push는 하지 않습니다.

![원본에 반영을 마친 조사](docs/images/applied.png)

수정안이 테스트를 통과하지 못하면 원인 후보와 근거만 남기고 원본은 그대로 둡니다. 근거가 부족하면 결론을 내지 않고 무엇이 부족했는지 적습니다.

### 더 깊이 보고 싶을 때

조사마다 탭이 네 개 있습니다.

- **결과**: 위 화면. 가설, 근거, 진행 기록, 보고서 전문은 아래에 접혀 있습니다.
- **캔버스**: 근거, 가설, 실험, 수정, 승인이 어떻게 이어지는지 그림으로 봅니다.
- **비교 실험**: 가설 두 개를 같은 조건에서 시간대(TZ)만 바꿔 반복 실행해 어느 쪽이 맞는지 가립니다.
- **변경 영향**: 새 커밋이 생기면 어떤 결과를 다시 확인해야 하는지 보여 줍니다.

모델은 가설과 수정안을 제안만 합니다. 무엇을 실행할 수 있는지, 비교 조건이 맞는지, 승인이 아직 유효한지는 Python 규칙이 판단합니다.

## 얼마나 맞히나

합성 버그 사례로 실제 로컬 8B 모델(Qwen3 8B Q4)을 돌린 결과입니다.

| 평가 | 원인이 후보 3개 안에 | 테스트를 통과한 수정안 | 근거 부족을 맞게 인정 |
| --- | --- | --- | --- |
| 개발에 쓴 사례 20건 + 근거 부족 5건 | 17/20 | 11/20 | 5/5 |
| 개발에 안 쓴 새 사례 10건 | 10/10 | 6/10 → 7/10\* | 해당 없음 |

\* 실패한 4건을 마지막으로 고친 코드로 다시 돌려 1건이 더 통과했습니다.

원인 찾기는 꽤 잘하지만, 수정안은 절반 정도만 테스트를 통과합니다. 8B 모델의 한계입니다. 통과하지 못한 수정안은 승인을 요청하지 않으므로 잘못된 코드가 원본에 들어가지는 않습니다.
첫 줄은 `make eval-corpus`로 다시 돌릴 수 있습니다([docs/usage.md](docs/usage.md)의 평가 절). 둘째 줄은 과적합을 확인하려고 따로 만든 사례이며 저장소에는 넣지 않았습니다.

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
  app/           앱 셸과 왼쪽 목록
  features/      readiness, sources, runs, investigation
  shared/        API 클라이언트, 공용 컴포넌트, 스타일
docker/          테스트 실행 이미지
scripts/         DB·서버 실행 스크립트
docs/            사용 설명과 화면 사진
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
