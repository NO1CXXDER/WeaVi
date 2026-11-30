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
.venv/bin/python -m pip install -r requirements.txt
codex login status
.venv/bin/python -m logicmap.extract paper.pdf > graph.json
.venv/bin/python -m unittest discover -s tests -v
```

시연용 공개 논문은 PaSa를 사용했다. 1쪽 초록에 있는 RealScholarQuery 검색 성능 주장과 recall@20, recall@50의 개선 수치(각각 37.78%, 39.90%)를 추출 결과와 대조할 수 있다. [PaSa 논문](https://arxiv.org/abs/2501.10120)
