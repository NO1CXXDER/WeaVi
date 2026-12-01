import asyncio
import os
import secrets
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, BinaryIO
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictStr, ValidationError
from python_multipart.exceptions import MultipartParseError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from . import question_store
from .exports import document_summary, markdown_export
from .graph_store import get_graph, get_node, retry_job
from .parsing import InvalidUpload, ParseFailure, parse_upload
from .storage import (
    check_storage, data_directory, get_job, get_note, initialize_storage, list_documents,
    register_upload, save_note,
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


app = FastAPI(title="LogicMap", lifespan=lifespan)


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


def save_upload(directory: Path, filename: str, stream: BinaryIO, analysis_focus: str = "") -> dict:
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
        return register_upload(directory, title, kind, content, [], str(error), analysis_focus)
    return register_upload(directory, title, kind, content, pages, None, analysis_focus)


async def bounded_body(request: Request, limit: int | None = None):
    if limit is None:
        limit = MAX_UPLOAD_BYTES + REQUEST_OVERHEAD_BYTES
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > limit:
            raise HTTPException(413, "Request exceeds the size limit.")
        yield chunk


@api.post("/documents", status_code=201, openapi_extra={"requestBody": {
    "required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"],
        "properties": {"file": {"type": "string", "format": "binary"},
                       "analysisFocus": {"type": "string", "maxLength": MAX_PROMPT_CHARS}},
    }}},
}})
async def upload_document(request: Request) -> dict:
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "multipart/form-data":
        raise HTTPException(415, "Expected a multipart/form-data upload.")

    try:
        form = await MultiPartParser(request.headers, bounded_body(request), max_files=1, max_fields=1).parse()
    except (MultiPartException, MultipartParseError, ValueError) as error:
        raise HTTPException(400, "Invalid multipart upload.") from error
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile) or not upload.filename:
            raise HTTPException(422, "Supply a file in the 'file' field.")
        focus = form.get("analysisFocus", "")
        if set(form.keys()) - {"file", "analysisFocus"} or not isinstance(focus, str):
            raise HTTPException(422, "Unexpected multipart field.")
        if len(focus) > MAX_PROMPT_CHARS:
            raise HTTPException(422, "Analysis focus must be 2000 characters or fewer.")
        return await asyncio.get_running_loop().run_in_executor(
            request.app.state.upload_executor, save_upload,
            request.app.state.data_dir, upload.filename, upload.file, focus.strip(),
        )
    finally:
        await form.close()


class NoteInput(BaseModel):
    title: StrictStr
    body: StrictStr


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


@api.post("/notes", status_code=201, openapi_extra={"requestBody": {
    "required": True, "content": {"application/json": {"schema": NoteInput.model_json_schema()}},
}})
async def create_note(request: Request) -> dict:
    note = await read_json(request, NoteInput)
    title = note.title.strip()
    if not title or len(title) > 200 or len(title.splitlines()) != 1 or any(ord(c) < 32 for c in title):
        raise HTTPException(422, "Supply a single-line title of 1 to 200 characters.")
    if not note.body.strip():
        raise HTTPException(422, "The note body is empty.")
    if len(note.body.encode("utf-8")) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Note exceeds the size limit.")
    return await run_in_threadpool(save_note, request.app.state.data_dir, title, note.body)


@api.get("/notes/{document_id}")
def read_note(request: Request, document_id: str) -> dict:
    note = get_note(request.app.state.data_dir, document_id)
    if note is None:
        raise HTTPException(404, "Unknown note.")
    return note


@api.post("/documents/{document_id}/questions", status_code=202, openapi_extra={"requestBody": {
    "required": True, "content": {"application/json": {"schema": QuestionInput.model_json_schema()}},
}})
async def ask_question(request: Request, document_id: str) -> dict:
    # Leave space for a Unicode prompt encoded as JSON escape sequences.
    question = await read_json(request, QuestionInput, limit=REQUEST_OVERHEAD_BYTES)
    prompt = question.prompt.strip()
    if not prompt or len(question.prompt) > MAX_PROMPT_CHARS:
        raise HTTPException(422, "Supply a question of 1 to 2000 characters.")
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


@api.get("/documents/{document_id}/graph")
def graph(request: Request, document_id: str) -> dict:
    result = get_graph(request.app.state.data_dir, document_id)
    if result is None:
        raise HTTPException(404, "Unknown document.")
    return result


@api.get("/nodes/{node_id}")
def node_detail(request: Request, node_id: str) -> dict:
    result = get_node(request.app.state.data_dir, node_id)
    if result is None:
        raise HTTPException(404, "Unknown node.")
    return result


app.include_router(api)

WEB_DIR = Path(__file__).with_name("web")
app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")


@app.get("/", include_in_schema=False)
def workspace() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})
