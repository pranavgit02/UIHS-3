"""Text normalization and auditable phrase matching for fitment scoring."""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass


_BLOCK_TAG_RE = re.compile(
    r"</?\s*(?:p|div|br|li|ul|ol|tr|table|thead|tbody|tfoot|h[1-6]|section|"
    r"article|header|footer|blockquote|pre|hr)(?:\s[^>]*)?/?>",
    re.IGNORECASE,
)
_INLINE_TAG_RE = re.compile(r"<[^>]+>")
_LETTER_SPACED_RE = re.compile(r"(?<!\w)(?:[A-Za-z]\s+){2,}[A-Za-z](?!\w)")


@dataclass(frozen=True)
class EvidenceHit:
    matched_form: str
    evidence: str
    line_number: int


def _join_letter_spaced(match: re.Match[str]) -> str:
    return re.sub(r"\s+", "", match.group(0))


def clean_extracted_text(text: str) -> str:
    """Repair common PDF artifacts without deleting technical content."""
    if not text:
        return ""

    text = unicodedata.normalize("NFKC", text)
    text = html.unescape(text)
    text = text.replace("\u00ad", "")  # soft hyphen
    text = text.replace("\ufffd", " ")  # replacement character
    text = text.replace("\ufeff", "")
    text = re.sub(r"<PARSED TEXT FOR PAGE:[^>]+>", "\n", text, flags=re.IGNORECASE)
    text = _BLOCK_TAG_RE.sub("\n", text)
    text = _INLINE_TAG_RE.sub(" ", text)

    # Repair words broken at a PDF line boundary: "self-\nsupervised".
    text = re.sub(r"([A-Za-z])[-‐‑‒–—]\s*\n\s*([A-Za-z])", r"\1 \2", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    # Repair character-spaced headings such as "A I E n g i n e e r".
    text = _LETTER_SPACED_RE.sub(_join_letter_spaced, text)

    text = re.sub(r"[\t\u00a0]+", " ", text)
    text = re.sub(r"[ ]{2,}", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_term(text: str) -> str:
    """Normalize a term for phrase-safe comparison.

    This intentionally preserves alphanumeric meaning while making punctuation,
    casing, spacing, hyphens, slashes and common PDF artifacts equivalent.
    """
    text = clean_extracted_text(text).casefold()
    text = text.replace("&", " and ")
    text = re.sub(r"(?<=\w)[._](?=\w)", " ", text)
    text = re.sub(r"[-‐‑‒–—/\\|:;,+()\[\]{}]", " ", text)
    text = re.sub(r"[^a-z0-9+#]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_document(text: str) -> str:
    return normalize_term(text)


def contains_normalized_phrase(normalized_document: str, normalized_phrase: str) -> bool:
    if not normalized_document or not normalized_phrase:
        return False
    pattern = r"(?<![a-z0-9+#])" + re.escape(normalized_phrase) + r"(?![a-z0-9+#])"
    return re.search(pattern, normalized_document) is not None


def find_evidence(text: str, forms: list[str]) -> EvidenceHit | None:
    """Return the first original line containing any normalized form.

    Forms are checked longest-first to prefer specific evidence over a shorter
    alias contained inside it.
    """
    cleaned = clean_extracted_text(text)
    form_map: dict[str, str] = {}
    for form in forms:
        normalized = normalize_term(form)
        if normalized:
            form_map.setdefault(normalized, form)
    candidates = sorted(
        form_map.items(),
        key=lambda item: len(item[0]),
        reverse=True,
    )

    lines = cleaned.splitlines() or [cleaned]
    for line_number, original_line in enumerate(lines, start=1):
        normalized_line = normalize_term(original_line)
        for normalized_form, display_form in candidates:
            if contains_normalized_phrase(normalized_line, normalized_form):
                return EvidenceHit(
                    matched_form=display_form,
                    evidence=original_line.strip(),
                    line_number=line_number,
                )

    # A PDF may split one skill across lines. Check the complete normalized text
    # after line-by-line lookup and return a compact synthetic evidence marker.
    normalized_full = normalize_document(cleaned)
    for normalized_form, display_form in candidates:
        if contains_normalized_phrase(normalized_full, normalized_form):
            return EvidenceHit(
                matched_form=display_form,
                evidence=display_form,
                line_number=0,
            )
    return None


def quote_exists_in_resume(quote: str, resume_text: str) -> bool:
    """Validate that an LLM's claimed evidence is an actual resume quotation."""
    normalized_quote = normalize_term(quote)
    if len(normalized_quote) < 2:
        return False
    return contains_normalized_phrase(normalize_document(resume_text), normalized_quote)
