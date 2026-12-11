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

화면:

- **준비 상태**: DB·모델 잠금·전용 모델 서버·Docker 조건. 실패한 항목이 위에, 다음에 칠 명령이 옆에 있다.
- **근거 검색**: 저장소 경로 등록 → revision 고정(스냅샷) → 색인 → 한국어·영어 검색 → 결과를 누르면 원본과 일치 줄이 열린다. 제외된 파일은 이유와 함께 보인다.
- **실행 접수**: 색인된 스냅샷을 고르고 실패 로그를 붙여 넣으면 로컬 8B가 조사한다. 진행은 실시간으로 보인다. 모델은 먼저 실패 테스트를 격리 환경에서 돌려 보고, 거기서 재현되지 않을 때만 질문한다(답을 적으면 재개). 결과는 "원인 후보(미검증)" 또는 "근거 부족"이며 수정 성공을 뜻하지 않는다. 동작이 바뀌지 않는 수정이나 이미 실패한 수정은 실행하지 않고 보고서에 이유를 적는다. 조사 한 건에 2~7분 걸린다(워커 필요: `make up`이 함께 띄운다).
  원인 후보가 나오고 실행 이미지가 준비돼 있으면(`make runner-image`) 수정 단계로 넘어간다: 모델이 수정안 하나를 내고, Docker에서 수정 전/후를 네 번 새로 실행해 검증한다. 통과한 수정안만 **diff·검증 표·해시**와 함께 승인 대기로 보인다. "이 수정 승인" 후 "원본 작업 트리에 반영"을 누르면 HEAD·작업 트리를 다시 확인하고 `git apply`만 한다(stage·commit·push 없음). 승인은 15분 뒤 만료되고, 원본이 바뀌면 거절된다.
- **조사 캔버스**: 근거·가설·실험·관찰·수정·승인 노드와 서버가 기록한 관계(지지·반증·실험·파생·승인). 노드를 끌면 위치만 저장된다(새로고침 후 복원). 선을 새로 그리거나 지울 수 없다. 노드를 누르면 그 노드의 관계만 강조되고 이름이 보인다(빈 곳을 누르면 해제). 아래 막대에서 관계 종류를 그림에서 숨길 수 있다(관계 수는 그대로 표시). "유효성 기준"에서 다른 스냅샷을 고르면 노드에 현재 기준 유효성 배지가 붙는다.
- **비교 실험**: 가설 두 개를 고르면 고정 조건(스냅샷·트리 해시·실행 이미지·명령·고정 시각·Python·의존성·네트워크)과 허용된 차이(TZ)가 보인다. 실행하면 모델이 가설별 예측을 **먼저** 기록하고, TZ 두 값 × 3회를 새로 실행한다. 조건이 하나라도 다르면 "비교 불가", 확인하지 못하면 "판단 불가"이고 결론을 만들지 않는다. 반복 결과가 다르거나 두 가설의 예측이 같으면 "판별 불가"다. 시각이 고정된 실험이면 대조 팔을 시계를 옮긴 채(그대로·20년 전·11년 뒤) 3회 더 실행해, 결과가 바뀌면 결론을 막는다("실행 중 시계 확인"). 그래서 Docker 실행이 9회다.
- **변경 영향**: 원본 저장소에 새 커밋을 만든 뒤 "HEAD로 스냅샷"으로 새 기준을 만든다. 바뀐 파일, 재검토 필요/알 수 없음/재사용 가능으로 나뉜 결과와 이유, 가설의 당시 판단이 따로 보인다. "평가 기록 + 영향 받은 실험만 재실행"은 평가를 기록하고, 기준 커밋이 바뀐 승인을 만료시키고, 영향 받은 실험만 새 기준으로 다시 돌린다. 기준 커밋이 바뀐 수정안이 있으면 "수정안 새 기준 재검증" → "새 기준에서 다시 검증"으로 같은 편집을 새 기준에서 Docker로 다시 검증하는 새 실행을 만든다(모델 호출 없음). 편집 위치가 바뀌었으면 실행을 만들지 않고 이유를 보여 준다. 통과해도 다시 승인해야 반영된다. 오른쪽 "같은 원본 묶음"은 같은 로그를 여러 역할이 읽어도 "의견 N개, 원본 1개"로 보여 준다.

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
| DB 중단 | 상단 "DB 미준비", 모든 데이터 요청 503 `DATABASE_NOT_READY`(재시도 가능), 자동 초기화 없음. 워커는 종료하지 않고 기다린다 | `make db-up` (볼륨 유지). 진행 중이던 작업은 임대가 끝나면 워커가 장부 기준으로 이어 간다 |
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
