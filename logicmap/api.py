import asyncio
import hashlib
import os
import secrets
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, BinaryIO, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError
from python_multipart.exceptions import MultipartParseError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from . import drafts, question_store, session_store
from .exports import document_summary, markdown_export
from .graph_store import get_graph, get_node, retry_job
from .paper_types import PROFILES, recommend
from .parsing import InvalidUpload, ParseFailure, parse_upload
from .storage import (
    check_storage, create_project, data_directory, delete_document, DocumentBusyError, delete_project, get_job, get_note, initialize_storage,
    list_documents, list_projects, move_document, read_node_note, save_node_note, register_upload, rename_project, save_note,
)


MAX_UPLOAD_BYTES = 20 * 1024 * 1024
REQUEST_OVERHEAD_BYTES = 64 * 1024
MAX_PROMPT_CHARS = 2000


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.data_dir = data_directory()
    initialize_storage(app.state.data_dir)
    # PyMuPDF requires serial access. Keep parsing off the HTTP event loop.
    with ThreadPoolExecutor(max_workers=1) as executor:
        app.state.upload_executor = executor
        yield


app = FastAPI(title="WeaVi", lifespan=lifespan)


@app.get("/healthz")
def health() -> dict[str, str]:
    try:
        check_storage(app.state.data_dir)
    except (OSError, sqlite3.Error) as error:
        raise HTTPException(status_code=503, detail="Storage unavailable") from error
    return {"status": "ready"}


def require_token(credentials: Annotated[HTTPAuthorizationCredentials | None,
                                          Depends(HTTPBearer(auto_error=False))]) -> None:
    token = os.environ.get("LOGICMAP_API_TOKEN")
    if not token:
        raise HTTPException(503, "Set LOGICMAP_API_TOKEN to enable the document API.")
    if credentials is None or not secrets.compare_digest(credentials.credentials.encode(), token.encode()):
        raise HTTPException(401, "Invalid local token.", headers={"WWW-Authenticate": "Bearer"})


api = APIRouter(prefix="/api", dependencies=[Depends(require_token)])


def save_upload(
    directory: Path, filename: str, stream: BinaryIO, analysis_focus: str = "", project_id: str | None = None,
    paper_type: str | None = None, preview: bool = False
) -> dict:
    title = filename.replace("\\", "/").rsplit("/", 1)[-1]
    kind = Path(title).suffix.lower().lstrip(".")
    if kind not in {"pdf", "md", "txt"}:
        raise HTTPException(415, "Expected a .pdf, .md or .txt file.")
    content = stream.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File exceeds the upload limit.")
    try:
        pages = parse_upload(kind, content)
    except InvalidUpload as error:
        raise HTTPException(422, str(error)) from error
    except ParseFailure as error:
        if preview:
            return {"recommended": None}
        return register_upload(directory, title, kind, content, [], str(error), analysis_focus, project_id, paper_type)
    if preview:
        return {"recommended": recommend(title, pages)}
    return register_upload(directory, title, kind, content, pages, None, analysis_focus, project_id, paper_type)


async def bounded_body(request: Request, limit: int | None = None):
    if limit is None:
        limit = MAX_UPLOAD_BYTES + REQUEST_OVERHEAD_BYTES
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > limit:
            raise HTTPException(413, "Request exceeds the size limit.")
        yield chunk


@api.post("/paper-type-preview")
@api.post("/documents", status_code=201, openapi_extra={"requestBody": {
    "required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"],
        "properties": {"file": {"type": "string", "format": "binary"},
                       "paperType": {"type": "string", "enum": list(PROFILES)},
                       "analysisFocus": {"type": "string", "maxLength": MAX_PROMPT_CHARS},
                       "projectId": {"type": "string"}},
    }}},
}})
async def upload_document(request: Request) -> dict:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "multipart/form-data":
        raise HTTPException(415, "Expected a multipart/form-data upload.")

    try:
        form = await MultiPartParser(request.headers, bounded_body(request), max_files=1, max_fields=3).parse()
    except (MultiPartException, MultipartParseError, ValueError) as error:
        raise HTTPException(400, "Invalid multipart upload.") from error
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            raise HTTPException(422, "Supply a file in the 'file' field.")
        focus = form.get("analysisFocus", "")
        project_id = form.get("projectId")
        paper_type = form.get("paperType")
        if (set(form.keys()) - {"file", "analysisFocus", "projectId", "paperType"} or
                (paper_type is not None and (not isinstance(paper_type, str) or paper_type not in PROFILES)) or
                len(form.multi_items()) != len(form) or not isinstance(focus, str) or
                (project_id is not None and not isinstance(project_id, str))):
            raise HTTPException(422, "Unexpected or duplicate multipart field.")
        if len(focus) > MAX_PROMPT_CHARS:
            raise HTTPException(422, "Analysis focus must be 2000 characters or fewer.")
        return await asyncio.get_running_loop().run_in_executor(
            request.app.state.upload_executor, save_upload,
            request.app.state.data_dir, upload.filename, upload.file, focus.strip(), project_id, paper_type,
            request.url.path.endswith("/paper-type-preview"),
        )
    except KeyError as error:
        raise HTTPException(404, "Unknown project.") from error
    finally:
        await form.close()


class NoteInput(BaseModel):
    title: StrictStr
    body: StrictStr
    projectId: StrictStr | None = None


class ProjectInput(BaseModel):
    name: StrictStr


class ProjectAssignment(BaseModel):
    projectId: StrictStr | None


class NewSessionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr
    documentId: StrictStr
    projectId: StrictStr | None = None


class SessionChanges(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: StrictStr | None = None
    projectId: StrictStr | None = None


class QuestionInput(BaseModel):
    prompt: StrictStr


async def read_json(request: Request, model: type[BaseModel], *, limit: int | None = None):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "Expected an application/json request.")
    raw = bytearray()
    async for chunk in bounded_body(request, limit):
        raw.extend(chunk)
    try:
        return model.model_validate_json(raw)
    except ValidationError as error:
        raise HTTPException(422, "Supply valid UTF-8 JSON with the required text fields.") from error


def json_request(model: type[BaseModel]) -> dict:
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": model.model_json_schema()}}}}


def checked_title(value: str) -> str:
    title = value.strip()
    if not title or len(title) > 200 or len(title.splitlines()) != 1 or any(ord(c) < 32 for c in title):
        raise HTTPException(422, "Supply a single-line title of 1 to 200 characters.")
    return title


class DraftTitle(BaseModel):
    title: StrictStr


class DraftBlock(BaseModel):
    id: StrictStr | None = None
    revision: int
    kind: Literal["claim", "evidence"]
    text: StrictStr
    source: StrictStr = ""
    claims: list[StrictStr] = []


@api.post("/drafts", status_code=201)
def new_draft(payload: DraftTitle, request: Request):
    return drafts.create(request.app.state.data_dir, checked_title(payload.title))


@api.post("/drafts/{document_id}/blocks")
def save_block(document_id: str, payload: DraftBlock, request: Request):
    if not payload.text.strip() or len(payload.text) > 8000 or len(payload.source) > 8000:
        raise HTTPException(422, "Invalid draft block")
    try:
        return drafts.save_block(request.app.state.data_dir, document_id, payload)
    except KeyError as error:
        raise HTTPException(404, "Unknown draft or block") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


class InjectionInput(BaseModel):
    parentId: StrictStr | None = None
    title: StrictStr


@api.post("/nodes/{node_id}/session")
def inject(node_id: str, payload: InjectionInput, request: Request):
    try:
        return session_store.inject(request.app.state.data_dir, node_id, payload.parentId, checked_title(payload.title))
    except KeyError as error:
        raise HTTPException(404, "Unknown node or conversation") from error


@api.get("/sessions")
def sessions(request: Request) -> list[dict]:
    return session_store.list_sessions(request.app.state.data_dir)


@api.post("/sessions", status_code=201, openapi_extra=json_request(NewSessionInput))
async def new_session(request: Request) -> dict:
    payload = await read_json(request, NewSessionInput, limit=REQUEST_OVERHEAD_BYTES)
    try:
        return await run_in_threadpool(
            session_store.create, request.app.state.data_dir, payload.documentId, checked_title(payload.title),
            payload.projectId,
        )
    except KeyError as error:
        raise HTTPException(404, "Unknown document or project.") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@api.patch("/sessions/{session_id}", openapi_extra=json_request(SessionChanges))
async def change_session(request: Request, session_id: str) -> dict:
    payload = await read_json(request, SessionChanges, limit=REQUEST_OVERHEAD_BYTES)
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(422, "Supply a title or a projectId.")
    if "title" in changes:
        changes["title"] = checked_title(payload.title or "")
    try:
        return await run_in_threadpool(session_store.update, request.app.state.data_dir, session_id, changes)
    except KeyError as error:
        raise HTTPException(404, "Unknown session or project.") from error


@api.get("/projects")
def projects(request: Request) -> list[dict]:
    return list_projects(request.app.state.data_dir)


@api.post("/projects", status_code=201, openapi_extra=json_request(ProjectInput))
async def new_project(request: Request) -> dict:
    payload = await read_json(request, ProjectInput, limit=REQUEST_OVERHEAD_BYTES)
    return await run_in_threadpool(create_project, request.app.state.data_dir, checked_title(payload.name))


@api.patch("/projects/{project_id}", openapi_extra=json_request(ProjectInput))
async def change_project_name(request: Request, project_id: str) -> dict:
    payload = await read_json(request, ProjectInput, limit=REQUEST_OVERHEAD_BYTES)
    try:
        return await run_in_threadpool(rename_project, request.app.state.data_dir, project_id, checked_title(payload.name))
    except KeyError as error:
        raise HTTPException(404, "Unknown project.") from error


@api.delete("/projects/{project_id}", status_code=204, response_class=Response)
def remove_project(request: Request, project_id: str) -> Response:
    try:
        delete_project(request.app.state.data_dir, project_id)
    except KeyError as error:
        raise HTTPException(404, "Unknown project.") from error
    return Response(status_code=204)


@api.delete("/documents/{document_id}", status_code=204, response_class=Response)
def remove_document(request: Request, document_id: str) -> Response:
    try:
        delete_document(request.app.state.data_dir, document_id)
    except KeyError as error:
        raise HTTPException(404, "논문을 찾을 수 없습니다.") from error
    except DocumentBusyError as error:
        raise HTTPException(409, "분석이나 답변 생성이 끝난 뒤 삭제할 수 있습니다.") from error
    return Response(status_code=204)


@api.patch("/documents/{document_id}/project", openapi_extra=json_request(ProjectAssignment))
async def assign_project(request: Request, document_id: str) -> dict:
    payload = await read_json(request, ProjectAssignment, limit=REQUEST_OVERHEAD_BYTES)
    try:
        return await run_in_threadpool(move_document, request.app.state.data_dir, document_id, payload.projectId)
    except KeyError as error:
        raise HTTPException(404, "Unknown document or project.") from error


@api.post("/notes", status_code=201, openapi_extra=json_request(NoteInput))
async def create_note(request: Request) -> dict:
    note = await read_json(request, NoteInput)
    title = checked_title(note.title)
    if not note.body.strip():
        raise HTTPException(422, "The note body is empty.")
    if len(note.body.encode("utf-8")) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Note exceeds the size limit.")
    try:
        return await run_in_threadpool(save_note, request.app.state.data_dir, title, note.body, note.projectId)
    except KeyError as error:
        raise HTTPException(404, "Unknown project.") from error


@api.get("/notes/{document_id}")
def read_note(request: Request, document_id: str) -> dict:
    note = get_note(request.app.state.data_dir, document_id)
    if note is None:
        raise HTTPException(404, "Unknown note.")
    return note


async def question_prompt(request: Request) -> str:
    # Leave space for a Unicode prompt encoded as JSON escape sequences.
    question = await read_json(request, QuestionInput, limit=REQUEST_OVERHEAD_BYTES)
    prompt = question.prompt.strip()
    if not prompt or len(question.prompt) > MAX_PROMPT_CHARS:
        raise HTTPException(422, "Supply a question of 1 to 2000 characters.")
    return prompt


@api.post("/sessions/{session_id}/questions", status_code=202, openapi_extra=json_request(QuestionInput))
async def ask_in_session(request: Request, session_id: str) -> dict:
    prompt = await question_prompt(request)
    try:
        return await run_in_threadpool(question_store.enqueue_in_session, request.app.state.data_dir, session_id, prompt)
    except KeyError as error:
        raise HTTPException(404, "Unknown session.") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@api.get("/sessions/{session_id}/questions")
def session_questions(request: Request, session_id: str) -> list[dict]:
    try:
        return question_store.recent_in_session(request.app.state.data_dir, session_id)
    except KeyError as error:
        raise HTTPException(404, "Unknown session.") from error


@api.get("/sessions/{session_id}/questions/{question_id}")
def session_question(request: Request, session_id: str, question_id: str) -> dict:
    question = question_store.get_in_session(request.app.state.data_dir, session_id, question_id)
    if question is None:
        raise HTTPException(404, "Unknown question.")
    return question


@api.post("/documents/{document_id}/questions", status_code=202, openapi_extra=json_request(QuestionInput))
async def ask_question(request: Request, document_id: str) -> dict:
    prompt = await question_prompt(request)
    try:
        return await run_in_threadpool(question_store.enqueue, request.app.state.data_dir, document_id, prompt)
    except KeyError as error:
        raise HTTPException(404, "Unknown document.") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@api.get("/documents/{document_id}/questions")
def recent_questions(request: Request, document_id: str) -> list[dict]:
    try:
        return question_store.recent(request.app.state.data_dir, document_id)
    except KeyError as error:
        raise HTTPException(404, "Unknown document.") from error


@api.get("/documents/{document_id}/questions/{question_id}")
def read_question(request: Request, document_id: str, question_id: str) -> dict:
    question = question_store.get(request.app.state.data_dir, document_id, question_id)
    if question is None:
        raise HTTPException(404, "Unknown question.")
    return question


@api.get("/documents/{document_id}/summary")
def summary(request: Request, document_id: str) -> dict:
    result = document_summary(request.app.state.data_dir, document_id)
    if result is None:
        raise HTTPException(404, "Unknown document.")
    return result


@api.get("/documents/{document_id}/export.md", response_class=Response,
         responses={200: {"content": {"text/markdown": {"schema": {"type": "string"}}}}})
def export_markdown(request: Request, document_id: str) -> Response:
    result = markdown_export(request.app.state.data_dir, document_id)
    if result is None:
        raise HTTPException(404, "Unknown document.")
    filename, content = result
    return Response(content, media_type="text/markdown; charset=utf-8", headers={
        "Content-Disposition": f"""attachment; filename="export.md"; filename*=UTF-8''{quote(filename, safe="")}""",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })


@api.get("/documents")
def documents(request: Request) -> list[dict]:
    return list_documents(request.app.state.data_dir)


@api.get("/jobs/{job_id}")
def job(request: Request, job_id: str) -> dict:
    result = get_job(request.app.state.data_dir, job_id)
    if result is None:
        raise HTTPException(404, "Unknown job.")
    return result


@api.post("/jobs/{job_id}/retry", status_code=202)
def retry(request: Request, job_id: str) -> dict:
    try:
        return retry_job(request.app.state.data_dir, job_id)
    except KeyError as error:
        raise HTTPException(404, "Unknown job.") from error
    except ValueError as error:
        raise HTTPException(409, "Only failed jobs can be retried.") from error


class PaperTypeInput(BaseModel):
    paperType: Literal["empirical", "review", "theoretical"]


@api.post("/documents/{document_id}/reanalyze", status_code=202)
def reanalyze(document_id: str, body: PaperTypeInput, request: Request):
    from .graph_store import queue_reanalysis
    if not queue_reanalysis(request.app.state.data_dir, document_id, body.paperType):
        raise HTTPException(409, "The document is unavailable or analysis is already in progress.")
    return {"state": "uploaded"}


@api.get("/documents/{document_id}/graph")
def graph(request: Request, document_id: str) -> dict:
    result = get_graph(request.app.state.data_dir, document_id)
    if result is None:
        raise HTTPException(404, "Unknown document.")
    return result


class NodeNoteInput(BaseModel):
    revision: int
    body: StrictStr


@api.get("/nodes/{node_id}/note")
def node_note(node_id: str, request: Request):
    try:
        return read_node_note(request.app.state.data_dir, node_id)
    except KeyError as error:
        raise HTTPException(404, "Unknown node") from error


@api.put("/nodes/{node_id}/note")
def update_node_note(node_id: str, payload: NodeNoteInput, request: Request):
    if len(payload.body) > 40000 or payload.revision < 0:
        raise HTTPException(422, "Invalid note")
    try:
        return save_node_note(request.app.state.data_dir, node_id, payload.body, payload.revision)
    except KeyError as error:
        raise HTTPException(404, "Unknown node") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@api.get("/nodes/{node_id}")
def node_detail(request: Request, node_id: str) -> dict:
    result = get_node(request.app.state.data_dir, node_id)
    if result is None:
        raise HTTPException(404, "Unknown node.")
    return result


app.include_router(api)

WEB_DIR = Path(__file__).with_name("web")


def web_asset_prefix(directory: Path) -> str:
    # A change to any module must also invalidate cached modules that import it.
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return "/assets/" + digest.hexdigest()[:16]


WEB_PREFIX = web_asset_prefix(WEB_DIR)
WORKSPACE_HTML = (WEB_DIR / "index.html").read_text(encoding="utf-8").replace(
    '="/assets/', f'="{WEB_PREFIX}/',
)
app.mount(WEB_PREFIX, StaticFiles(directory=WEB_DIR), name="workspace_assets")
app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")


@app.get("/", include_in_schema=False)
def workspace() -> HTMLResponse:
    return HTMLResponse(WORKSPACE_HTML, headers={"Cache-Control": "no-cache"})
