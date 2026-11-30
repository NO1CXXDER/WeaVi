# LogicMap
논문의 논리를 시각화합니다. 우리는 텍스트로 된 글을 잘 읽지 못하지만, 그림책은 좋아합니다. 마치 어린 아이와 같죠. 보이는 논리맵과 함께 논문을 이해해보세요.

## 1단계 실행 환경

Docker Compose v2로 API를 시작하고 준비 상태를 확인한다.

```sh
docker compose up -d --build --wait api
curl -fsS http://127.0.0.1:8765/healthz
```

Codex Cloud처럼 패키지 다운로드에 호스트의 CA 번들이 필요한 환경은 아래처럼 빌드한다. CA 번들은 빌드할 때만 마운트된다.

```sh
docker build --secret id=build_ca,src=/etc/ssl/certs/ca-certificates.crt -t logicmap:local .
docker compose up -d --no-build --wait api
```

정상 응답은 `{"status":"ready"}`다. SQLite DB는 `/data/logicmap.sqlite3`, 업로드 원본 디렉터리는 `/data/uploads`다. API와 일회성 worker가 같은 볼륨 `logicmap_data`를 사용한다. `docker compose run --rm worker`는 같은 DB를 다시 초기화하며 기존 문서를 보존한다. 같은 Docker 호스트에서 `docker compose down` 후 `docker compose up -d --wait api`로 다시 시작한다. `down -v`는 데이터를 담은 볼륨도 삭제한다.

### PDF 한 편으로 실제 추출 확인

worker의 Codex CLI에 본인 ChatGPT 계정으로 한 번 로그인한다. 로그인 정보는 별도 볼륨 `logicmap_codex_login`에 보관한다. 텍스트 선택이 가능한 PDF를 현재 디렉터리에 `paper.pdf`로 준비한 뒤 실행한다.

```sh
docker compose run --rm worker codex login --device-auth
docker compose run --rm worker codex login status
docker compose run --rm -T -v "$PWD/paper.pdf:/tmp/paper.pdf:ro" worker python -m logicmap.extract /tmp/paper.pdf > graph.json
```

worker 사용자가 마운트된 PDF를 읽을 수 있어야 한다. 종료 코드 0이면 출력 파일에 스키마 검증을 통과한 그래프가 들어 있고, 표준 오류에는 노드 수·관계 수·소요 시간이 표시된다. 이 단계에서는 추출을 수동으로 실행한다.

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
