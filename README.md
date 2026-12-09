# WeaVi
논문의 논리를 시각화합니다. 우리는 텍스트로 된 글을 잘 읽지 못하지만, 그림책은 좋아합니다. 마치 어린 아이와 같죠. 보이는 논리맵과 함께 논문을 이해해보세요.

## 1단계 실행 환경

Docker Compose v2로 API를 시작하고 준비 상태를 확인한다.

```sh
docker compose up -d --build --wait api
curl -fsS http://127.0.0.1:8765/healthz
```

Codex Cloud에서 호스트 CA가 필요한 경우 아래 설정으로 빌드하고 실행한다. 같은 셸에서 이후 Compose 명령에도 적용된다. 빌드 시 CA를 임시 마운트하고, 실행 시 워커에는 읽기 전용으로 연결한다.

```sh
export COMPOSE_FILE=compose.yaml:compose.cloud.yaml
docker compose up -d --build --wait api
```

클라우드 워커는 호스트의 프록시 URL과 읽기 전용 `/etc/hosts`를 사용한다. 기본 URL은 `http://proxy:8080`이며, 재개된 환경에서 `proxy`의 현재 주소를 조회한다. 과거 설정으로 생성된 워커에 처음 적용할 때는 진행 중인 분석·질문이 완료된 후 위의 `COMPOSE_FILE` 설정으로 `docker compose up -d --no-deps worker`를 실행한다. 문서와 로그인 정보는 기존 볼륨에 유지된다.

정상 응답은 `{"status":"ready"}`다. SQLite DB는 `/data/logicmap.sqlite3`, 업로드 원본 디렉터리는 `/data/uploads`다. API와 추출 워커가 같은 볼륨 `logicmap_data`를 사용한다. 두 서비스는 시작할 때 기존 문서를 보존하며 DB 스키마를 초기화한다. 같은 Docker 호스트에서 `docker compose down` 후 `docker compose up -d --wait api`로 다시 시작한다. `down -v`는 데이터를 담은 볼륨도 삭제한다.

### PDF 한 편으로 실제 추출 확인

worker의 Codex CLI에 본인 ChatGPT 계정으로 한 번 로그인한다. 로그인 정보는 별도 볼륨 `logicmap_codex_login`에 보관한다. 텍스트 선택이 가능한 PDF를 현재 디렉터리에 `paper.pdf`로 준비한 뒤 실행한다.

```sh
docker compose run --rm worker codex login --device-auth
docker compose run --rm worker codex login status
docker compose run --rm -T -v "$PWD/paper.pdf:/tmp/paper.pdf:ro" worker python -m logicmap.extract /tmp/paper.pdf > graph.json
```

이 수동 검증은 자동 워커를 시작하기 전에 실행한다. worker 사용자가 마운트된 PDF를 읽을 수 있어야 한다. 종료 코드 0이면 출력 파일에 스키마 검증을 통과한 그래프가 들어 있고, 표준 오류에는 노드 수·관계 수·소요 시간이 표시된다.

호스트에 로그인된 Codex CLI가 있다면 저장소 루트에서 아래와 같이 같은 입력과 스키마를 사용할 수 있다. Python 3.12와 Codex CLI 0.172 계열 기준이다.

```sh
python -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
codex login status
.venv/bin/python -m logicmap.extract paper.pdf > graph.json
.venv/bin/python -m unittest discover -s tests -v
```

시연용 공개 논문은 PaSa를 사용했다. 1쪽 초록에 있는 RealScholarQuery 검색 성능 주장과 recall@20, recall@50의 개선 수치(각각 37.78%, 39.90%)를 추출 결과와 대조할 수 있다. [PaSa 논문](https://arxiv.org/abs/2501.10120)

2026-11-30에 ChatGPT 계정으로 로그인한 Docker worker에서 PaSa 15쪽을 추출했다. 25.1초에 노드 8개와 관계 5개가 반환됐고 JSON 스키마 검증을 통과했다. 공백을 정규화해 대조한 결과, 인용문 8개가 모두 PDF 본문에서 확인됐다.

## 2단계 문서 업로드와 작업 조회

한 번에 PDF, Markdown(`.md`), 텍스트(`.txt`) 파일 한 개를 최대 20 MiB까지 받는다. Markdown과 텍스트는 UTF-8로 저장하며 BOM도 인식한다. 원본 파일은 `/data/uploads/<documentId>`에 보관하고, SQLite에는 메타데이터와 페이지별 본문을 저장한다.

문서 API에는 로컬 Bearer 토큰이 필요하다. 최초 설정 때 저장소 루트에서 아래 명령으로 Git이 무시하는 `.env`를 만든다. 기존 `.env`가 있으면 그 파일의 `LOGICMAP_API_TOKEN` 항목을 사용한다.

```sh
(umask 077; set -C; python -c 'import secrets; print("LOGICMAP_API_TOKEN=" + secrets.token_urlsafe(32))' > .env)
docker compose up -d --build --wait api
```

아래 예시는 `.env`에 위 명령으로 만든 토큰이 있는 경우다. `paper.pdf`를 실제 파일 경로로 바꾼다.

```sh
. ./.env
curl --fail-with-body -H "Authorization: Bearer $LOGICMAP_API_TOKEN" \
  -F 'file=@paper.pdf' http://127.0.0.1:8765/api/documents
```

등록되면 HTTP 201과 `{"documentId":"…","jobId":"…"}`를 받는다. 아래 두 번째 명령의 `JOB_ID`에 응답의 `jobId` 값을 넣는다.

```sh
curl -fsS -H "Authorization: Bearer $LOGICMAP_API_TOKEN" http://127.0.0.1:8765/api/documents
curl -fsS -H "Authorization: Bearer $LOGICMAP_API_TOKEN" http://127.0.0.1:8765/api/jobs/JOB_ID
```

| 입력 | 결과 |
| --- | --- |
| 본문이 있는 PDF·md·txt | 작업 상태가 `uploaded`가 된다. 원본과 본문을 저장했고 논리 추출을 기다리는 상태다. |
| 암호화·스캔·파싱 불가 PDF | 작업 상태가 `failed`가 된다. 작업 조회의 `error`에서 이유를 확인할 수 있다. |
| 빈 파일, 잘못된 파일 형식, 용량 초과 | HTTP 4xx로 거부한다. 문서와 작업이 생성되지 않는다. |

문서 목록은 각 문서의 이름, 형식, 문서 ID, 작업 ID와 상태를 반환한다. 1단계에서 만든 문서는 작업 기록이 없어 `jobId`와 `state`가 `null`이다. 작업 조회에서는 `error`와 `attempts`도 볼 수 있다.

## 3단계 자동 추출과 재시도

워커 로그인을 마친 뒤 저장소 루트에서 두 서비스를 시작한다. 2단계에서 이미 업로드한 문서도 대기열에서 순서대로 처리한다.

```sh
docker compose up -d --build --wait
docker compose logs -f worker
```

1. 2단계 업로드 응답의 `jobId`로 작업 상태를 조회한다. 워커가 페이지별 본문을 읽고 추출을 시작하면 `extracting`, 저장까지 마치면 `done`이다. 파싱을 다시 해야 하는 경우에는 `parsing`부터 시작한다.
2. `documentId`로 그래프를 조회한다. 노드마다 원본 페이지(1부터 시작), 페이지별 문자 위치 `charStart`·`charEnd`(끝 제외), 실제 원문 인용문이 있다. 문자 위치는 Python 문자열의 유니코드 코드 포인트 기준이다.
3. 작업이 `failed`면 `error`에서 이유를 확인하고 같은 `jobId`로 재시도한다. 접수 시 HTTP 202가 반환된다. 워커가 다시 가져갈 때 `attempts`가 증가한다. 실행 중이거나 완료된 작업을 재시도하면 HTTP 409가 반환된다.

```sh
. ./.env
curl -fsS -H "Authorization: Bearer $LOGICMAP_API_TOKEN" http://127.0.0.1:8765/api/documents/DOCUMENT_ID/graph
curl --fail-with-body -X POST -H "Authorization: Bearer $LOGICMAP_API_TOKEN" http://127.0.0.1:8765/api/jobs/JOB_ID/retry
```

인용문은 페이지별로 공백·대소문자·줄바꿈 하이픈을 정규화해 찾는다. 정확히 일치하는 구간이 없으면 RapidFuzz로 유사 구간을 찾고, 인용문 전체와 해당 구간의 유사도가 90점 이상일 때 원문 좌표를 저장한다. 원문을 찾지 못한 노드와 그 노드에 연결된 관계는 제외한다. 검증된 노드가 하나도 없으면 작업이 실패한다. 재시도 결과와 완료 상태는 한 트랜잭션에서 교체하므로 저장 실패 시 직전 그래프를 계속 조회할 수 있다.

워커 로그에는 후보 노드 수(`candidates`), 검증 통과 수(`verified`), 처리 시간(`elapsed_s`)이 남는다. 처리 중 워커가 종료되면 다음 시작 때 해당 작업에 실패 이유가 기록되고 같은 ID로 재시도할 수 있다.

### 실제 논문 검증 결과 (2026-11-30)

| 문서 | 쪽수 | 후보 → 원문 검증 통과 | 저장된 관계 | 처리 시간 |
| --- | ---: | ---: | ---: | ---: |
| PaSa | 15 | 9 → 9 | 6 | 63.43초 |
| Meeson 외, 골절 간격과 골유합 연구 | 31 | 7 → 7 | 4 | 30.85초 |

각 인용문을 원본 PDF의 페이지와 문자 범위로 다시 읽어 저장된 텍스트와 대조했다. PaSa의 재현율 비교는 8쪽 표 5, 두 번째 논문의 5주 유합 건수는 23쪽 표 1에서 확인했다. 시간은 워커가 작업을 가져간 순간부터 그래프 저장까지의 실측값이다.

## 4단계 논리 지도와 원문 검증 화면

API와 워커를 시작한 뒤 같은 컴퓨터의 브라우저에서 `http://127.0.0.1:8765/`를 연다. 첫 연결 화면에 로컬 `.env`의 `LOGICMAP_API_TOKEN` 값을 입력한다. 화면은 이 탭의 세션 동안 토큰을 보관한다. 그래프 라이브러리는 앱에 포함돼 있다.

- **문서 보관함**에서 PDF·md·txt를 업로드하거나 다른 문서를 선택한다. 대기 중인 작업은 상태가 갱신되고, 실패 시 이유를 확인한 뒤 **다시 시도**할 수 있다.
- **논문 작성하기**에서 제목을 정하고 주장과 근거를 추가한다. 근거에는 출처 메모와 연결할 주장을 지정할 수 있다. 작성한 노드를 선택한 뒤 **수정**을 누르면 내용과 관계를 바꿀 수 있다.
- **논문 분석하기**로 기존 논문을 업로드한다. 문서가 열려 있을 때는 왼쪽 메뉴에서 작성과 업로드를 시작한다.
- **노드 인젝션**은 오른쪽 아래 말풍선을 노드로 끌어 연다. 말풍선을 먼저 누르고 노드를 선택해도 된다. 현재 대화와 노드의 조합마다 질문을 따로 저장하며, 답변 자료는 해당 노드와 직접 연결된 노드의 인용으로 제한한다.
- **3D 논리 지도**에서 드래그로 회전하고 스크롤로 확대한다. 층을 켜고 끄거나 **연결만 보기**로 선택한 노드 주변을 살펴볼 수 있다.
- 지도나 **노드 목록**에서 주장을 선택하면 **원문 검증** 패널이 문서명·페이지·강조된 구간을 보여 준다. **연결된 노드**를 누르면 해당 근거나 주장으로 이동한다. 노드 목록은 키보드로도 사용할 수 있다.
- 노드 상세 API는 `GET /api/nodes/{id}`이고 기존 로컬 Bearer 토큰을 사용한다. 응답에는 해당 페이지의 원문, 앵커, 방향과 관계 종류를 포함한 이웃 노드가 들어 있다.

4단계 시연에서는 브라우저에서 PaSa PDF를 업로드해 추출 완료까지 28.18초가 걸렸고, 노드 7개와 관계 4개가 표시됐다. 지도에서 선택한 주장은 원본 PDF 3쪽, 그 주장에 연결된 근거는 8쪽의 인용과 일치했다. 데스크톱 화면과 390px 모바일 화면 폭에서 확인했다.

## 5단계 마크다운 노트·내보내기·요약

지도 오른쪽 아래의 **펜**을 노드로 끌면 그 노드의 노트를 읽거나 수정할 수 있다. 한 노드의 메모는 해당 논문의 모든 대화에서 공유된다. 기존에 만든 독립 노트는 문서 보관함에서 다시 열면 작성한 한글·공백·줄바꿈이 그대로 표시된다. 직접 쓴 노트에는 추출 작업이 생기지 않는다. 파일로 업로드한 `.md`는 2단계 업로드 절차에 따라 추출 대상이 된다.

선택한 문서의 **MD 내보내기**를 누르면 직접 작성한 노트는 UTF-8 원문 그대로, 논문은 저장된 논리 구조와 원문 인용을 담은 Markdown 파일로 내려받는다.

| 인증된 요청 | 용도 |
| --- | --- |
| `POST /api/notes` | JSON 문자열 `title`, `body`를 전달해 노트를 저장한다. 성공 시 HTTP 201과 `documentId`, 제목, 본문을 받는다. |
| `GET /api/notes/{documentId}` | 기존 노트의 제목과 본문을 다시 읽는다. |
| `GET /api/documents/{documentId}/export.md` | UTF-8 Markdown 첨부 파일을 받는다. |
| `GET /api/documents/{documentId}/summary` | 현재 처리 상태와 저장된 주장, 각 주장을 직접 지지하는 근거 및 원문 앵커를 JSON으로 조회한다. |

요약 조회와 파일 내보내기는 저장된 결과를 읽는다. 추가 Codex 호출 없이 동작한다. 외부 프로그램에서는 작업 상태 `done`을 확인한 뒤 아래처럼 요약을 조회할 수 있다.

```sh
. ./.env
curl -fsS -H "Authorization: Bearer $LOGICMAP_API_TOKEN" http://127.0.0.1:8765/api/documents/DOCUMENT_ID/summary
```

## 6단계 통합 시연과 데이터 보존

2026-11-30에 Codex 클라우드의 같은 Docker 호스트에서 API와 워커를 `docker compose down`으로 내린 뒤 새 컨테이너로 시작했다.

| 대조 항목 | 실측 결과 |
| --- | --- |
| SQLite 및 원본 파일 | 문서 4건과 작업 3건의 ID·상태·시도 횟수가 같았다. SQLite 무결성 검사와 외래 키 검사를 통과했다. PaSa PDF 681,779바이트와 직접 쓴 노트의 SHA-256도 각각 일치했다. |
| 재시작 전에 저장한 문서 | PaSa의 원문 15쪽, 노드 7개, 관계 4개, 인용 위치, 요약과 Markdown이 같았다. 한글 노트의 원문과 내려받은 Markdown은 줄바꿈을 포함해 133바이트가 같았다. 390px 브라우저에서 두 문서를 원래 ID로 다시 열고 내려받았다. |
| 재시작 후 새 PDF 업로드 | 브라우저에서 PaSa를 새 문서로 올렸다. 실제 워커가 첫 시도에서 30.10초 만에 후보 7개의 원문을 모두 확인하고 관계 4개를 저장했다. 3D 지도에서 클릭한 주장과 근거가 각각 원본 PDF 3쪽과 2쪽에서 강조됐다. Markdown 3,015바이트를 내려받았고 요약의 주장 3개와 연결된 근거가 지도와 같았다. 반복 조회 후에도 추출 시도는 1회였다. |
| 접근 및 인증 | 인증 정보 없이 조회·저장·재시도 등 데이터 API 10개가 모두 HTTP 401을 반환했다. API는 호스트의 `127.0.0.1:8765`에 바인딩됐고 워커는 전용 볼륨에서 기존 ChatGPT 로그인을 다시 사용했다. |
| 오류 처리와 노트 표시 | 390px 브라우저에서 텍스트 없는 PDF의 실패 이유를 확인하고 같은 작업 ID로 재시도했다. 한글 노트에 넣은 HTML 태그는 글자로 표시됐고, 저장·다운로드 뒤에도 원문이 같았다. |

자동화 테스트는 별도 데이터 디렉터리와 가짜 추출 응답으로 실행한다. 개발 의존성을 설치한 뒤 저장소 루트에서 `python -m pytest -q`로 반복할 수 있다. 54개 테스트와 그 안의 하위 사례 35개가 통과했다.

### 내 데이터로 재시작 전후 비교하기

같은 Docker 호스트에서 추출이 완료된 PDF와 직접 저장한 노트를 하나씩 고른다. `GET /api/documents` 응답에서 각각의 `documentId`를 확인해 아래 두 변수에 넣고 저장소 루트에서 실행한다. 진행 중인 추출은 완료된 뒤 서비스를 내린다.

```sh
paper_id='완료된 PDF의 documentId'
note_id='직접 작성한 노트의 documentId'
snapshot_dir=$(mktemp -d)

docker compose exec -T api python - "$paper_id" "$note_id" < scripts/persistence_snapshot.py > "$snapshot_dir/before.json" &&
  docker compose down &&
  docker compose up -d --wait &&
  docker compose exec -T api python - "$paper_id" "$note_id" < scripts/persistence_snapshot.py > "$snapshot_dir/after.json" &&
  diff -u "$snapshot_dir/before.json" "$snapshot_dir/after.json"
```

마지막 `diff`가 출력 없이 종료 코드 0을 반환하면 두 시점의 문서·작업 ID와 상태, 원본 파일, 그래프와 원문 인용, 요약, 두 Markdown 파일이 일치한다. 비교 파일에는 ID·개수·상태·SHA-256 해시가 들어간다. 데이터는 해당 호스트의 `logicmap_data` 볼륨에 남으며, `docker compose down -v`는 이 볼륨까지 삭제한다.
