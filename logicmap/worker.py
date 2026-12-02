"""Process document extractions and questions under one Codex login lock."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import fcntl
import logging
from pathlib import Path
import signal
import sqlite3
import subprocess
import time

from . import graph_store, question_store
from .anchors import validate_graph
from .extract import ExtractionError, extract
from .parsing import InvalidUpload, ParseFailure, parse_upload
from .qa import answer_passages, answer_question
from .storage import data_directory, initialize_storage


logger = logging.getLogger(__name__)
POLL_SECONDS = 1.0


@contextmanager
def worker_lock(directory: Path) -> Iterator[None]:
    # Leave the inode in place across restarts. Closing its descriptor releases the lock.
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".worker.lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def process_next(directory: Path, extractor: Callable[..., dict] = extract) -> bool:
    job = graph_store.claim_next(directory)
    if job is None:
        return False

    started = time.monotonic()
    candidates = verified = 0
    failure = "Could not read the saved document."
    try:
        document_id = job["documentId"]
        pages = graph_store.load_pages(directory, document_id)
        if not pages:
            kind, content = graph_store.load_original(directory, document_id)
            pages = parse_upload(kind, content)
        if job["state"] == "parsing":
            graph_store.start_extraction(directory, job)

        failure = "Codex extraction failed. Check CLI login, connectivity and JSON output."
        text = "\n".join(pages)
        focus = job.get("analysisFocus")
        paper_type = job.get("paperType")
        if paper_type:
            raw = extractor(text, focus, paper_type=paper_type)
        else:
            raw = extractor(text, focus) if focus else extractor(text)
        candidates = len(raw["nodes"])
        failure = "No usable graph with verified source anchors."
        graph = validate_graph(raw, pages, paper_type)
        verified = len(graph["nodes"])
        failure = "Could not store the extraction result."
        graph_store.save_result(directory, job, pages, graph)
        state = "done"
    except Exception as error:
        # Job errors and process logs are user-visible. Never include the CLI transcript
        # or a validation exception that could quote parts of the uploaded document.
        if isinstance(error, subprocess.TimeoutExpired):
            failure = "Codex extraction timed out."
        elif isinstance(error, (ExtractionError, InvalidUpload, ParseFailure)):
            failure = str(error)
        graph_store.fail_job(directory, job, failure)
        state = "failed"

    logger.info("job=%s attempt=%s state=%s candidates=%d verified=%d elapsed_s=%.2f",
                job["jobId"], job["attempts"], state, candidates, verified, time.monotonic() - started)
    return True


def process_question(
    directory: Path, answerer: Callable[[list[str], str], tuple[str, list[dict]]] | None = None,
) -> bool:
    question = question_store.claim_next(directory)
    if question is None:
        return False

    started = time.monotonic()
    question_id = question["questionId"]
    failure = "Could not read the saved document."
    try:
        scope = question_store.node_context(directory, question_id)
        history = question_store.history_for_question(directory, question_id)
        failure = "Could not generate a verified answer. Check the Codex login and connection."
        if scope is not None:
            passages, context = scope
            answer, sources = answer_passages(passages, question["prompt"], history, context)
        else:
            pages = graph_store.load_pages(directory, question["documentId"])
            if answerer is None:
                answer, sources = answer_question(pages, question["prompt"], history)
            else:
                answer, sources = answerer(pages, question["prompt"])
        failure = "Could not save the answer."
        question_store.finish(directory, question_id, answer, sources)
        state = "done"
    except Exception as error:
        if isinstance(error, subprocess.TimeoutExpired):
            failure = "Codex question answering timed out."
        elif isinstance(error, ExtractionError):
            failure = str(error)
        question_store.fail(directory, question_id, failure)
        state = "failed"
    logger.info("question=%s state=%s elapsed_s=%.2f", question_id, state, time.monotonic() - started)
    return True


def serve(directory: Path) -> None:
    with worker_lock(directory):
        initialize_storage(directory)
        recover = True
        while True:
            try:
                if recover:
                    graph_store.recover_interrupted(directory)
                    question_store.recover_interrupted(directory)
                    recover = False
                # One turn per queue keeps a burst of uploads or questions from starving the other.
                extracted = process_next(directory)
                answered = process_question(directory)
                if extracted or answered:
                    continue
            except sqlite3.Error:
                # Claiming a job or marking a failure may itself have hit a DB error.
                # Retry recovery under the same lock before taking another job.
                logger.error("Queue storage unavailable. Retrying.")
                recover = True
            time.sleep(POLL_SECONDS)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    def terminate(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    try:
        serve(data_directory())
    except KeyboardInterrupt:
        return 0
    except BlockingIOError:
        logger.error("Another worker already holds the data directory lock.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
