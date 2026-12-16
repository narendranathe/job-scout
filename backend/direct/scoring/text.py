"""Plain-text helpers shared by the knockout and semantic stages.

* :func:`html_to_text` turns an employer description (often HTML, sometimes
  double-escaped) into plain text with one logical line per block element.
* :func:`split_sections` labels the lines of a posting as requirements,
  preferred, responsibilities, boilerplate or other.
* :func:`chunk_role` / :func:`chunk_plain` build the weighted passages that the
  semantic stage embeds (title and requirements count more than boilerplate).

Pure stdlib; no candidate data.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Optional

_BLOCK_CLOSE = re.compile(r"</\s*(?:p|div|li|ul|ol|h[1-6]|tr|table|section|article|header|footer)\s*>", re.I)
_BR = re.compile(r"<\s*br\s*/?\s*>", re.I)
_LI_OPEN = re.compile(r"<\s*li\b[^>]*>", re.I)
_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"[ \t\r\f\v\xa0]+")
_SCRIPT = re.compile(r"<\s*(script|style)\b.*?<\s*/\s*\1\s*>", re.I | re.S)


def html_to_text(raw: Optional[str]) -> str:
    """Plain text with ``\\n`` between blocks; list items become ``- item``."""
    text = raw or ""
    # Employer APIs frequently double-escape (&amp;lt;p&amp;gt;): unescape twice.
    text = html.unescape(html.unescape(text))
    text = _SCRIPT.sub(" ", text)
    text = _LI_OPEN.sub("\n- ", text)
    text = _BR.sub("\n", text)
    text = _BLOCK_CLOSE.sub("\n", text)
    text = _TAG.sub(" ", text)
    lines = []
    for line in text.replace("\u2022", "- ").replace("\u2023", "- ").replace("\u25cf", "- ").splitlines():
        line = _SPACES.sub(" ", line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #

KIND_REQUIRED = "requirements"
KIND_PREFERRED = "preferred"
KIND_RESP = "responsibilities"
KIND_BOILER = "boilerplate"
KIND_OTHER = "other"

# Generic English posting vocabulary (not candidate data).
_PREFERRED_HEAD = re.compile(
    r"\b(?:preferred|nice[- ]to[- ]haves?|bonus(?: points)?|a plus|pluses|desirable|extra credit|ideally|"
    r"good to have|would be great)\b",
    re.I,
)
_REQUIRED_HEAD = re.compile(
    r"\b(?:requirements?|required|qualifications?|minimum|basic qualifications|must[- ]haves?|"
    r"what you(?:'ll| will)? (?:need|bring)|what we(?:'re| are) looking for|who you are|you have|"
    r"you(?:'ll| will) need|about you|your background|skills|experience|what you have)\b",
    re.I,
)
_RESP_HEAD = re.compile(
    r"\b(?:responsibilit\w*|what you(?:'ll| will) (?:do|be doing)|the role|your role|about the role|duties|"
    r"day[- ]to[- ]day|in this role|what you(?:'ll| will) work on|the opportunity)\b",
    re.I,
)
_BOILER_HEAD = re.compile(
    r"\b(?:equal opportunity|eeo|benefits|perks|compensation|pay range|pay transparency|about (?:us|the company)|"
    r"who we are|our (?:mission|values|culture)|privacy|accommodations?|why join|what we offer|how to apply|"
    r"company overview|diversity)\b",
    re.I,
)
#: markers inside a sentence that make a mention optional rather than required
PREFERRED_MARK = re.compile(
    r"\b(?:preferred|nice[- ]to[- ]haves?|a plus|a bonus|bonus|plus|desirable|ideally|ideal|beneficial|"
    r"familiarity|exposure to|good to have|not required|not necessary|optional)\b",
    re.I,
)
REQUIRED_MARK = re.compile(
    r"\b(?:required|requires?|must(?: have)?|minimum|mandatory|essential|proficien\w+|expert\w*|"
    r"\d+\+?\s*(?:or more\s*)?years?)\b",
    re.I,
)



_FILLER = frozenset({"and", "the", "of", "for", "your", "our", "you", "we", "what", "who", "are", "is", "a", "an",
                     "to", "in", "this", "role", "&", "/", "-"})


def _leftover_words(heading: str, patterns: list) -> int:
    rest = heading
    for pat in patterns:
        rest = pat.sub(" ", rest)
    words = [w for w in re.findall(r"[A-Za-z0-9+#]+", rest.lower()) if w not in _FILLER]
    return len(words)


def classify_heading(heading: str) -> Optional[str]:
    """Section kind for a heading, or None when it is not a recognised heading.

    A heading is a short phrase made (almost) entirely of posting vocabulary:
    ``Requirements`` and ``Technical skills`` qualify, ``Experience with Spark``
    does not (it is content, not a heading).
    """
    h = heading.strip().strip("#*_-: ").strip()
    if not h or len(h) > 70:
        return None
    # order matters: "Preferred qualifications" is preferred, not required
    for kind, pat in (
        (KIND_PREFERRED, _PREFERRED_HEAD),
        (KIND_BOILER, _BOILER_HEAD),
        (KIND_RESP, _RESP_HEAD),
        (KIND_REQUIRED, _REQUIRED_HEAD),
    ):
        if pat.search(h):
            known = [_PREFERRED_HEAD, _BOILER_HEAD, _RESP_HEAD, _REQUIRED_HEAD]
            return kind if _leftover_words(h, known) <= 1 else None
    return None


@dataclass
class Section:
    kind: str
    heading: str = ""
    lines: list = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


_INLINE_HEAD = re.compile(r"^(?P<h>[^:]{3,70}):\s*(?P<rest>.*)$")


def _is_heading_line(line: str) -> Optional[tuple[str, str, str]]:
    """(kind, heading, rest_of_line) when ``line`` opens a section."""
    if line.startswith("- "):
        return None
    stripped = line.strip().strip("#*_ ")
    m = _INLINE_HEAD.match(stripped)
    if m:
        kind = classify_heading(m.group("h"))
        if kind:
            return kind, m.group("h"), m.group("rest").strip()
    if len(stripped) <= 60 and not stripped.endswith((".", ",", ";")):
        kind = classify_heading(stripped)
        if kind:
            return kind, stripped, ""
    return None


def split_sections(text: str) -> list[Section]:
    """Label the lines of ``text`` (output of :func:`html_to_text`).

    A leading run of lines before any heading is ``other``.  Headings are short
    lines that match the posting vocabulary (``Requirements``, ``Nice to have:``,
    ``Responsibilities`` ...); ``Heading: inline text`` also opens a section.
    """
    sections: list[Section] = [Section(KIND_OTHER)]
    for line in text.splitlines():
        head = _is_heading_line(line)
        if head:
            kind, heading, rest = head
            sections.append(Section(kind, heading, [rest] if rest else []))
        else:
            sections[-1].lines.append(line)
    return [s for s in sections if s.lines or s.heading]


# --------------------------------------------------------------------------- #
# Chunking for embeddings
# --------------------------------------------------------------------------- #

#: weight of each section kind in the pooled role vector
SECTION_WEIGHTS = {
    KIND_REQUIRED: 2.0,
    KIND_RESP: 1.5,
    KIND_OTHER: 1.0,
    KIND_PREFERRED: 0.7,
    KIND_BOILER: 0.25,
}
TITLE_WEIGHT = 3.0
MAX_CHUNK_CHARS = 1200
MAX_BODY_CHUNKS = 5

_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


@dataclass
class Chunk:
    text: str
    weight: float
    kind: str


def _pack(pieces: list[str], limit: int) -> list[str]:
    """Greedy-pack ``pieces`` (lines/sentences) into chunks of <= ``limit`` chars."""
    out: list[str] = []
    cur = ""
    for piece in pieces:
        if len(piece) > limit:  # a single huge piece: split on sentence boundaries, then hard-cut
            sub: list[str] = []
            for sent in _SENT_SPLIT.split(piece):
                while len(sent) > limit:
                    sub.append(sent[:limit])
                    sent = sent[limit:]
                if sent:
                    sub.append(sent)
            pieces_iter = sub
        else:
            pieces_iter = [piece]
        for p in pieces_iter:
            if cur and len(cur) + 1 + len(p) > limit:
                out.append(cur)
                cur = p
            else:
                cur = f"{cur}\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out


def chunk_plain(text: str, limit: int = 600, max_chunks: int = 40) -> list[str]:
    """Equal-weight passages (used for the candidate profile text)."""
    lines = [ln for ln in html_to_text(text).splitlines() if ln.strip()]
    return _pack(lines, limit)[:max_chunks]


def chunk_role(title: str, location: str, description: str) -> list[Chunk]:
    """Weighted passages for one role: a title chunk plus <= MAX_BODY_CHUNKS body
    chunks.  Requirements/responsibilities weigh more than boilerplate; when a
    posting has more chunks than the cap the heaviest ones are kept (in order).
    """
    head = (title or "").strip()
    if location and location.strip():
        head = f"{head} ({location.strip()})"
    chunks = [Chunk(head, TITLE_WEIGHT, "title")] if head else []
    body = html_to_text(description)
    candidates: list[Chunk] = []
    for sec in split_sections(body):
        weight = SECTION_WEIGHTS.get(sec.kind, 1.0)
        for piece in _pack(sec.lines, MAX_CHUNK_CHARS):
            candidates.append(Chunk(piece, weight, sec.kind))
    if len(candidates) > MAX_BODY_CHUNKS:
        keep = sorted(range(len(candidates)), key=lambda i: (-candidates[i].weight, i))[:MAX_BODY_CHUNKS]
        candidates = [candidates[i] for i in sorted(keep)]
    return chunks + candidates
