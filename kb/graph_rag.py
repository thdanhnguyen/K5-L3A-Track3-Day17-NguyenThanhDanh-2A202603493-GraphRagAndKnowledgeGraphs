"""Part 6 — GraphRAG: answer by walking the knowledge graph, not by ranking chunks.

    seeds     entities/symbols named in the question  +  pages BM25 likes best
    expand    breadth-first walk up to `hops`, skipping structural edges and hub nodes
    textualize  typed facts  "head -[REL]-> tail  (source; evidence)"  + best chunk per reached page

Global/community summaries (Edge et al., 2024) are a stretch goal; this is the *local* variant.

    python -m kb.graph_rag "Can I use the 3D view together with map mode?"
    python -m kb.graph_rag --related "map mode"
"""
from __future__ import annotations

import argparse
import re
from collections import deque
from functools import lru_cache

from . import llm
from .flat_rag import generate
from .graph_build import canon, load
from .retriever import get_retriever, tokenize

SKIP_RELATIONS = {"IN_SECTION", "NEXT", "MEMBER_OF"}   # structural: they connect everything to everything
HUB_DEGREE = 40                                        # do not expand *through* nodes busier than this
MAX_FACTS = 40
MAX_PAGES = 6


@lru_cache(maxsize=1)
def graph():
    return load()


def _label(g, n: str) -> str:
    return g.nodes[n].get("label", n)


# --------------------------------------------------------------------------- seeds
def seeds(question: str, g=None, k_pages: int = 3) -> list[str]:
    """Return seed node ids for the question, most specific first, no duplicates:
      1. every Symbol / Entity node whose canonical label occurs in the question
         (match whole words; for single-word labels require length >= 4 to avoid noise),
      2. the pages of the top-`k_pages` BM25 chunks for the question ("page:<slug>").
    """
    g = g or graph()
    question_lower = question.lower()
    matched_nodes: list[tuple[int, str]] = []
    for node_id, node_data in g.nodes(data=True):
        if not node_id.startswith(("sym:", "ent:")):
            continue
        canonical_label = canon(node_data.get("label", ""))
        if not canonical_label:
            continue
        if " " not in canonical_label and "." not in canonical_label and len(canonical_label) < 4:
            continue
        if re.search(r"(?<![a-z0-9_])" + re.escape(canonical_label) + r"(?![a-z0-9_])", question_lower):
            matched_nodes.append((-len(canonical_label), node_id))
    matched_nodes.sort()
    seed_nodes = [node_id for _, node_id in matched_nodes]
    seen_nodes = set(seed_nodes)
    added_pages = 0
    for chunk in get_retriever().search(question, k_pages * 3):
        page_node = f"page:{chunk['slug']}"
        if page_node in g and page_node not in seen_nodes:
            seed_nodes.append(page_node)
            seen_nodes.add(page_node)
            added_pages += 1
            if added_pages >= k_pages:
                break
    return seed_nodes


# --------------------------------------------------------------------------- expand
def expand(g, start: list[str], hops: int = 2) -> tuple[set[str], list[tuple]]:
    """Breadth-first walk from the seeds over edges in BOTH directions (g.out_edges and
    g.in_edges), up to `hops` steps. Ignore edges whose relation is in SKIP_RELATIONS.
    A node with total degree > HUB_DEGREE may be reached but is not expanded further
    (seeds are always expanded). Returns (visited nodes, list of traversed edges as
    (u, v, data) tuples, each edge once)."""
    seed_set = {node_id for node_id in start if node_id in g}
    visited = set(seed_set)
    queue = deque((node_id, 0) for node_id in start if node_id in g)
    seen_edges: set[tuple] = set()
    edges: list[tuple] = []
    while queue:
        node_id, depth = queue.popleft()
        if depth >= hops:
            continue
        if node_id not in seed_set and g.degree(node_id) > HUB_DEGREE:
            continue
        incident_edges = list(g.out_edges(node_id, keys=True, data=True)) + list(g.in_edges(node_id, keys=True, data=True))
        for source_node, target_node, edge_key, edge_data in incident_edges:
            if edge_data.get("relation") in SKIP_RELATIONS:
                continue
            if (source_node, target_node, edge_key) not in seen_edges:
                seen_edges.add((source_node, target_node, edge_key))
                edges.append((source_node, target_node, edge_data))
            neighbor_node = target_node if source_node == node_id else source_node
            if neighbor_node not in visited:
                visited.add(neighbor_node)
                queue.append((neighbor_node, depth + 1))
    return visited, edges


# --------------------------------------------------------------------------- textualize
def _edge_score(d: dict, question_tokens: set[str], g, u, v) -> float:
    """Prefer semantic (llm) edges and edges whose endpoints share words with the question."""
    words = set(tokenize(_label(g, u) + " " + _label(g, v)))
    return {"llm": 3.0, "derived": 1.0}.get(d.get("layer"), 0.5) + len(words & question_tokens)


def textualize(g, question: str, nodes: set[str], edges: list[tuple]) -> tuple[str, list[str]]:
    """Turn the subgraph into LLM context. Returns (context text, page slugs used).

    * Facts: keep llm-layer and RELATED/LINKS_TO/MENTIONS edges, rank them with _edge_score,
      keep the top MAX_FACTS, one line each:
          Chart.layout -[REQUIRES]-> chart.load   [graph-nexus-api-chart-layout] "evidence..."
      (llm edges carry an evidence quote; other edges just the source slug).
    * Passages: for the reached pages (page:<slug> nodes), rank them by how many kept facts
      cite them, keep MAX_PAGES, and add the best BM25 chunk *from that page* for the question.
      Format passages as "[slug] text" so generate() can cite them.
    """
    question_tokens = set(tokenize(question))
    candidate_edges = [
        (source_node, target_node, edge_data)
        for source_node, target_node, edge_data in edges
        if edge_data.get("layer") == "llm" or edge_data.get("relation") in ("RELATED", "LINKS_TO", "MENTIONS")
    ]
    candidate_edges.sort(
        key=lambda edge: -_edge_score(edge[2], question_tokens, g, edge[0], edge[1])
    )
    top_edges = candidate_edges[:MAX_FACTS]

    fact_lines: list[str] = []
    for source_node, target_node, edge_data in top_edges:
        source_slug = edge_data.get("source", "")
        relation = edge_data["relation"]
        if edge_data.get("layer") == "llm":
            evidence_quote = edge_data.get("evidence", "")
            fact_lines.append(
                f"{_label(g, source_node)} -[{relation}]-> {_label(g, target_node)}  [{source_slug}] \"{evidence_quote}\""
            )
        else:
            fact_lines.append(
                f"{_label(g, source_node)} -[{relation}]-> {_label(g, target_node)}  [{source_slug}]"
            )

    reached_slugs = {node_id[5:] for node_id in nodes if node_id.startswith("page:")}
    cite_count: dict[str, int] = {slug: 0 for slug in reached_slugs}
    for source_node, target_node, edge_data in top_edges:
        source_slug = edge_data.get("source", "")
        if source_slug in cite_count:
            cite_count[source_slug] += 1
        for endpoint_node in (source_node, target_node):
            if endpoint_node.startswith("page:"):
                slug = endpoint_node[5:]
                if slug in cite_count:
                    cite_count[slug] += 1

    top_pages = sorted(reached_slugs, key=lambda slug: (-cite_count[slug], slug))[:MAX_PAGES]
    retriever = get_retriever()
    bm25_scores = retriever.bm25.scores(tokenize(question))
    passages: list[str] = []
    for slug in top_pages:
        chunk_indices = [idx for idx, chunk in enumerate(retriever.chunks) if chunk["slug"] == slug]
        if chunk_indices:
            best_chunk_index = max(chunk_indices, key=lambda idx: bm25_scores[idx])
            passages.append(f"[{slug}] {retriever.chunks[best_chunk_index]['text']}")

    sections = []
    if fact_lines:
        sections.append("Facts:\n" + "\n".join(fact_lines))
    if passages:
        sections.append("Passages:\n" + "\n\n".join(passages))
    return "\n\n".join(sections), top_pages


# --------------------------------------------------------------------------- answer
def answer(question: str, hops: int = 2, hybrid: bool = False) -> dict:
    """GraphRAG answer. hybrid=True also appends the flat-RAG top-4 chunks (graph + text)."""
    g = graph()
    start = seeds(question, g)
    nodes, edges = expand(g, start, hops)
    context, pages = textualize(g, question, nodes, edges)
    if hybrid:
        extra = [c for c in get_retriever().search(question, 4) if c["slug"] not in pages]
        context += "\n\n" + "\n\n".join(f"[{c['slug']}] {c['text']}" for c in extra)
        pages += list(dict.fromkeys(c["slug"] for c in extra))
    return {"answer": generate(question, context), "pages": pages, "seeds": start[:10],
            "subgraph": {"nodes": len(nodes), "edges": len(edges)},
            "context_tokens": llm.approx_tokens(context)}


def related(entity: str, g=None) -> list[str]:
    """Every semantic (llm-layer) edge touching an entity, for exploration in class."""
    g = g or graph()
    key = canon(entity)
    nodes = [n for n, d in g.nodes(data=True) if canon(d.get("label", "")) == key]
    out = []
    for n in nodes:
        for u, v, d in list(g.out_edges(n, data=True)) + list(g.in_edges(n, data=True)):
            if d.get("layer") == "llm":
                out.append(f"{_label(g, u)} -[{d['relation']}]-> {_label(g, v)}  [{d['source']}]")
    return sorted(set(out))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("question", nargs="*")
    ap.add_argument("--related")
    ap.add_argument("--hybrid", action="store_true")
    args = ap.parse_args()
    if args.related:
        print("\n".join(related(args.related)) or "(no semantic edges: did you build with the LLM layer?)")
    else:
        q = " ".join(args.question) or "Can I use the 3D view together with map mode?"
        out = answer(q, hybrid=args.hybrid)
        print(out["answer"], "\n\npages:", ", ".join(out["pages"]))
        print("seeds:", out["seeds"], "| subgraph:", out["subgraph"])
