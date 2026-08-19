"""Flexible, LLM-free ATS scoring for arbitrary HR-authored job descriptions.

The ATS intentionally does NOT depend on ``fitment_jd``. It accepts rich-text,
sectioned or free-form ``job_description`` input and always attempts a score.
Recognized Required/Mandatory and Preferred/Good-to-Have headings improve the
priority split, but no heading is mandatory.

The ``_strip_html`` helper is retained because qdrant_service.py imports it.
"""

from __future__ import annotations

from typing import Any

import re as _re
from collections import Counter


ATS_METHOD = "flexible_freeform_jd_keyword_coverage_v3"


# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

# True boilerplate only — no role-related or domain words.
FILLER = {
    # Articles / prepositions / conjunctions / pronouns
    "the", "and", "for", "are", "was", "were", "with", "this", "that", "have",
    "has", "had", "not", "from", "you", "your", "will", "can", "should",
    "would", "could", "may", "our", "their", "its", "also", "all", "any",
    "but", "more", "than", "into", "over", "such", "being", "been", "each",
    "which", "when", "they", "some", "who", "what", "how", "about", "other",
    "like", "just", "then", "there", "these", "those", "an", "in", "on", "of",
    "or", "at", "to", "is", "it", "be", "by", "as", "we", "us", "up", "do",
    "go", "no", "so", "if", "he", "she", "me", "my", "am", "a", "i",
    # Generic verbs / fillers
    "use", "used", "using", "must", "able", "good", "well", "per", "etc",
    "via", "want", "get", "make", "take", "see", "come", "title", "built",
    "designed", "deployed", "serving", "requests", "worked", "extensively",
    "transactional", "workloads",
    # HR boilerplate
    "year", "years", "role", "roles", "position", "company",
    "candidate", "candidates",
    "qualifications", "requirements", "responsibilities", "duties",
    "following", "including", "minimum", "preferred", "plus", "bonus",
    "apply", "join", "seeking", "hire", "looking", "ability", "working",
    "related", "relevant", "strong", "excellent", "proven", "hands",
    "degree", "bachelor", "master", "equivalent", "field", "growing",
    "passionate", "enthusiastic", "motivated", "innovative", "ownership",
    "analytical", "detail", "oriented", "paced", "environment",
    "experience", "experienced", "knowledge", "skills", "skill",
    "required", "nice", "must", "have", "essential", "mandatory",
    "basics", "basic", "familiarity", "understanding", "proficiency",
    # Filler adjectives / adverbs
    "effectively", "efficiently", "accurately", "consistently", "proactively",
    "responsible", "mindset", "attitude", "collaborative", "dynamic",
    "various", "different", "across", "within", "between", "without",
    "around", "along", "both", "based", "driven", "focused", "ready",
    "native", "enabled", "existing", "internal", "external", "global",
    "current", "future", "general", "specific",
    # JD connective words — generic verbs/nouns that surround skills but
    # aren't themselves skills. Including these in the JD denominator
    # punishes candidates whose resumes don't echo the exact JD phrasing.
    "programming", "development", "deployment", "design", "build",
    "maintain", "develop", "deliver", "create", "manage",
    "implement", "integrate", "deploy", "write", "communicate",
    "exposure", "streaming", "message", "messages", "salary",
    "competitive", "hybrid", "offer", "offers", "version",
    "control", "cloud", "database", "databases", "service", "services",
    # Time / quantity
    "day", "days", "week", "weeks", "month", "months", "fast", "real",
    "high", "low", "complex", "simple", "multiple", "large", "scale",
    "senior", "junior", "mid", "level",
    # ── NEW: common JD prose words that are NOT skills ────────────────────
    # These were missing from FILLER, causing them to inflate the denominator
    # while rarely appearing in resumes — the primary cause of scores capping
    # at ~38% even for well-matched candidates.
    # Action verbs in JD prose
    "need", "needs", "know", "work", "expect", "expected", "require",
    "ensure", "contribute", "participate", "collaborate", "own", "help",
    "lead", "mentor", "drive", "support", "build", "scale",
    # Role/org nouns
    "engineer", "engineers", "developer", "developers",
    "team", "teams", "member", "members", "stakeholder", "stakeholders",
    "partner", "partners", "cross", "functional",
    # Tech-adjacent nouns that aren't skills
    "technical", "technology", "technologies", "tech",
    "stack", "platform", "platforms", "tools", "tool",
    "system", "systems", "solution", "solutions",
    "application", "applications", "app", "apps",
    "framework", "frameworks", "library", "libraries",
    "language", "languages", "codebase", "architecture",
    "product", "products", "project", "projects",
    "task", "tasks", "problem", "problems", "feature", "features",
    "workflow", "workflows", "process", "processes",
    "pattern", "patterns", "practice", "practices", "approach",
    "end", "side",
    # Soft-skill / attitude words
    "proficient", "solid", "comfortable", "ideally", "ideally",
    "new", "key", "core", "primary", "main", "critical", "important", "useful",
    "backend", "frontend",
    "component", "components", "desktop", "issue", "issues", "modern",
    "performance", "memory",
}

# Unified alias map. Each canonical form maps to a list of equivalents.
# Resume tokens get translated to the JD's canonical form via this map.
ALIASES = {
    # Programming languages
    "c++":        ["cpp"],
    "qt":         ["qt_framework"],
    "multithreading": ["multithreaded", "multi_threading"],
    "debugging": ["debug"],
    "python":     ["python2", "python3", "python3.8", "python3.9",
                   "python3.10", "python3.11", "python3.12"],
    "javascript": ["js", "ecmascript"],
    "typescript": ["ts"],
    "golang":     ["go"],

    # Frameworks / libraries
    "react":      ["reactjs"],
    "node":       ["nodejs"],
    "vue":        ["vuejs"],
    "angular":    ["angularjs"],
    "next":       ["nextjs"],
    "nuxt":       ["nuxtjs"],
    "express":    ["expressjs"],

    # Databases
    "postgresql": ["postgres"],
    "mongodb":    ["mongo"],
    "elasticsearch": ["elastic"],
    "mysql":      [],
    "redis":      [],

    # Cloud / infra
    "aws":        ["amazon_web_services"],
    "gcp":        ["google_cloud", "google_cloud_platform"],
    "azure":      ["microsoft_azure"],
    "kubernetes": ["k8s"],
    "docker":     [],
    "kafka":      [],
    "rabbitmq":   ["rabbit"],

    # ML / data
    "tensorflow": ["tf"],
    "pytorch":    ["torch"],
    "sklearn":    ["scikit_learn"],
    "ml":         ["machine_learning"],
    "ai":         ["artificial_intelligence"],
    "dl":         ["deep_learning"],
    "nlp":        ["natural_language_processing"],
    "cv":         ["computer_vision"],
    "llm":        ["large_language_model", "large_language_models", "llms"],
    "rag":        ["retrieval_augmented_generation"],
    "eda":        ["exploratory_data_analysis"],
    "etl":        ["extract_transform_load"],
    "mlops":      ["machine_learning_operations"],

    # APIs / web
    "api":        ["apis"],
    "rest":       ["restful"],
    "graphql":    ["graph_ql"],
    "grpc":       [],
    "rest_api":   ["rest_apis"],   # bigram alias

    # DevOps
    "cicd":       ["ci_cd", "continuous_integration",
                   "continuous_deployment", "continuous_delivery"],
    "devops":     [],

    # UI / UX
    "ui":         ["user_interface"],
    "ux":         ["user_experience"],

    # General concepts
    "sql":        ["structured_query_language"],
    "nosql":      [],
    "oop":        ["object_oriented_programming"],
    "qa":         ["quality_assurance"],
}

# Multi-word skills. Detected before unigram tokenization so they stay
# as one concept. Stored as canonical underscore form internally.
SKILL_BIGRAMS = {
    "machine learning", "deep learning", "data science", "data engineering",
    "data analysis", "data analytics", "data visualization", "data warehouse",
    "data pipeline", "data modeling", "data engineer", "data scientist",
    "natural language", "natural language processing", "computer vision",
    "neural network", "neural networks",
    "reinforcement learning", "supervised learning", "unsupervised learning",
    "feature engineering", "model training", "hyperparameter tuning",
    "react native", "react js", "node js", "vue js", "angular js",
    "next js", "nuxt js", "express js",
    "rest api", "rest apis", "graph ql", "web services", "micro services",
    "cloud computing", "amazon web services", "google cloud",
    "object oriented", "functional programming", "test driven",
    "version control", "source control", "code review",
    "back end", "front end", "full stack",
    "software engineering", "software development", "agile methodology",
    "ci cd", "continuous integration", "continuous deployment",
    "unit testing", "integration testing",
    "system design", "distributed systems",
    "user interface", "user experience", "responsive design",
    "business intelligence", "product management", "project management",
    "large language model", "large language models",
    "retrieval augmented generation", "prompt engineering",
    "transfer learning", "fine tuning",
    "exploratory data analysis", "extract transform load",
    "object oriented programming",
    "data structures", "design patterns", "memory management",
    "socket programming", "qt widgets", "google test",
    "github actions", "gitlab ci", "cloud functions",
    "scikit learn",
}

# Section header categories
REQUIRED_HEADERS = (
    "required skills", "required qualifications", "requirements",
    "must have", "must-have", "must haves", "essential skills",
    "essential requirements", "mandatory skills", "key requirements",
    "minimum requirements", "minimum qualifications", "you have",
    "what you bring", "what you'll need", "what we're looking for",
    "required",
)
NICE_HEADERS = (
    "nice to have", "nice-to-have", "preferred", "preferred qualifications",
    "good to have", "good-to-have", "bonus", "bonus points",
    "nice to haves",
)
SKILL_SECTION_HEADERS = (
    "skills", "technical skills", "responsibilities", "what you'll do",
    "what you will do", "the role", "role description", "job description",
    "duties", "key responsibilities", "your role",
)
IGNORE_HEADERS = (
    "about us", "about the company", "about the team", "who we are",
    "why join", "why join us", "perks", "benefits", "what we offer",
    "compensation", "equal opportunity", "eeo",
)

# Reduced from 2.0 → 1.5: at 2.0, a required keyword costs 2 units in the
# denominator but a resume match earns min(freq, 2) — often just 1 — capping
# the score even for strong matches. 1.5 preserves priority while being fairer.
REQUIRED_WEIGHT = 1.5
NICE_WEIGHT     = 1.0
DEFAULT_WEIGHT  = 1.0

# "Other" sections included at reduced weight instead of being dropped entirely.
# Dropping them was the main cause of scores capping at ~38% when the JD had
# even one recognized section header, because skills listed in free-form prose
# contributed to the denominator but never matched anything.
OTHER_WEIGHT_WHEN_STRUCTURED = 0.5


# ─────────────────────────────────────────────────────────────────────────────
# Tokenization helpers
# ─────────────────────────────────────────────────────────────────────────────

def _strip_html(text: str) -> str:
    """
    Convert HTML to plaintext while preserving block structure as newlines.

    WHY THIS MATTERS
        JDs created in rich-text editors (TinyMCE, CKEditor, etc) come back as
        one giant HTML blob with NO real newlines — every line break is a
        `<p>` or `<br>` tag, and every space is `&nbsp;`. If we just regex
        out the tags, the entire JD collapses to one long line, which breaks
        the section parser (it can't see "Required Skills:" on its own line)
        AND breaks bigram detection at line boundaries.

    APPROACH
        1. Convert block-level tags (`<p>`, `<br>`, `<div>`, `<li>`, `<h1>`–
           `<h6>`, `<tr>`, `<table>`, `<ul>`, `<ol>`) to newlines BEFORE
           stripping tags. The closing tag is what we substitute, so the
           content stays intact.
        2. Then strip remaining inline tags (`<span>`, `<strong>`, etc).
        3. Decode HTML entities (`&nbsp;` → space, `&amp;` → `&`, …).
        4. Collapse multiple consecutive newlines/spaces.
    """
    if not text:
        return text

    BLOCK_TAGS = (
        r"p|div|br|li|ul|ol|tr|table|thead|tbody|tfoot|"
        r"h[1-6]|section|article|header|footer|nav|aside|"
        r"blockquote|pre|hr"
    )
    # Closing tags → newline
    text = _re.sub(
        rf"</\s*(?:{BLOCK_TAGS})\s*>", "\n", text, flags=_re.IGNORECASE
    )
    # Self-closing or void tags (<br>, <br/>, <hr>, <hr/>) → newline
    text = _re.sub(
        rf"<\s*(?:{BLOCK_TAGS})(?:\s[^>]*)?/?\s*>",
        "\n", text, flags=_re.IGNORECASE,
    )
    # Strip remaining inline tags
    text = _re.sub(r"<[^>]+>", " ", text)

    # Decode HTML entities
    text = (text.replace("&nbsp;", " ")
                .replace("&amp;", "&")
                .replace("&lt;", "<")
                .replace("&gt;", ">")
                .replace("&quot;", '"')
                .replace("&#39;", "'")
                .replace("&apos;", "'")
                .replace("&rsquo;", "'")
                .replace("&lsquo;", "'")
                .replace("&rdquo;", '"')
                .replace("&ldquo;", '"')
                .replace("&mdash;", "—")
                .replace("&ndash;", "–")
                .replace("&hellip;", "…"))
    text = _re.sub(r"&#x([0-9a-fA-F]+);",
                   lambda m: chr(int(m.group(1), 16)), text)
    text = _re.sub(r"&#(\d+);",
                   lambda m: chr(int(m.group(1))), text)

    # Tidy whitespace
    text = _re.sub(r"[ \t]+", " ", text)
    text = _re.sub(r"\n{3,}", "\n\n", text)
    text = _re.sub(r"[ \t]+\n", "\n", text)

    return text


def _remove_nontechnical_metadata_lines(text: str) -> str:
    """Drop explicit non-technical JD metadata without requiring a fixed format.

    ATS is a technical screening signal. Lines that clearly label location,
    compensation, notice period, employment type, education or an experience
    range must not enter the skill denominator. Free-form technical prose is
    otherwise preserved.
    """
    if not text:
        return ""

    metadata_label = _re.compile(
        r"^\s*(?:"
        r"experience(?:\s+required)?|years?\s+of\s+experience|"
        r"location|job\s+location|work\s+location|"
        r"salary|compensation|ctc|pay\s+range|"
        r"notice\s+period|employment\s+type|job\s+type|"
        r"education|degree"
        r")\s*[:\-]\s*.*$",
        _re.IGNORECASE,
    )

    kept = [line for line in text.splitlines() if not metadata_label.match(line)]
    return "\n".join(kept)


# Brand-name tech words whose internal casing shouldn't trigger camelCase split.
_PROTECTED_WORDS = {
    "postgresql", "mongodb", "mysql", "nosql", "graphql", "javascript",
    "typescript", "nodejs", "reactjs", "vuejs", "angularjs", "expressjs",
    "nextjs", "nuxtjs", "fastapi", "tensorflow", "pytorch", "elasticsearch",
    "rabbitmq", "github", "gitlab", "bitbucket", "kubernetes", "devops",
    "cicd", "mlops", "openai", "huggingface", "linkedin",
}


def _split_merged(text: str) -> str:
    """
    Split camelCase / merged words, protecting brand-name tech terms.
    Placeholders are made of lowercase letters only so the camelCase and
    digit splitters can't break them apart.
    """
    def _index_to_letters(n: int) -> str:
        s = ""
        n += 1
        while n > 0:
            n, r = divmod(n - 1, 26)
            s = chr(ord("a") + r) + s
        return s

    placeholders = {}
    sorted_protected = sorted(_PROTECTED_WORDS, key=len, reverse=True)
    for i, word in enumerate(sorted_protected):
        placeholder = f"xprotxx{_index_to_letters(i)}xprotxx"
        text = _re.sub(
            r"\b" + word + r"\b", placeholder, text, flags=_re.IGNORECASE
        )
        placeholders[placeholder] = word.lower()

    text = _re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    text = _re.sub(r"([a-zA-Z])([0-9])", r"\1 \2", text)
    text = _re.sub(r"([0-9])([a-zA-Z])", r"\1 \2", text)

    for placeholder, original in placeholders.items():
        text = text.replace(placeholder, original)
        text = text.replace(placeholder.upper(), original)
    return text


def _normalize(text: str) -> str:
    """Strip HTML, protect brand words, split merged words, lowercase.
    Hyphens inside tech terms (like scikit-learn) are converted to spaces so
    they get picked up correctly by the bigram and unigram tokenizers; the
    canonical alias form uses underscores."""
    text = _strip_html(text)
    text = _split_merged(text)
    text = _re.sub(r"([a-zA-Z])-([a-zA-Z])", r"\1 \2", text)
    return text.lower()


def _extract_bigrams(text: str) -> Counter:
    """Detect skill bigrams in normalized text. Returns Counter of canonical underscore forms."""
    found = Counter()
    for bigram in SKILL_BIGRAMS:
        pattern = r"\b" + _re.escape(bigram) + r"\b"
        matches = _re.findall(pattern, text)
        if matches:
            found[bigram.replace(" ", "_")] = len(matches)
    return found


def _remove_bigrams_from_text(text: str) -> str:
    for bigram in SKILL_BIGRAMS:
        pattern = r"\b" + _re.escape(bigram) + r"\b"
        text = _re.sub(pattern, " ", text)
    return text


def _tokenize_unigrams(text: str) -> list:
    """Tokenize unigrams (frequencies preserved). Drop filler & short tokens."""
    words = _re.findall(r"[a-zA-Z][a-zA-Z0-9+#]*", text)
    return [w for w in words if len(w) >= 2 and w not in FILLER]


# ─────────────────────────────────────────────────────────────────────────────
# JD section parsing
# ─────────────────────────────────────────────────────────────────────────────

def _classify_header(header: str) -> str:
    """
    Return 'required', 'nice', 'skill', 'ignore', or 'other'.

    Uses flexible substring/token matching to catch real-world variants like
    "Technical Requirements", "Key Skills & Experience", "What You Need",
    "Skills & Qualifications" that exact matching would miss.
    """
    h = header.strip().lower().rstrip(":").rstrip("-").strip()
    h = _re.sub(r"[&|]+$", "", h).strip()
    if not h:
        return "other"

    def _matches_any(phrases):
        for phrase in phrases:
            if h == phrase:
                return True
            if h.startswith(phrase + " ") or h.endswith(" " + phrase):
                return True
            # Flexible: check if the core keyword of the phrase appears in h.
            core_words = [w for w in phrase.split() if len(w) >= 5
                          and w not in {"skills", "about", "quali", "bonus",
                                        "offer", "equal", "oppor"}]
            for word in core_words:
                if _re.search(r"\b" + _re.escape(word) + r"\b", h):
                    return True
        return False

    if _matches_any(REQUIRED_HEADERS):
        return "required"
    if _matches_any(NICE_HEADERS):
        return "nice"
    if _matches_any(IGNORE_HEADERS):
        return "ignore"
    if _matches_any(SKILL_SECTION_HEADERS):
        return "skill"
    return "other"


def _parse_jd_sections(jd_text: str) -> list:
    """Split JD into (section_type, section_text) tuples."""
    lines = jd_text.split("\n")
    sections = []
    current_type = "other"
    current_buf = []

    for line in lines:
        stripped = line.strip()
        is_short = 0 < len(stripped) <= 60
        ends_colon = stripped.endswith(":")
        classification = _classify_header(stripped) if is_short else "other"
        is_header = is_short and (ends_colon or classification != "other")

        if is_header:
            if current_buf:
                sections.append((current_type, "\n".join(current_buf)))
            current_type = classification if classification != "other" else "other"
            current_buf = []
        else:
            current_buf.append(line)

    if current_buf:
        sections.append((current_type, "\n".join(current_buf)))

    return sections


def _extract_or_alternatives(text: str) -> list:
    """Detect simple explicit alternative chains without matching substrings.

    Examples: ``Django and/or Flask``, ``Linux/Windows`` and
    ``AWS/GCP/Azure``. Separators must be real separators; the word ``or``
    inside a word such as ``performance`` is never treated as an alternative.
    """
    alternatives: list[frozenset[str]] = []
    chain_pattern = _re.compile(
        r"(?<![a-zA-Z0-9+#])"
        r"([a-zA-Z][a-zA-Z0-9+#]{1,30}"
        r"(?:\s*(?:/|\band\s*/\s*or\b|\band\s+or\b|\bor\b)\s*"
        r"[a-zA-Z][a-zA-Z0-9+#]{1,30})+)"
        r"(?![a-zA-Z0-9+#])",
        _re.IGNORECASE,
    )
    splitter = _re.compile(
        r"\s*(?:/|\band\s*/\s*or\b|\band\s+or\b|\bor\b)\s*",
        _re.IGNORECASE,
    )

    for match in chain_pattern.finditer(text):
        parts = [part.strip().lower() for part in splitter.split(match.group(1))]
        parts = [
            part for part in parts
            if len(part) >= 2 and part not in FILLER
        ]
        unique = list(dict.fromkeys(parts))
        if len(unique) >= 2:
            alternatives.append(frozenset(unique))
    return alternatives


def _extract_jd_tokens(jd_text: str) -> tuple:
    """
    Build weighted Counter of JD keywords + list of OR-alternative groups.

      - 'required' sections → weight × 1.5
      - 'nice'/'skill' sections → weight × 1.0
      - 'ignore' sections → skipped entirely
      - 'other' sections → weight × 0.5 when structured sections exist,
                           weight × 1.0 when no structured sections found

    IMPORTANT: HTML stripping happens HERE, before section parsing. JDs from
    rich-text editors arrive as one long HTML blob with no real newlines —
    parsing sections on raw HTML treats the entire JD as one undifferentiated
    block, losing all required/nice weighting and bloating the denominator
    with company-description tokens. Running _strip_html first converts
    `<p>...</p>` boundaries into real newlines so the section parser works.
    """
    jd_plain = _remove_nontechnical_metadata_lines(_strip_html(jd_text))
    sections = _parse_jd_sections(jd_plain)

    has_structured = any(
        s_type in ("required", "skill", "nice") for s_type, _ in sections
    )

    counts = Counter()
    or_groups = []

    for s_type, s_text in sections:
        if s_type == "ignore":
            continue

        if s_type == "required":
            weight = REQUIRED_WEIGHT
        elif s_type == "nice":
            weight = NICE_WEIGHT
        elif s_type == "other":
            weight = OTHER_WEIGHT_WHEN_STRUCTURED if has_structured else DEFAULT_WEIGHT
        else:
            # "skill" section
            weight = DEFAULT_WEIGHT

        normalized = _normalize(s_text)
        section_alternatives = _extract_or_alternatives(normalized)
        bigrams = _extract_bigrams(normalized)
        remainder = _remove_bigrams_from_text(normalized)
        unigrams = _tokenize_unigrams(remainder)

        section_counts = Counter(unigrams)
        section_counts.update(bigrams)

        for tok, freq in section_counts.items():
            counts[tok] += freq * weight

        for group in section_alternatives:
            or_groups.append((group, weight))

    return counts, or_groups


# ─────────────────────────────────────────────────────────────────────────────
# Alias resolution
# ─────────────────────────────────────────────────────────────────────────────

def _build_match_index(jd_tokens: set) -> dict:
    """
    Map every alias form → the JD's canonical token, so resume can match in
    any form.

    IMPORTANT: A JD token mapping to itself is *protected* — alias rules can
    add new entries (for forms NOT in the JD) but cannot overwrite a token
    that the JD itself uses. Without this protection, if the JD contained
    both `rest_api` and `rest_apis` (because they're listed as aliases of
    each other in ALIASES), the index would end up swapping them: resume's
    `rest_api` would translate to `rest_apis` and vice versa, breaking
    exact matches.
    """
    index = {tok: tok for tok in jd_tokens}

    def _maybe_register(alias: str, canonical: str) -> None:
        if alias in jd_tokens:
            return
        if alias in index:
            return
        index[alias] = canonical

    for jd_tok in jd_tokens:
        if jd_tok in ALIASES:
            for variant in ALIASES[jd_tok]:
                _maybe_register(variant, jd_tok)

        for canonical, variants in ALIASES.items():
            if jd_tok == canonical:
                continue
            if jd_tok in variants:
                _maybe_register(canonical, jd_tok)
                for sibling in variants:
                    if sibling != jd_tok:
                        _maybe_register(sibling, jd_tok)

    return index


# ─────────────────────────────────────────────────────────────────────────────
# Main scoring function
# ─────────────────────────────────────────────────────────────────────────────

def _score_keyword_counter(
    jd_counts: Counter,
    resume_counts: Counter,
    or_groups: list[tuple[frozenset, float]],
) -> tuple[float, float, float]:
    """Return matched weight, total weight and percentage for one JD bucket."""
    if not jd_counts:
        return 0.0, 0.0, 0.0

    total_weight = float(sum(jd_counts.values()))
    match_index = _build_match_index(set(jd_counts.keys()))

    translated = Counter()
    for tok, count in resume_counts.items():
        canonical = match_index.get(tok, tok)
        translated[canonical] += count

    matched_weight = 0.0
    for kw, jd_count in jd_counts.items():
        matched_weight += min(translated.get(kw, 0), jd_count)

    # A phrase like "Django or Flask" / "Linux/Unix" describes one accepted
    # alternative set. If any accepted side is present, refund the missed
    # weight of the other alternatives instead of double-penalizing the CV.
    refunded = 0.0
    for group, _group_weight in or_groups:
        resolved_terms: set[str] = set()
        for raw_term in group:
            canonical = match_index.get(raw_term, raw_term)
            if canonical in jd_counts:
                resolved_terms.add(canonical)
                continue

            # Example: the text "Qt Widgets and/or QML" creates the phrase
            # token ``qt_widgets`` plus alternative leaf ``widgets``. Resolve
            # that leaf to the one unambiguous JD phrase token so either side
            # of the explicit alternative is treated fairly.
            phrase_candidates = [
                token for token in jd_counts
                if token.endswith("_" + canonical) or token.startswith(canonical + "_")
            ]
            if len(phrase_candidates) == 1:
                resolved_terms.add(phrase_candidates[0])
            else:
                resolved_terms.add(canonical)

        if not any(translated.get(term, 0) > 0 for term in resolved_terms):
            continue
        for term in resolved_terms:
            jd_count = jd_counts.get(term, 0)
            resume_count = translated.get(term, 0)
            refunded += max(0.0, jd_count - resume_count)

    matched_weight = min(total_weight, matched_weight + refunded)
    coverage = (matched_weight / total_weight) * 100 if total_weight else 0.0
    return matched_weight, total_weight, round(min(coverage, 100.0), 2)


def _extract_priority_buckets(jd_text: str) -> dict[str, Any]:
    """Extract required/preferred/general keyword buckets from any JD format.

    Headings are hints, never prerequisites. If there are no recognizable
    headings the whole JD becomes the general bucket. If headings exist,
    unclassified prose still contributes at a reduced weight so an unusual
    format never causes an empty/invalid ATS request.
    """
    jd_plain = _remove_nontechnical_metadata_lines(_strip_html(jd_text or ""))
    sections = _parse_jd_sections(jd_plain)

    has_priority_sections = any(
        section_type in {"required", "nice"}
        for section_type, _ in sections
    )
    has_any_structured = any(
        section_type in {"required", "nice", "skill"}
        for section_type, _ in sections
    )

    required = Counter()
    preferred = Counter()
    general = Counter()
    required_or: list[tuple[frozenset, float]] = []
    preferred_or: list[tuple[frozenset, float]] = []
    general_or: list[tuple[frozenset, float]] = []

    def add_section(target: Counter, target_or: list, text: str, weight: float = 1.0) -> None:
        normalized = _normalize(text)
        alternatives = _extract_or_alternatives(normalized)
        bigrams = _extract_bigrams(normalized)
        remainder = _remove_bigrams_from_text(normalized)
        counts = Counter(_tokenize_unigrams(remainder))
        counts.update(bigrams)
        for token, freq in counts.items():
            target[token] += freq * weight
        target_or.extend((group, weight) for group in alternatives)

    for section_type, section_text in sections:
        if section_type == "ignore":
            continue

        if section_type == "required":
            add_section(required, required_or, section_text)
        elif section_type == "nice":
            add_section(preferred, preferred_or, section_text)
        elif section_type == "skill":
            # Responsibilities and generic skill-bearing prose are supporting
            # context when explicit priority sections exist. They must not be
            # silently promoted to mandatory requirements. When the JD has no
            # priority headings, this content becomes part of the general ATS
            # requirement pool instead.
            weight = 0.25 if has_priority_sections else 0.8
            add_section(general, general_or, section_text, weight)
        else:
            # Never reject or drop an unusual JD format. Unclassified prose is
            # a small supporting signal when explicit sections exist and the
            # complete signal when the JD is free-form.
            weight = 0.20 if has_any_structured else 1.0
            add_section(general, general_or, section_text, weight)

    # If heading detection accidentally produced empty structured buckets,
    # recover by scanning the complete JD. This is the final "never reject JD
    # format" fallback.
    if not required and not preferred and not general and jd_plain.strip():
        add_section(general, general_or, jd_plain, 1.0)

    return {
        "required": required,
        "preferred": preferred,
        "general": general,
        "required_or": required_or,
        "preferred_or": preferred_or,
        "general_or": general_or,
        "has_priority_sections": has_priority_sections,
    }


def _resume_keyword_counts(resume_text: str) -> Counter:
    normalized = _normalize(resume_text or "")
    bigrams = _extract_bigrams(normalized)
    remainder = _remove_bigrams_from_text(normalized)
    counts = Counter(_tokenize_unigrams(remainder))
    counts.update(bigrams)
    return counts


def calculate_ats_details(resume_text: str, jd_text: str) -> dict[str, Any]:
    """Calculate ATS from the normal HR-authored JD without any LLM call.

    This function intentionally does not raise a JD-format validation error.
    Empty/unusable input yields a 0 score instead of blocking candidate flow.

    Scoring:
    - If explicit required/preferred priority sections are present, required
      coverage receives 80% and preferred coverage 20% when both exist.
    - Unclassified/general JD content contributes as an additional coverage
      signal, blended conservatively with the structured score.
    - If priorities are not expressed, all extracted JD keywords form one
      general coverage score; Python does not invent an 80/20 split.
    """
    if not resume_text or not jd_text:
        return {
            "ats_score": 0.0,
            "ats_method": ATS_METHOD,
            "strategy": "empty_input_fallback",
            "required": {"matched_weight": 0.0, "total_weight": 0.0, "coverage": 0.0},
            "preferred": {"matched_weight": 0.0, "total_weight": 0.0, "coverage": 0.0},
            "general": {"matched_weight": 0.0, "total_weight": 0.0, "coverage": 0.0},
        }

    buckets = _extract_priority_buckets(jd_text)
    resume_counts = _resume_keyword_counts(resume_text)

    req_m, req_t, req_cov = _score_keyword_counter(
        buckets["required"], resume_counts, buckets["required_or"]
    )
    pref_m, pref_t, pref_cov = _score_keyword_counter(
        buckets["preferred"], resume_counts, buckets["preferred_or"]
    )
    gen_m, gen_t, gen_cov = _score_keyword_counter(
        buckets["general"], resume_counts, buckets["general_or"]
    )

    if req_t and pref_t:
        structured_score = req_cov * 0.80 + pref_cov * 0.20
        strategy = "explicit_required_preferred_80_20"
    elif req_t:
        structured_score = req_cov
        strategy = "required_or_core_coverage"
    elif pref_t:
        structured_score = pref_cov
        strategy = "preferred_only_coverage"
    else:
        structured_score = None
        strategy = "freeform_general_coverage"

    if structured_score is None:
        score = gen_cov
    elif gen_t:
        # General prose is a supporting signal, not a second set of mandatory
        # requirements. Keep explicit skill sections dominant.
        score = structured_score * 0.90 + gen_cov * 0.10
        strategy += "_plus_general_context"
    else:
        score = structured_score

    return {
        "ats_score": round(max(0.0, min(float(score), 100.0)), 2),
        "ats_method": ATS_METHOD,
        "strategy": strategy,
        "required": {
            "matched_weight": round(req_m, 3),
            "total_weight": round(req_t, 3),
            "coverage": req_cov,
        },
        "preferred": {
            "matched_weight": round(pref_m, 3),
            "total_weight": round(pref_t, 3),
            "coverage": pref_cov,
        },
        "general": {
            "matched_weight": round(gen_m, 3),
            "total_weight": round(gen_t, 3),
            "coverage": gen_cov,
        },
    }


def calculate_ats_score(resume_text: str, jd_text: str) -> float:
    """Backward-compatible score-only helper used by existing endpoints."""
    return float(calculate_ats_details(resume_text, jd_text)["ats_score"])
