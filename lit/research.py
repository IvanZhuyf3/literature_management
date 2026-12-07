"""Build reading lists grounded in the titles and abstracts stored in Zotero."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from html import unescape
from typing import Any
from urllib.parse import quote, urlsplit

from lit.core.crossref import _strip_doi_prefix

_HAN = "\u3400-\u4dbf\u4e00-\u9fff"
_WORDS = re.compile(rf"[{_HAN}]+|(?:(?![{_HAN}])[^\W_])+")
_STOP = frozenset("""
    a about an and are as at be been between by can could did do does for from had has have
    give how i in into is it its me of on or our paper papers please research say says should
    tell than that the their these they this those to use using was we were what when where
    which who why will with would you your
    什么 如何 有哪 哪些 哪种 是否 研究 论文 文献 相关 有关 请问 能否 以及 与否
""".split())
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])")
_HTML_TAG = re.compile(r"</?(?:p|br|span|em|strong|i|b|sub|sup|li|div)\b[^>]*>", re.I)
_MD_ESCAPE = re.compile(r"([\\`*_[\]<>])")
_SOURCE = "Zotero"


def _clean(value: str | None) -> str:
    return " ".join(_HTML_TAG.sub(" ", unescape(value or "")).split())


def _terms(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text.casefold())
    normalized = "".join(ch for ch in folded if not unicodedata.combining(ch))
    terms = []
    for token in _WORDS.findall(normalized):
        if re.fullmatch(rf"[{_HAN}]+", token):
            # Bigrams let short queries match unsegmented Chinese titles and abstracts.
            terms.extend(token[index:index + 2] for index in range(len(token) - 1))
        else:
            terms.append(token)
    return list(dict.fromkeys(term for term in terms if term not in _STOP and len(term) > 1))


def _excerpt(abstract: str, matches: set[str], width: int = 420) -> str:
    sentence = max(_SENTENCE_BREAK.split(abstract), key=lambda part: len(matches.intersection(_terms(part))))
    if len(sentence) <= width:
        return sentence
    # In long sentences, prefer the first bounded segment that still contains evidence.
    for start in range(0, len(sentence), width // 2):
        part = sentence[start:start + width]
        if matches.intersection(_terms(part)):
            return ("…" if start else "") + part.strip() + ("…" if start + width < len(sentence) else "")
    return sentence[:width].rstrip() + "…"


def build_brief(
    question: str, papers: Iterable[Mapping[str, Any]], limit: int = 10,
) -> dict[str, Any]:
    """Rank normalized Zotero records by distinct query matches, preferring title matches on ties."""
    question = " ".join(question.split())
    if not question:
        raise ValueError("Provide a research question.")
    if limit < 1:
        raise ValueError("Limit must be at least 1.")

    query_terms = _terms(question)
    query = set(query_terms)
    ranked = []
    for paper in papers:
        raw_doi = _strip_doi_prefix((paper.get("doi") or "").lower())
        doi = raw_doi if re.fullmatch(r"10\.\d{4,9}/\S+", raw_doi) else ""
        item_key = (paper.get("item_key") or "").strip()
        if not (doi or item_key):
            continue
        title = _clean(paper.get("title"))
        abstract = _clean(paper.get("abstract"))
        title_hits = query.intersection(_terms(title))
        abstract_hits = query.intersection(_terms(abstract))
        hits = title_hits | abstract_hits
        if not hits:
            continue

        authors = paper.get("authors") or []
        authors = [authors] if isinstance(authors, str) else list(authors)
        candidate = {
            "title": title or "Untitled paper",
            "doi": doi,
            "item_key": item_key,
            "url": (paper.get("url") or "").strip(),
            "authors": authors,
            "year": paper.get("year"),
            "evidence_type": "abstract" if abstract_hits else "metadata",
            "evidence": _excerpt(abstract, abstract_hits) if abstract_hits else "",
            "matched_terms": [term for term in query_terms if term in hits],
        }
        ranked.append(((len(hits), len(title_hits), len(abstract_hits)), candidate))

    candidates = []
    seen = set()
    for _, candidate in sorted(ranked, key=lambda pair: pair[0], reverse=True):
        identifier = candidate["doi"] or candidate["item_key"]
        if identifier in seen:
            continue
        candidates.append(candidate)
        seen.add(identifier)
        if len(candidates) == limit:
            break

    return {
        "title": "Research brief",
        "question": question,
        "candidates": candidates,
        "provenance": {"source": _SOURCE, "fields": ["title", "abstract"], "query_terms": query_terms},
    }


def _markdown(value: str) -> str:
    return _MD_ESCAPE.sub(r"\\\1", " ".join(value.split()))


def _web_link(url: str) -> str:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return quote(url, safe=":/?#[]@!$&'*+,;=%")
    return ""


def render_brief(brief: Mapping[str, Any]) -> str:
    """Render a compact, citation-ready Markdown reading list."""
    lines = [f"# {_markdown(brief['title'])}", "", f"**Question**  {_markdown(brief['question'])}", ""]
    candidates = brief["candidates"]
    if not candidates:
        lines.extend(["No matching titles or abstracts were found in the selected Zotero records.", ""])
    for index, paper in enumerate(candidates, start=1):
        marker = f"{index}. "
        indent = " " * len(marker)
        title = f"**{_markdown(paper['title'])}**"
        if paper["year"]:
            title += f" ({_markdown(str(paper['year']))})"
        lines.extend([f"{marker}{title}", ""])
        details = []
        if paper["authors"]:
            authors = paper["authors"]
            byline = ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else "")
            details.append(_markdown(byline))
        if paper["evidence_type"] == "metadata":
            details.append("Title match")
        if paper["item_key"]:
            details.append(f"Zotero item {_markdown(paper['item_key'])}")
        if paper["doi"]:
            source = f"https://doi.org/{quote(paper['doi'], safe='/')}"
            details.append(f"[DOI {_markdown(paper['doi'])}]({source})")
        elif link := _web_link(paper["url"]):
            details.append(f"[Source page]({link})")
        lines.append(f"{indent}{' · '.join(details)}")
        if paper["evidence_type"] == "abstract":
            lines.extend(["", f"{indent}> {_markdown(paper['evidence'])}"])
        lines.append("")
    lines.append("Source evidence comes from Zotero titles and abstracts.")
    return "\n".join(lines) + "\n"
