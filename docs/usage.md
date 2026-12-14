# Agent Service 사용 설명

이 Mac(127.0.0.1)에서만 동작한다.

## 처음 한 번

```bash
make setup          # uv.lock·yarn.lock 그대로 설치 (uv sync --frozen, yarn install --frozen-lockfile)
make db-up          # .env(권한 600, 로컬 전용 비밀번호) 생성 후 PostgreSQL 17 + pgvector 기동 (127.0.0.1:5433)
make db-migrate     # 역할·스키마(app/rag/langgraph/ext)·확장·마이그레이션·LangGraph 체크포인터 setup
make model-up       # 프로젝트 전용 Ollama 127.0.0.1:11435 (기존 11434는 건드리지 않음)
make setup-models   # 유일한 다운로드 경로: qwen3:8b-q4_K_M, Qwen 토크나이저 파일, E5-small. digest 잠금 + 능력 검증
make samples                             # 통제용 샘플 Git 저장소 3개 (samples/)
make check          # 읽기 전용 준비 상태 확인
```

`setup-models`의 능력 검증(구조화 출력 10문항 중 9개 이상)을 통과하지 못하면 잠금은 `gate_failed`로 남고 **생성 모델 추론은 차단**된다. 검색(E5)은 별도로 잠기므로 계속 쓸 수 있다.

## 실행

```bash
make up             # 프런트 빌드 후 http://127.0.0.1:8765 (API + 화면, 동일 출처)
make worker         # 색인 등 영속 작업 처리 워커 (별도 터미널)
make down           # 앱·전용 모델 서버 종료. DB와 볼륨은 그대로
make dev            # 개발: API 8765(reload) + Vite 127.0.0.1:5173
```

화면: 왼쪽에 **새 조사**, **모델에게 질문하기** 버튼과 조사 기록, 아래에 **저장소**와 **상태**가 있다. 조사 하나를 열면 **결과 · 캔버스 · 비교 실험 · 변경 영향** 탭이 있다.

- **상태**: DB·모델 잠금·전용 모델 서버·Docker·워커 조건. 준비 안 된 항목이 위에, 다음에 칠 명령이 옆에 있다. 왼쪽 아래 "상태"에 한 줄 요약(준비됨 / 작업 중 / 준비 필요 N개)이 늘 보인다.
- **저장소**: Git 저장소 최상위 폴더 경로를 넣고 "추가"를 누르면 등록 → 지금 HEAD 고정(스냅샷) → 색인까지 한 번에 한다. 다른 커밋은 "다른 커밋으로 고정"에서 고른다. "코드에서 찾기"는 조사 때 모델이 쓰는 것과 같은 한국어·영어 검색이고, 결과를 누르면 원본과 일치 줄이 열린다. 제외된 파일은 이유와 함께 보인다.
- **새 조사**: 큰 입력칸에 실패 로그를 붙여 넣고, 아래에서 저장소(색인된 커밋)를 고른 뒤 "조사 시작"을 누른다. 실패 테스트 이름은 로그에서 자동으로 찾고, "조사할 테스트 직접 고르기"에서 바꿀 수 있다. 준비 안 된 항목이 있으면 입력칸 위에 무엇을 켜야 하는지 보인다.
- **모델에게 질문하기**: 잠금된 로컬 모델과 자유롭게 대화한다(`POST /api/v1/chat`, SSE로 한 조각씩). 조사와 같은 규칙을 따른다: 잠금 alias·digest를 먼저 확인하고, temperature 0, 생각 끔, 입력은 문맥 예산(2,600토큰) 안으로 맞춘다(오래된 주고받기부터 빼고, 질문만으로 넘치면 422). 저장소를 고르면 마지막 질문으로 하이브리드 검색을 해 코드 4조각까지 `[S1]` 근거로 주고, 모델에게 근거 안의 지시는 따르지 말라고 한다. 대화는 서버에 저장하지 않고 브라우저(localStorage)에만 남는다. "멈추기"나 창 닫기로 생성이 중간에 끊기면 취소 가드를 남겨, 다음 호출(질문이든 조사든)이 모델 서버가 쉬는지 확인한 뒤에 시작한다. Enter로 보내고 Shift+Enter로 줄을 바꾼다(한글 조합 중 Enter는 보내지 않는다).
- **결과 탭**: 맨 위에 지금 상태와 다음에 할 일이 한 문장으로, 그 아래 네 단계(원인 찾기 → 수정안 검증 → 승인 → 원본 반영)가 보인다. 조사 중에는 지금 하는 일이 실시간으로 바뀐다. 모델은 먼저 실패 테스트를 격리 환경에서 돌려 보고, 거기서 재현되지 않을 때만 질문한다(답을 적으면 재개). 끝나면 "원인 후보"(진단 문장, 주요 가설, 근거 링크)가 보이며 이것은 수정 성공을 뜻하지 않는다. 가설·근거·진행 기록·보고서 전문은 아래에 접혀 있다. 조사 한 건에 2~7분 걸린다(워커 필요: `make up`이 함께 띄운다).
  원인 후보가 나오고 실행 이미지가 준비돼 있으면(`make runner-image`) 수정 단계로 넘어간다: 모델이 수정안을 내고, Docker에서 수정 전/후를 네 번 새로 실행해 검증한다. 최신 수정안이 diff·테스트 결과(실패한 테스트만 펼쳐 보임)·승인 대상(기준 커밋·수정·검증 기록 해시)과 함께 보이고, 먼저 시도한 수정안은 접혀 있다. "이 수정 승인" 후 "원본에 반영"을 누르면 HEAD·작업 트리를 다시 확인하고 `git apply`만 한다(stage·commit·push 없음). 승인은 15분 뒤 만료되고, 원본이 바뀌면 거절된다.
- **캔버스 탭**: 근거·가설·실험·관찰·수정·승인 노드와 서버가 기록한 관계(지지·반증·실험·파생·승인). 노드를 끌면 위치만 저장된다(새로고침 후 복원). 선을 새로 그리거나 지울 수 없다. 노드를 누르면 그 노드의 관계만 강조되고 이름이 보인다(빈 곳을 누르면 해제). 아래 막대에서 관계 종류를 그림에서 숨길 수 있다(관계 수는 그대로 표시). "유효성 기준"에서 다른 스냅샷을 고르면 노드에 현재 기준 유효성 배지가 붙는다.
- **비교 실험 탭**: 가설 두 개를 고르면 고정 조건(스냅샷·트리 해시·실행 이미지·명령·고정 시각·Python·의존성·네트워크)과 허용된 차이(TZ)가 보인다. 실행하면 모델이 가설별 예측을 **먼저** 기록하고, TZ 두 값 × 3회를 새로 실행한다. 조건이 하나라도 다르면 "비교 불가", 확인하지 못하면 "판단 불가"이고 결론을 만들지 않는다. 반복 결과가 다르거나 두 가설의 예측이 같으면 "판별 불가"다. 시각이 고정된 실험이면 대조 팔을 시계를 옮긴 채(그대로·20년 전·11년 뒤) 3회 더 실행해, 결과가 바뀌면 결론을 막는다("실행 중 시계 확인"). 그래서 Docker 실행이 9회다.
- **변경 영향 탭**: 원본 저장소에 새 커밋을 만든 뒤 "HEAD로 스냅샷"으로 새 기준을 만든다. 바뀐 파일, 재검토 필요/알 수 없음/재사용 가능으로 나뉜 결과와 이유, 가설의 당시 판단이 따로 보인다. "평가 기록 + 영향 받은 실험만 재실행"은 평가를 기록하고, 기준 커밋이 바뀐 승인을 만료시키고, 영향 받은 실험만 새 기준으로 다시 돌린다. 기준 커밋이 바뀐 수정안이 있으면 "수정안 새 기준 재검증" → "새 기준에서 다시 검증"으로 같은 편집을 새 기준에서 Docker로 다시 검증하는 새 실행을 만든다(모델 호출 없음). 편집 위치가 바뀌었으면 실행을 만들지 않고 이유를 보여 준다. 통과해도 다시 승인해야 반영된다. 오른쪽 "같은 원본 묶음"은 같은 로그를 여러 역할이 읽어도 "의견 N개, 원본 1개"로 보여 준다.

## Kapitsa로 돌리기 (선택, Qwen3.5-9B + DFlash)

기본은 Ollama + Qwen3-8B다. Apple silicon 전용 엔진 Kapitsa(DFlash 추측 디코딩)로 바꿔 돌릴 수 있다.

```bash
brew install nace-ai/tap/kapitsa && kapitsa update --auto off
kapitsa pull 9b                   # 9.05 GB: 가중치 + MTP 헤드 + DFlash 드래프터 (리비전 고정, 파일 검증)
make kapitsa-up                   # 127.0.0.1:11436 (이 Mac 전용, 문맥 4096, 요청 1개씩, SSD 캐시 끔)
make setup-kapitsa                # 모델 폴더 해시 잠금 + 능력 검증 → .agent-service/model-lock.kapitsa.json
AGENT_SERVICE_CONFIG=config/app.kapitsa.yaml ./scripts/app_server.sh up   # 앱을 Kapitsa로
make eval-corpus-kapitsa          # 같은 평가를 Kapitsa로
```

RAM 24GB에서는 Ollama 8B와 Kapitsa 9B를 같이 올리지 않는다(스왑이 차서 둘 다 느려진다). 바꾸기 전에 다른 쪽을 내린다:
Ollama는 `curl -s http://127.0.0.1:11435/api/generate -d '{"model":"agent-service-qwen3:approved","keep_alive":0}'`, Kapitsa는 `make kapitsa-down`.
모델 파일이 하나라도 바뀌면 호출이 `MODEL_DIGEST_MISMATCH`로 거절된다.

## 검사

```bash
make test           # 모델·DB 없이: pytest + tsc + vitest
make test-db        # 별도 agent_service_test DB로 통합 검사
make eval           # 실제 모델 능력·장애 재현 + 샘플 3개 조사 평가 (전용 서버·resolved 잠금·테스트 DB 필요, 약 10분)
make test-docker    # 실제 Docker 격리 검사 (make runner-image 후)
make eval-retrieval # 합성 질의 18개 검색 Recall@5 (실행 중인 앱 필요) → backend/eval/results/retrieval-*.json
make eval-corpus-retrieval  # 평가 코퍼스(eval/corpus) 질의 40개 검색 (테스트 DB, 모델 불필요)
make eval-corpus            # 평가 코퍼스 버그 20건 + 근거 부족 5건을 실제 8B로 조사 (1~2시간)
                            #   EVAL_CASES=shop-05,tel-02 make eval-corpus 로 일부만
```

결과는 `backend/eval/results/corpus-*.json`에 사례마다 바로 기록된다(중간에 멈춰도 그때까지 남음). 평가 코퍼스는 합성이다.

## 장애와 복구

| 상황 | 보이는 것 | 할 일 |
|---|---|---|
| DB 중단 | 왼쪽 아래 "준비 필요", 상태 화면에 DB 미준비, 모든 데이터 요청 503 `DATABASE_NOT_READY`(재시도 가능), 자동 초기화 없음. 워커는 종료하지 않고 기다린다 | `make db-up` (볼륨 유지). 진행 중이던 작업은 임대가 끝나면 워커가 장부 기준으로 이어 간다 |
| 워커 종료 | 작업이 `queued`/`running`에 머무름 | `./scripts/app_server.sh up` 또는 `make worker`. 승인 대기는 같은 thread로 복원되고 원본 쓰기는 반복되지 않는다 |
| 전용 모델 서버 중단 | "로컬 8B 미준비", 조사 실패 사유 MODEL_UNAVAILABLE | `make model-up` |
| 모델 취소 완료 미확인 (REC-05) | 준비 상태에 "모델 취소 완료 미확인", 새 추론 차단 | 잠시 뒤 다시 확인, 또는 `make model-recover`. 계속되면 `make model-down && make model-up` |
| Docker 제한 초과 | 실행 결과 `timeout`/`resource_limit` (코드 실패와 구분) | 테스트를 줄이거나 `config/app.yaml`의 execution 제한 확인 |
| 새 마이그레이션 파일만 추가함 | 준비 상태 "마이그레이션 버전 N, 필요 N+1 — make db-migrate 후 앱을 다시 시작하세요", 모든 데이터 요청 503 | `make db-migrate` 후 `./scripts/app_server.sh down && ./scripts/app_server.sh up` |
| 반영 직후 크래시 | 수정안 "확인 필요" | 워커가 실제 파일 해시로 대조한다. 다시 적용하지 않는다 |

## DB 백업·복원

```bash
make db-backup          # backups/agent_service_<UTC>.dump (pg_dump custom) + 버전 기록
make db-restore-check   # 최신 백업을 임시 DB에 pg_restore 해 행 수·마이그레이션·확장 버전 대조 후 삭제
```

새 DB로 복원하려면: `./scripts/db.sh psql -d postgres -c "CREATE DATABASE agent_service_restored"` 후
`docker exec -i -e PGPASSWORD=… agent-service-db pg_restore -U agent_service_admin -d agent_service_restored < backups/<파일>.dump`.
DB 백업에는 `.agent-service/blobs`(스냅샷 원본 파일)와 모델 파일이 들어 있지 않다. 같은 시점의 `.agent-service/`를 함께 보관해야 원문 조회가 복원된다.

`make db-down`과 `make down`은 볼륨을 지우지 않는다. 볼륨 삭제 명령은 일부러 제공하지 않는다.
