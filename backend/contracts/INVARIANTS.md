# 스키마 밖의 필수 도메인 규칙

JSON Schema와 OpenAPI를 통과해도 아래 관계 검사가 필요하다. Python 도메인 계층에서 구현하고 FakeModel로 검증한다.

## 세 종류의 그래프

- LangGraph는 실행 흐름이다. 재검색·재실험 루프가 있을 수 있다.
- 캔버스는 판단 관계의 표현이다. 지지·반증·실험 관계를 보여 주며 화면 배치는 실행 정책이 아니다.
- 유효성 계산은 불변 ArtifactRevision의 의존 관계를 사용한다. 이 그래프는 순환이 없어야 한다. 캔버스 선을 그대로 따라 승인이나 유효성을 판정하지 않는다.

ArtifactRevision은 근거·조건·판단·검증에 쓰는 내용의 버전이다. 진행률 같은 운영 상태 변경마다 새 과학적 근거를 만든다는 뜻이 아니다. 새 가설 판단이 관찰을 반영하면 새 revision을 만든다. 예를 들어 H1-r1 → 실험 → 관찰 → H1-r2로 기록하고 과거 H1-r1을 바꿔 순환을 만들지 않는다.

의존 부모는 이미 존재해야 하고 생성 순서가 자식보다 앞서야 한다. 자신·미래·다른 정책 범위의 부모를 거절한다. 모델이 직접 인용한 자료뿐 아니라 해당 호출에 실제로 제공한 자료·조건을 기록한다. 관계가 불완전하면 dependencies_complete=false이며 보수적으로 재검토한다.

## 스코프와 범위

- API와 도구의 모든 ID는 요청 run·repository·snapshot·승인 범위에 속해야 한다.
- source_alias는 해당 모델 호출의 등록된 자료만 가리킨다. 모델이 hash나 경로를 새로 지정해 권한을 얻지 못한다.
- 줄 범위는 1 이상, start ≤ end, 도구 한 번에 최대 80줄이다. 요청한 범위가 자료 안에 있는지 검사한다.
- ActionDecision은 현재 단계에서 허용된 행동이어야 한다. 쓰지 않는 필드는 null 또는 빈 목록이고 필요한 query·target_alias·test_ids는 액션별로 검증한다.

## 조건 비교

실제 manifest의 snapshot_id, source_tree_hash, runner_image_digest, test_profile_id, command_argv, test_ids, fixed_clock_contract와 값, python_version, dependency_lock_hash, network_policy는 같아야 한다. P0에서 허용한 차이는 TZ뿐이다. 시간·실행 ID 등 관측 메타데이터는 비교 해시 밖에 두고 감사 기록에 보존한다.

manifest 누락이나 확인할 수 없는 시각 제어는 unknown이다. 금지된 차이는 incomparable이다. 두 경우 모두 가설을 확정하는 합성 결과를 만들지 않는다. 새 반복 관찰은 fresh_execution=true, reused_from=null이어야 한다. 동일 캐시를 반복 관찰로 세지 않는다.

## 패치와 승인

- UTF-8 바이트 제한은 문자 수 제한과 별도로 검사한다. Python 원본 한 파일, 편집 한 개, 변경 줄 수 제한을 지킨다.
- old_text는 정확히 한 곳에 있어야 한다. 자료·경로·내용 해시·변경 파일·구문·테스트 결과를 서버가 확인한다.
- 승인 ID, patch hash, validation capsule hash, base commit, 대상 원본, TTL·미소비 상태가 모두 맞아야 한다.
- 원본 HEAD·dirty 상태·파일 해시는 반영 직전에 다시 검사한다. 다른 프로세스의 변경을 앱 잠금만으로 완전히 막았다고 가정하지 않는다.
- 파일 쓰기 후 DB 기록 전 중단될 수 있다. 실제 전후 파일 해시를 대조하기 전 무조건 재적용하거나 성공으로 표시하지 않는다.

## 상태와 관찰

- 임베딩 캐시 키에는 접두사·메타데이터·청크를 포함한 실제 모델 입력과 pipeline fingerprint를 사용한다. 경로가 입력에 들어가는 경우 원본 파일 해시만 같다고 벡터를 재사용하지 않는다.
- HypothesisStatus는 당시 판단, Validity는 지정한 target snapshot의 재사용 가능 상태다. 두 상태를 합치지 않는다.
- 같은 원본과 파생 요약은 같은 출처 계보를 유지한다. 새 실행의 동일한 내용이 같은 캐시였다고 해시만으로 단정하지 않는다.
- 이벤트 seq는 run 안에서 단조 증가하고 재연결 중복은 허용한다. API의 최신 상태와 저장 자료가 기준이다.
- position·viewport·색상 변경은 도메인 판정과 승인에 영향을 주지 않는다.

## PostgreSQL 저장 불변식

- app·rag·langgraph는 같은 DB의 별도 스키마다. 별도 앱/체크포인터 연결의 커밋이 원자적으로 묶였다고 가정하지 않는다.
- run별 seq는 카운터 행 잠금 아래 할당한다. 도메인 갱신·카운터·이벤트는 같은 앱 트랜잭션이며 `(run_id, seq)`는 고유하다.
- `(scope, idempotency_key)`는 고유하고 요청 해시가 다르면 같은 키를 재사용하지 않는다.
- 큐 확보 트랜잭션은 짧게 끝내며 모델·사람 대기 동안 행 잠금을 유지하지 않는다. 임대 만료만으로 외부 부작용을 무조건 재실행하지 않는다.
- E5 벡터는 384차원이며 snapshot·embedding_fingerprint·정책 범위를 후보 조회부터 검사한다.
- health.database_ready는 연결·스키마·확장·지원 migration 버전을 포함한다. 미준비 상태를 모델 실패나 코드 원인으로 보고하지 않는다.
