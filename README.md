# Agent Service

CI에서 실패한 Python 테스트의 원인을 찾고, 고친 코드가 정말 테스트를 통과하는지까지 확인해 주는 로컬 AI 에이전트입니다.
모델, DB, 테스트 실행이 모두 내 Mac 안에서 돌아갑니다. 코드를 외부 LLM API로 보내지 않습니다.

처음 받아서 실행하려면 [설치와 실행](#설치와-실행)을 따라 하세요.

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

### 그냥 물어보고 싶을 때

왼쪽 **모델에게 질문하기**를 누르면 같은 로컬 8B 모델(Qwen3 8B)과 대화할 수 있습니다. 질문과 답은 이 Mac 밖으로 나가지 않습니다.

![로컬 모델에게 저장소 코드에 대해 묻는 화면](docs/images/chat.png)

- 답은 한 글자씩 바로 보이고, "멈추기"로 언제든 끊을 수 있습니다.
- 아래에서 저장소를 고르면 질문으로 그 커밋의 코드를 먼저 찾아 근거로 줍니다. 답 안의 **S1** 같은 표시나 "참고한 코드"를 누르면 그 줄이 열립니다.
- 대화는 이 브라우저에만 저장됩니다. 길어지면 오래된 주고받기부터 모델에 보내지 않습니다.
- 조사가 모델을 쓰는 중이면 그 호출이 끝난 뒤에 답합니다. 8B 모델이라 틀릴 수 있으니 중요한 내용은 근거를 열어 확인하세요.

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

## 설치와 실행

처음 받는 사람이 `git clone`부터 화면을 열기까지 따라 하는 순서입니다. 처음 한 번은 30분 안팎 걸리고, 대부분이 모델 다운로드 시간입니다.

### 준비물

| 항목 | 내용 |
|---|---|
| 컴퓨터 | Apple silicon(M1 이상) Mac. RAM 16GB 이상 권장 |
| 디스크 | 여유 공간 약 8GB (모델 5.4GB + DB·실행 이미지) |
| 포트 | `8765`(앱), `5433`(DB), `11435`(모델 서버)가 비어 있어야 합니다 |
| 도구 | Git, [uv](https://docs.astral.sh/uv/), Node 22.12 이상, Yarn Classic(1.x), Docker Desktop, Ollama |

Homebrew가 있다면 아래처럼 설치합니다. Python 3.13은 uv가 알아서 받습니다.

```bash
brew install git uv node yarn ollama
brew install --cask docker      # 설치 후 Docker Desktop을 한 번 실행해 둡니다
```

Ollama는 명령어(`ollama`)만 있으면 됩니다. 이 앱은 자기 전용 모델 서버를 `127.0.0.1:11435`에 따로 띄우므로, 이미 쓰고 있는 Ollama(11434)와 그 모델들은 건드리지 않습니다.

### 1. 받기

```bash
git clone https://github.com/cuzurmyhabit/agent-service.git
cd agent-service
```

### 2. 처음 한 번 설치

Docker Desktop이 켜져 있는 상태에서 순서대로 실행합니다.

```bash
make setup          # Python·프런트 의존성 설치 (uv.lock, yarn.lock 그대로)
make db-up          # .env(무작위 DB 비밀번호) 생성 후 PostgreSQL 실행
make db-migrate     # DB 스키마 생성
make model-up       # 전용 모델 서버 실행
make setup-models   # 모델 다운로드(약 5.4GB) + 잠금 + 능력 검증
make runner-image   # 테스트를 격리 실행할 Docker 이미지 빌드
make samples        # 연습용 예제 저장소 3개 생성 (선택)
make check          # 모든 줄이 OK인지 확인
```

- `make setup-models`가 이 프로젝트의 유일한 다운로드 단계입니다. Qwen3 8B(Ollama), Qwen 토크나이저, E5-small 임베딩을 받아 버전을 고정하고, 모델이 구조화된 답을 제대로 내는지 10문항으로 시험합니다. 9문항 미만이면 생성 모델은 잠긴 채로 남습니다.
- `make check`에서 `--`로 표시된 줄이 있으면 옆에 적힌 명령을 실행하면 됩니다.
- `.env`에는 로컬 DB 비밀번호가 들어 있습니다. 커밋하거나 공유하지 마세요.

### 3. 실행

```bash
make up             # 앱과 작업 워커 실행
```

브라우저에서 **http://127.0.0.1:8765** 를 엽니다. 왼쪽 아래 "상태"가 **준비됨**이면 쓸 수 있습니다.

### 4. 처음 써 보기

1. 왼쪽 아래 **저장소** → 조사할 Git 저장소의 최상위 폴더 경로를 넣고 "추가"를 누릅니다. 연습이라면 `make samples`로 만든 `samples/tz_cutoff` 폴더의 전체 경로를 넣으세요. 등록, 현재 커밋 고정, 검색 준비(색인)까지 한 번에 합니다.
2. **새 조사** → 실패 로그를 붙여 넣고 "조사 시작". 예제라면 `samples/tz_cutoff.failure.log` 내용을 붙여 넣으면 됩니다.
3. 아니면 **모델에게 질문하기**에서 그 저장소를 고르고 코드에 대해 물어봅니다.

### 평소에는

```bash
make start          # DB, 모델 서버, 앱을 한 번에 켬
make stop           # 모두 끔 (데이터는 유지)
```

### 새 버전 받기

```bash
make stop
git pull
make setup          # 의존성이 바뀌었을 수 있으므로
make db-up && make db-migrate   # 새 DB 변경이 있으면 적용
make start
```

### 잘 안 될 때

| 증상 | 할 일 |
|---|---|
| `Docker가 꺼져 있습니다` | Docker Desktop을 켜고 다시 실행 |
| 화면의 상태가 "준비 필요 N개" | 왼쪽 아래 "상태"를 누르면 무엇이 안 됐고 어떤 명령을 치면 되는지 나옵니다. 터미널에서는 `make check` |
| `ollama CLI가 없습니다` | `brew install ollama` 후 `make model-up` |
| 모델 준비가 `gate_failed` | 모델이 능력 검증을 통과하지 못해 생성이 막힌 상태입니다. 다운로드가 중간에 끊겼을 수 있으니 `make setup-models`를 다시 실행하세요. 검색(E5)은 따로 잠기므로 계속 쓸 수 있습니다 |
| 취소 뒤 "새 추론을 막았습니다" | 이전 생성이 끝났는지 확인하지 못한 상태입니다. 잠시 뒤 다시 시도하거나 `make model-recover` |
| 포트가 이미 쓰이는 중 | 8765, 5433, 11435를 쓰는 다른 프로그램을 끄고 다시 실행 |

로그는 `.agent-service/logs/`(`api.log`, `worker.log`, `ollama.log`)에 남습니다.

### 알아 둘 점

- 수정안 검증은 Docker 안에서 네트워크 없이 돌립니다. 지금 실행 이미지에는 Python 3.13과 pytest만 들어 있어서, 다른 패키지가 필요한 테스트는 격리 실행에서 실패합니다. 원인 찾기와 질문하기는 그런 저장소에서도 쓸 수 있습니다.
- 원본 저장소에는 승인한 수정만 `git apply`로 반영합니다. stage, commit, push는 하지 않습니다.

더 자세한 명령과 화면 설명은 [docs/usage.md](docs/usage.md)에 있습니다.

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
