"""Resolve extracted quotations against page text and link only verified nodes."""

from array import array
from collections import Counter
import re
from uuid import uuid4

from rapidfuzz import fuzz

from .paper_types import PROFILES


MIN_SCORE = 90
LEVEL = {"claim": 1, "assumption": 2, "definition": 2, "evidence": 3, "method": 3, "limitation": 3}

# Join words split by a line-end hyphen. Keep ordinary within-line hyphens.
TOKENS = re.compile(
    r"(?P<join>(?<=\w)[-\u00ad\u2010][^\S\r\n]*(?:\r\n?|\n)[^\S\r\n]*(?=\w)|\u00ad)"
    r"|(?P<space>\s+)|[^\s\u00ad\u2010-]+|."
)


def _normalize(source: str) -> tuple[str, array]:
    """Map each character of the normalized text to its source character index."""
    parts = []
    offsets = array("I")
    for match in TOKENS.finditer(source):
        if match.lastgroup == "join":
            continue
        if match.lastgroup == "space":
            parts.append(" ")
            offsets.append(match.start())
            continue
        token = match.group()
        folded = token.casefold()
        parts.append(folded)
        if len(folded) == len(token):
            offsets.extend(range(match.start(), match.end()))
        else:
            # A character such as ß can contribute multiple normalized characters.
            for index, char in enumerate(token, match.start()):
                offsets.extend([index] * len(char.casefold()))
    return "".join(parts), offsets


def _whole_chars(offsets: array, start: int, end: int) -> tuple[int, int]:
    # Never highlight just part of a case-folded source character such as ﬄ.
    while start > 0 and offsets[start - 1] == offsets[start]:
        start -= 1
    while end < len(offsets) and offsets[end - 1] == offsets[end]:
        end += 1
    return start, end


def _match(needle: str, pages: list[tuple[str, array]]) -> tuple[int, int, int] | None:
    if not needle:
        return None
    for index, (page, offsets) in enumerate(pages):
        start = page.find(needle)
        while start >= 0:
            end = start + len(needle)
            if _whole_chars(offsets, start, end) == (start, end):
                return index, offsets[start], offsets[end - 1] + 1
            start = page.find(needle, start + 1)

    best = None
    best_score = MIN_SCORE
    for index, (page, offsets) in enumerate(pages):
        if not page.strip():
            continue
        alignment = fuzz.partial_ratio_alignment(needle, page, score_cutoff=best_score)
        if alignment is None:
            continue
        start, end = _whole_chars(offsets, alignment.dest_start, alignment.dest_end)
        # A tiny page contained in a long fabricated quotation can get 100%
        # partial similarity. Require the whole quotation to fit this span.
        score = fuzz.ratio(needle, page[start:end])
        if score >= MIN_SCORE and (best is None or score > best_score):
            best_score = score
            best = (index, offsets[start], offsets[end - 1] + 1)
    return best


def validate_graph(raw_graph: dict, pages: list[str], paper_type: str | None = None) -> dict:
    """Convert a schema-checked extraction to nodes with page-relative character offsets."""
    normalized = [_normalize(page) for page in pages]
    counts = Counter(node["tempId"] for node in raw_graph["nodes"])
    node_ids = {}
    nodes = []
    for node in raw_graph["nodes"]:
        temp_id = node["tempId"]
        level = node["level"] if paper_type else LEVEL[node["kind"]]
        if paper_type and f'{node["kind"]}:{level}' not in PROFILES[paper_type]["roles"]:
            continue
        if counts[temp_id] != 1:
            continue
        quote, _ = _normalize(node["anchor"]["quote"])
        span = _match(quote.strip(), normalized)
        if span is None:
            continue
        index, start, end = span
        node_id = str(uuid4())
        node_ids[temp_id] = node_id
        nodes.append({
            "id": node_id, "kind": node["kind"], "level": level,
            "text": node["text"], "status": "ai_extracted", "confidence": node["confidence"],
            "anchor": {"page": index + 1, "charStart": start, "charEnd": end,
                       "quote": pages[index][start:end]},
        })
    if not nodes:
        raise ValueError("No nodes have a verified source anchor.")

    edges = []
    seen = set()
    for edge in raw_graph["edges"]:
        source, target, relation = edge["from"], edge["to"], edge["relation"]
        key = (source, target, relation)
        if source not in node_ids or target not in node_ids or key in seen:
            continue
        seen.add(key)
        edges.append({
            "id": str(uuid4()), "from": node_ids[source], "to": node_ids[target],
            "relation": relation,
        })
    return {"nodes": nodes, "edges": edges}
