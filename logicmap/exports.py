"""Build study summaries and downloadable Markdown from one stored graph snapshot."""

import html
from pathlib import Path
import re
import unicodedata

from .graph_store import get_graph
from .storage import get_note


KINDS = {"claim": "주장", "evidence": "근거", "method": "방법", "assumption": "가정",
         "limitation": "한계", "definition": "정의"}
RELATIONS = {"supports": "지지", "contradicts": "반박", "assumes": "전제", "defines": "정의", "cites": "인용"}


def document_summary(directory: Path, document_id: str) -> dict | None:
    graph = get_graph(directory, document_id, include_document=True)
    if graph is None:
        return None
    claims = {}
    evidence = {}
    for node in graph["nodes"]:
        item = {key: node[key] for key in ("id", "text", "anchor")}
        if node["kind"] == "claim":
            claims[node["id"]] = {**item, "evidence": []}
        elif node["kind"] == "evidence":
            evidence[node["id"]] = item
    for edge in graph["edges"]:
        if edge["relation"] == "supports" and edge["from"] in evidence and edge["to"] in claims:
            claims[edge["to"]]["evidence"].append(evidence[edge["from"]])
    return {
        "documentId": document_id, "title": graph["title"], "type": graph["type"],
        "state": graph["state"], "claims": list(claims.values()),
    }


def _filename(title: str, suffix: str) -> str:
    name = title.replace("\\", "/").rsplit("/", 1)[-1]
    if name.casefold().endswith("." + suffix):
        name = name[:-len(suffix) - 1]
    name = "".join(
        "_" if ch in '<>:"|?*' or unicodedata.category(ch).startswith("C") else ch for ch in name
    )
    # Leave room for the extension on filesystems with a 255-byte component limit.
    stem = name.encode("utf-8")[:240].decode("utf-8", errors="ignore").strip(" .") or "LogicMap"
    return stem + ".md"


def _literal(value: str) -> str:
    # The generated heading or paragraph occupies a single line. Only quotes preserve layout.
    line = html.escape(" ".join(value.split()), quote=False)
    line = re.sub(r"([\\`*_\[\]|~])", r"\\\1", line)
    # Ordinary decimal points, parentheses and hyphens in paper names remain readable.
    line = re.sub(r"^([#+=!-])", r"\\\1", line)
    return re.sub(r"^(\d{1,9})([.)])(?=\s|$)", r"\1\\\2", line)


def markdown_export(directory: Path, document_id: str) -> tuple[str, str] | None:
    note = get_note(directory, document_id)
    if note is not None:
        return _filename(note["title"], "md"), note["body"]

    graph = get_graph(directory, document_id, include_document=True)
    if graph is None:
        return None
    state = "작성 중" if graph["type"] == "draft" else graph["state"] or "작업 기록 없음"
    lines = [f"# {_literal(graph['title'])}", "", f"처리 상태 · {state}", "", "## 논리 노드", ""]
    labels = {}
    for number, node in enumerate(graph["nodes"], start=1):
        label = labels[node["id"]] = f"N{number}"
        anchor = node["anchor"]
        quote = anchor["quote"]
        # A quotation containing Markdown fences must remain literal, including raw HTML.
        fence = "`" * max(3, 1 + max((len(run) for run in re.findall(r"`+", quote)), default=0))
        location = (f"작성 블록 {anchor['page']} · 작성 내용 또는 출처 메모" if node["status"] == "user_created"
                    else f"원문 · {anchor['page']}쪽 · 문자 [{anchor['charStart']}, {anchor['charEnd']})")
        lines.extend([
            f"### {label} · {KINDS[node['kind']]}", "", _literal(node["text"]), "",
            location, "",
            fence, quote, fence, "",
        ])
    if not labels:
        lines.extend(["저장된 논리 노드가 없습니다.", ""])
    lines.extend(["## 관계", ""])
    for edge in graph["edges"]:
        relation = edge["relation"]
        lines.append(f"- {labels[edge['from']]} → {labels[edge['to']]} · {RELATIONS[relation]} ({relation})")
    if not graph["edges"]:
        lines.append("저장된 관계가 없습니다.")
    return _filename(graph["title"], graph["type"]), "\n".join(lines) + "\n"
