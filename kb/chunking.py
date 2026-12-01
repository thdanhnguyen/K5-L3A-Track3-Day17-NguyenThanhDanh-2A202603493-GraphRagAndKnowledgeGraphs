"""Part 2a — Chunking.

Two strategies so you can *measure* the difference in the benchmark:

  fixed    - sliding window of N characters (the naive baseline, provided)
  heading  - one chunk per markdown section, prefixed with a breadcrumb
             "Page title > H2 > H3" so a chunk still makes sense out of context (you write it)

Every chunk is a dict:
    {"id": "graph-nexus-features-pdf-export#3", "slug": ..., "title": ..., "section": ...,
     "breadcrumb": "PDF Export > Dependencies", "text": "PDF Export > Dependencies\n\nNone. ..."}
"""
from __future__ import annotations

import re

from .crawl import load_pages

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE = re.compile(r"^```")


def fixed_chunks(page: dict, size: int = 1200, overlap: int = 200) -> list[dict]:
    """Naive baseline: cut the page body every `size` characters with `overlap`."""
    body = page["markdown"]
    out, start, i = [], 0, 0
    while start < len(body):
        text = body[start:start + size]
        out.append(_chunk(page, i, page["title"], text))
        i += 1
        start += size - overlap
    return out


def heading_chunks(page: dict, max_chars: int = 2000) -> list[dict]:
    """One chunk per section, text prefixed with its breadcrumb.

    Rules:
      * A heading line (`## Foo`) starts a new section. Lines inside ``` code fences are
        never headings (code comments often start with '#').
      * The breadcrumb is the page title followed by the *current* H2/H3/... path, e.g.
        "Combos > Arrangements > Lens". The H1 is the page title, do not repeat it.
      * Skip sections whose body (without the breadcrumb) is empty.
      * If a section is longer than `max_chars`, split it on blank lines into pieces of at
        most ~max_chars, each piece keeping the same breadcrumb.
      * Chunk text = breadcrumb + "\\n\\n" + body. Use _chunk() to build the dict.
    """
    chunks: list[dict] = []
    heading_stack: list[tuple[int, str]] = []
    section_lines: list[str] = []
    in_fence = False

    def flush() -> None:
        body = "\n".join(section_lines).strip()
        if not body:
            return
        breadcrumb = " > ".join([page["title"]] + [heading_title for _, heading_title in heading_stack])
        if len(body) <= max_chars:
            chunks.append(_chunk(page, len(chunks), breadcrumb, f"{breadcrumb}\n\n{body}"))
            return
        current_paragraphs: list[str] = []
        current_length = 0
        for paragraph in body.split("\n\n"):
            added_length = len(paragraph) + (2 if current_paragraphs else 0)
            if current_paragraphs and current_length + added_length > max_chars:
                chunks.append(_chunk(page, len(chunks), breadcrumb, f"{breadcrumb}\n\n" + "\n\n".join(current_paragraphs)))
                current_paragraphs = [paragraph]
                current_length = len(paragraph)
            else:
                current_paragraphs.append(paragraph)
                current_length += added_length
        if current_paragraphs:
            chunks.append(_chunk(page, len(chunks), breadcrumb, f"{breadcrumb}\n\n" + "\n\n".join(current_paragraphs)))

    for line in page["markdown"].splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
            section_lines.append(line)
            continue
        if not in_fence:
            heading_match = _HEADING.match(line)
            if heading_match:
                flush()
                section_lines = []
                level = len(heading_match.group(1))
                title = heading_match.group(2).strip()
                if level == 1:
                    heading_stack = []
                else:
                    while heading_stack and heading_stack[-1][0] >= level:
                        heading_stack.pop()
                    heading_stack.append((level, title))
                continue
        section_lines.append(line)
    flush()
    return chunks


def _chunk(page: dict, i: int, breadcrumb: str, text: str) -> dict:
    return {"id": f"{page['slug']}#{i}", "slug": page["slug"], "title": page["title"],
            "section": page.get("section", ""), "breadcrumb": breadcrumb, "text": text}


def build_chunks(strategy: str = "heading", pages: list[dict] | None = None) -> list[dict]:
    pages = pages if pages is not None else load_pages()
    fn = heading_chunks if strategy == "heading" else fixed_chunks
    return [c for p in pages for c in fn(p)]


if __name__ == "__main__":
    for strategy in ("fixed", "heading"):
        chunks = build_chunks(strategy)
        sizes = sorted(len(c["text"]) for c in chunks)
        print(f"{strategy:8s} {len(chunks):5d} chunks, median {sizes[len(sizes) // 2]} chars, max {sizes[-1]}")
    sample = [c for c in build_chunks("heading") if c["slug"].endswith("pdf-export")][:3]
    for c in sample:
        print("\n---", c["id"], "|", c["breadcrumb"], "\n", c["text"][:300])
