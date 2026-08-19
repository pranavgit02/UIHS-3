"""UIHS 3 resilient low-token fitment scorer.

Reliability goals:
- preserve the proven old scorer shape: semantic similarity + one Groq skill audit;
- never let malformed/partial LLM output abort fitment;
- never pass LLM-format validation exceptions through the Groq key manager;
- fall back to deterministic ATS coverage when Groq/output/vector services fail;
- keep existing UIHS 2 results readable until explicitly re-scored;
- keep normal scoring to one successful LLM request per candidate;
- allow an emergency model fallback without changing the RAG/chat configuration.
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from dotenv import load_dotenv
from sklearn.metrics.pairwise import cosine_similarity

from services.ats_service import (
    ALIASES,
    _extract_bigrams,
    _normalize,
    _remove_bigrams_from_text,
    _split_merged,
    _strip_html,
    _tokenize_unigrams,
    calculate_ats_details,
)
from services.groq_key_manager import (
    GroqCooldownError,
    GroqKeyManager,
    GroqKeyManagerError,
    NonRotatableGroqError,
)
from services.mongo_service import candidates_collection, roles_collection
from services.qdrant_service import JD_COLLECTION, RESUME_COLLECTION, _embed_document, client
from services.resume_segmenter import split_resume_into_chunks


BACKEND_FOLDER = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_FOLDER / ".env"
STATE_FILE = BACKEND_FOLDER / ".fitment_groq_key_state.json"
load_dotenv(dotenv_path=ENV_FILE, override=True)


# -----------------------------------------------------------------------------
# Compatibility contract used by main.py / current frontend.
# -----------------------------------------------------------------------------
SCORING_METHOD = "simple_semantic_single_pass_resilient_v2"
COMPATIBLE_SCORING_METHODS = {
    SCORING_METHOD,
    "simple_semantic_single_pass_v1",
    "fixed_jd_requirement_coverage_multi_pass_v2",
}


class ConfigurationError(RuntimeError):
    pass


class LLMVerificationError(RuntimeError):
    """Compatibility exception name. The resilient scorer does not raise it for model formatting."""


class CandidateNotFoundError(LookupError):
    pass


class RoleNotFoundError(LookupError):
    pass


class FitmentJDUnavailableError(ValueError):
    """Compatibility name; UIHS 3 scores directly from job_description."""


class FitmentBusyError(RuntimeError):
    pass


FitmentCooldownError = GroqCooldownError


# -----------------------------------------------------------------------------
# Proven scoring design from the old fitment implementation.
# -----------------------------------------------------------------------------
COSINE_FLOOR = 0.50
COSINE_CEILING = 0.88
HARD_CAP = 94.0
WEIGHT_COSINE = 0.40
WEIGHT_TECHNICAL = 0.60
MINOR_GAP_WEIGHT = 0.20


# -----------------------------------------------------------------------------
# Low-token / provider configuration.
# -----------------------------------------------------------------------------
FITMENT_GROQ_MODEL = os.getenv("FITMENT_GROQ_MODEL", "openai/gpt-oss-20b").strip()
FITMENT_GROQ_FALLBACK_MODEL = os.getenv(
    "FITMENT_GROQ_FALLBACK_MODEL", "openai/gpt-oss-20b"
).strip()
FITMENT_GROQ_REASONING_EFFORT = os.getenv(
    "FITMENT_GROQ_REASONING_EFFORT", "low"
).strip().lower()
FITMENT_GROQ_TIMEOUT_SECONDS = float(os.getenv("FITMENT_GROQ_TIMEOUT_SECONDS", "45"))
FITMENT_GROQ_MAX_TOTAL_WAIT_SECONDS = float(
    os.getenv("FITMENT_GROQ_MAX_TOTAL_WAIT_SECONDS", "0")
)
FITMENT_GROQ_MAX_COMPLETION_TOKENS = int(
    os.getenv("FITMENT_GROQ_MAX_COMPLETION_TOKENS", "1600")
)
FITMENT_MAX_RESUME_CHARS = int(os.getenv("FITMENT_MAX_RESUME_CHARS", "6000"))
FITMENT_MAX_JD_CHARS = int(os.getenv("FITMENT_MAX_JD_CHARS", "6000"))
FITMENT_EXECUTION_WAIT_SECONDS = float(os.getenv("FITMENT_EXECUTION_WAIT_SECONDS", "90"))
FITMENT_INCLUDE_DIAGNOSTICS = os.getenv(
    "FITMENT_INCLUDE_DIAGNOSTICS", "false"
).strip().lower() in {"1", "true", "yes", "on"}

if FITMENT_GROQ_MAX_COMPLETION_TOKENS < 500:
    raise ConfigurationError("FITMENT_GROQ_MAX_COMPLETION_TOKENS must be at least 500.")
if FITMENT_MAX_RESUME_CHARS < 1000 or FITMENT_MAX_JD_CHARS < 500:
    raise ConfigurationError("Fitment JD/resume character caps are configured too low.")


_FITMENT_EXECUTION_LOCK = threading.Lock()
_KEY_MANAGER: GroqKeyManager | None = None
_DISABLED_MODELS: set[str] = set()


# -----------------------------------------------------------------------------
# Prompt: intentionally preserves the proven low-token prompt shape.
# -----------------------------------------------------------------------------
def _build_prompt(jd_text: str, resume_text: str) -> str:
    return f"""You are a strict technical recruiter performing a factual skill audit.
You will work in two passes. Follow each step exactly.

PASS 1 - EXTRACT CANDIDATE SKILLS FROM RESUME
Read the RESUME TEXT below carefully.
List every technical skill, tool, framework, programming language, platform,
methodology, or technical domain knowledge that is explicitly supported by the resume.

Rules for Pass 1:
- Include evidence from Skills, Projects, Experience and Certifications.
- Do not infer unrelated skills from a broad field/title.
- Soft skills and business skills are not technical skills.
- Phrases such as "basic exposure", "limited experience", "introductory knowledge",
  or "little hands-on work" are weak evidence unless the resume also shows concrete use.

PASS 2 - COMPARE AGAINST JD REQUIREMENTS
Read the JD TEXT and identify required/core and preferred/nice-to-have technical skills.
For each JD technical skill:
- supported by the resume (or a direct/common technical synonym) -> matched_skills
- required/core and absent -> gap_analysis.major
- preferred/nice-to-have and absent -> gap_analysis.minor

ABSOLUTE OUTPUT RULES
1. A skill must not appear in both matched_skills and gap_analysis.
2. skills_to_add may only contain skills from gap_analysis.
3. learning_resources may only address gap_analysis skills.
4. Do not add technologies that are not required/preferred by the JD.
5. Ignore years of experience, education, seniority, location, salary, notice period,
   and hiring suitability. Score technical capability only.
6. Return JSON only. No markdown and no explanation outside the JSON.

Return this JSON shape:
{{
  "candidate_skills_found": ["resume-supported technical skill"],
  "matched_skills": ["JD skill supported by resume"],
  "gap_analysis": {{
    "major": ["missing required/core JD skill"],
    "minor": ["missing preferred JD skill"]
  }},
  "suggestions": {{
    "resume_improvements": "short practical advice",
    "skills_to_add": ["gap skill only"],
    "learning_resources": [
      {{"skill": "gap skill", "resource": "course/platform name or URL"}}
    ]
  }}
}}

RESUME TEXT:
{resume_text}

JD TEXT:
{jd_text}
"""


# -----------------------------------------------------------------------------
# Groq transport. IMPORTANT: transport returns raw text only. Parsing happens
# after the key manager has completed, so malformed model output can never be
# misclassified as a key/provider failure.
# -----------------------------------------------------------------------------
def _configured_api_keys() -> list[str]:
    """Build fitment key order without changing the one-call scoring design.

    Dedicated fitment keys stay first. The existing full-stack and chat Groq keys
    are appended only as emergency provider fallbacks. This prevents a complete
    fitment LLM outage when the dedicated pool is invalid/restricted, while still
    using at most one successful LLM request for a candidate.
    """
    multi = os.getenv("FITMENT_GROQ_API_KEYS", "").strip()
    if multi:
        keys = [item for item in re.split(r"[,;\s]+", multi) if item]
    else:
        single = os.getenv("FITMENT_GROQ_API_KEY", "").strip()
        keys = [single] if single else []

    for env_name in ("GROQ_API_KEY", "CHAT_GROQ_API_KEY"):
        shared = os.getenv(env_name, "").strip()
        if shared:
            keys.append(shared)

    return list(dict.fromkeys(keys))


def _get_key_manager() -> GroqKeyManager | None:
    global _KEY_MANAGER
    keys = _configured_api_keys()
    if not keys:
        return None
    if _KEY_MANAGER is None:
        _KEY_MANAGER = GroqKeyManager(
            api_keys=keys,
            state_file=STATE_FILE,
            max_total_wait_seconds=FITMENT_GROQ_MAX_TOTAL_WAIT_SECONDS,
        )
    return _KEY_MANAGER


def _model_candidates() -> list[str]:
    models = [FITMENT_GROQ_MODEL]
    if FITMENT_GROQ_FALLBACK_MODEL:
        models.append(FITMENT_GROQ_FALLBACK_MODEL)
    return [model for model in dict.fromkeys(models) if model and model not in _DISABLED_MODELS]


def _call_one_model(model: str, prompt: str) -> tuple[str, dict[str, Any]]:
    manager = _get_key_manager()
    if manager is None:
        return "", {"warning": "No fitment Groq API key is configured."}

    try:
        from groq import Groq
    except ImportError:
        return "", {"warning": "The groq package is not installed."}

    def request_with_key(api_key: str, fingerprint: str) -> tuple[str, dict[str, Any]]:
        groq = Groq(
            api_key=api_key,
            max_retries=0,
            timeout=FITMENT_GROQ_TIMEOUT_SECONDS,
        )
        response = groq.chat.completions.create(
            messages=[{"role": "user", "content": prompt}],
            model=model,
            temperature=0.0,
            max_completion_tokens=FITMENT_GROQ_MAX_COMPLETION_TOKENS,
            response_format={"type": "json_object"},
            # Keep GPT-OSS reasoning small and hidden. This changes only the
            # provider request, not the existing one-call fitment scoring logic.
            reasoning_effort=FITMENT_GROQ_REASONING_EFFORT,
            include_reasoning=False,
        )

        # Empty content is not raised through the key manager. It is a model
        # output quality issue and is handled locally after transport succeeds.
        content = response.choices[0].message.content or ""
        usage = getattr(response, "usage", None)
        metadata: dict[str, Any] = {
            "model": model,
            "key_fingerprint": fingerprint,
        }
        if usage is not None:
            for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
                value = getattr(usage, field, None)
                if isinstance(value, int):
                    metadata[field] = value
        return str(content).strip(), metadata

    try:
        content = manager.execute(request_with_key)
        # manager.execute returns only the request result, not metadata, so the
        # key manager's internal log remains the source for transport diagnostics.
        return str(content or "").strip(), {"model": model}
    except NonRotatableGroqError as exc:
        # A retired/unsupported model commonly surfaces as 400/404. Disable it
        # for this backend process so later candidates immediately use fallback.
        _DISABLED_MODELS.add(model)
        return "", {"model": model, "warning": f"Model unavailable: {exc}"}
    except GroqCooldownError as exc:
        return "", {
            "model": model,
            "warning": f"All fitment keys cooling down; local fallback used ({exc.retry_after_seconds}s).",
        }
    except GroqKeyManagerError as exc:
        return "", {"model": model, "warning": f"Groq transport unavailable: {exc}"}
    except Exception as exc:
        # Absolute containment: provider/client library surprises never abort fitment.
        return "", {"model": model, "warning": f"Groq call unavailable: {exc}"}


def _call_fitment_llm(prompt: str) -> tuple[str, dict[str, Any]]:
    warnings: list[str] = []
    for model in _model_candidates():
        content, metadata = _call_one_model(model, prompt)
        warning = str(metadata.get("warning") or "").strip()
        if warning:
            warnings.append(warning)

        if content:
            metadata["warnings"] = warnings
            return content, metadata

        # Only try a second model when the first model is transport/model unavailable.
        # Malformed model content is detected later and does NOT trigger another API call.

    return "", {"warnings": warnings}


# -----------------------------------------------------------------------------
# Text preparation.
# -----------------------------------------------------------------------------
def _balanced_crop(text: str, max_characters: int) -> str:
    text = str(text or "").strip()
    if len(text) <= max_characters:
        return text
    head = int(max_characters * 0.65)
    tail = max_characters - head
    return f"{text[:head]}\n...[middle omitted locally]...\n{text[-tail:]}"


def prepare_resume_for_llm(resume_text: str) -> str:
    cleaned = _split_merged(_strip_html(resume_text or ""))
    chunks = split_resume_into_chunks(cleaned, verbose=False)
    if not chunks:
        return _balanced_crop(cleaned, FITMENT_MAX_RESUME_CHARS)

    full_text = "\n\n".join(chunks)
    if len(full_text) <= FITMENT_MAX_RESUME_CHARS:
        return full_text

    result: list[str] = []
    total = 0
    for chunk in chunks:
        remaining = FITMENT_MAX_RESUME_CHARS - total
        if remaining <= 0:
            break
        if len(chunk) + 2 <= remaining:
            result.append(chunk)
            total += len(chunk) + 2
        elif remaining > 100:
            result.append(chunk[:remaining])
            break
    return "\n\n".join(result)


# -----------------------------------------------------------------------------
# Old deterministic grounding layer (proven behavior), with weak-exposure guard.
# -----------------------------------------------------------------------------
_ALIAS_TO_CANON: dict[str, str] = {}
for _canon, _variants in ALIASES.items():
    _ALIAS_TO_CANON[_canon] = _canon
    for _variant in _variants:
        _ALIAS_TO_CANON[_variant] = _canon


def _canon_tok(token: str) -> str:
    return _ALIAS_TO_CANON.get(token, token)


def _resume_token_set(resume_text: str) -> set[str]:
    normalized = _normalize(resume_text)
    bigrams = _extract_bigrams(normalized)
    remainder = _remove_bigrams_from_text(normalized)
    unigrams = _tokenize_unigrams(remainder)
    return {_canon_tok(token) for token in (set(unigrams) | set(bigrams.keys()))}


CONCEPT_SYNONYMS = {
    "image generation": ["gan", "gans", "generative adversarial network", "diffusion", "stable diffusion", "vae"],
    "image synthesis": ["gan", "gans", "diffusion", "stable diffusion", "vae"],
    "image classification": ["resnet", "vgg", "efficientnet", "vit", "cnn"],
    "object detection": ["yolo", "faster rcnn", "rcnn", "detr", "ssd"],
    "image segmentation": ["unet", "deeplab", "segformer", "mask rcnn"],
    "semantic segmentation": ["unet", "deeplab", "segformer", "fcn"],
    "large language model": ["llm", "gpt", "bert", "llama", "mistral", "transformer"],
    "text generation": ["gpt", "llm", "language model", "seq2seq"],
    "named entity recognition": ["ner", "spacy", "bert"],
    "vector database": ["qdrant", "faiss", "pinecone", "milvus", "chroma", "weaviate"],
    "vector search": ["faiss", "qdrant", "ann", "hnsw", "semantic search"],
    "similarity search": ["faiss", "qdrant", "cosine similarity", "embeddings"],
    "deep learning": ["pytorch", "tensorflow", "keras", "neural network"],
    "machine learning": ["scikit learn", "sklearn", "xgboost", "random forest", "pytorch", "tensorflow"],
}

_WEAK_EXPOSURE_RE = re.compile(
    r"\b(?:basic(?:\s+(?:exposure|knowledge))?|limited(?:\s+(?:experience|exposure))?|"
    r"introductory(?:\s+(?:experience|knowledge))?|little\s+hands[- ]on(?:\s+work)?|"
    r"familiarity\s+with)\b",
    re.IGNORECASE,
)
_ACTION_RE = re.compile(
    r"\b(?:built|implemented|developed|designed|deployed|trained|fine[- ]?tuned|created|"
    r"used|using|integrated|optimized|configured|managed|applied|performed|engineered|"
    r"automated|containerized|wrote|maintained|served)\b",
    re.IGNORECASE,
)


def _phrase_tokens(phrase: str) -> set[str]:
    normalized = _normalize(phrase)
    bigrams = _extract_bigrams(normalized)
    remainder = _remove_bigrams_from_text(normalized)
    unigrams = _tokenize_unigrams(remainder)
    return {_canon_tok(token) for token in (set(unigrams) | set(bigrams.keys()))}


def _tokens_in_resume(tokens: set[str], resume_canon: set[str]) -> bool:
    if not tokens:
        return False
    for token in tokens:
        forms = {token} | {_canon_tok(form) for form in ALIASES.get(token, [])}
        if not forms.intersection(resume_canon):
            return False
    return True


def _split_alternatives(skill: str) -> list[str]:
    alternatives: list[str] = []
    for match in re.finditer(r"\(([^)]*)\)", skill):
        for piece in re.split(r"[,/]|\bor\b|\betc\b|&|;", match.group(1), flags=re.IGNORECASE):
            piece = piece.strip()
            if piece:
                alternatives.append(piece)
    outside = re.sub(r"\([^)]*\)", " ", skill)
    for piece in re.split(r"\s*(?:/|\bor\b|&|;|\bvs\b)\s*", outside, flags=re.IGNORECASE):
        piece = piece.strip().strip(",").strip()
        if piece:
            alternatives.append(piece)
    return alternatives or [skill.strip()]


def _has_strong_skill_evidence(skill: str, resume_text: str) -> bool:
    """Token presence plus weak-exposure suppression.

    This intentionally stays simpler than the GPT-OSS requirement engine. The
    purpose is to retain the stable old scorer while blocking the most common
    false-positive pattern the project previously identified.
    """
    resume_canon = _resume_token_set(resume_text)
    candidates = _split_alternatives(skill)

    matched_any = False
    for alternative in candidates:
        if _tokens_in_resume(_phrase_tokens(alternative), resume_canon):
            matched_any = True
            break

    normalized_skill = _normalize(skill).strip()
    if not matched_any:
        for concept, evidence_list in CONCEPT_SYNONYMS.items():
            if not re.search(r"\b" + re.escape(concept) + r"\b", normalized_skill):
                continue
            if any(_tokens_in_resume(_phrase_tokens(evidence), resume_canon) for evidence in evidence_list):
                matched_any = True
                break

    if not matched_any:
        return False

    # If the only line-level evidence is explicitly weak, require an action line.
    skill_words = [part for part in re.split(r"\s+", _normalize(skill)) if len(part) >= 2]
    for line in str(resume_text or "").splitlines():
        normalized_line = _normalize(line)
        if not normalized_line:
            continue
        if skill_words and not any(word in normalized_line for word in skill_words):
            continue
        if _WEAK_EXPOSURE_RE.search(line) and not _ACTION_RE.search(line):
            continue
        return True

    # Legacy token/concept match may come from aliases not sharing JD wording.
    # Keep it unless the resume globally contains only a weak-exposure statement.
    weak_lines = [line for line in str(resume_text or "").splitlines() if _WEAK_EXPOSURE_RE.search(line)]
    if weak_lines and not any(_ACTION_RE.search(line) for line in str(resume_text or "").splitlines()):
        return False
    return True


def _dedup_by_canon(skills: list[Any]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for skill in skills:
        text = str(skill).strip()
        key = _normalize(text).strip()
        if key and key not in seen:
            seen.add(key)
            output.append(text)
    return output


def _normalize_list(items: Any) -> list[str]:
    if not isinstance(items, list):
        return []
    return _dedup_by_canon(
        [item.get("skill", "") if isinstance(item, dict) else item for item in items]
    )


def _clean_llm_gap_output(raw_output: dict[str, Any]) -> dict[str, Any]:
    matched_raw: Any = []
    gap_data: Any = {}
    suggestions_data: Any = {}

    for key, value in raw_output.items():
        clean_key = str(key).lower().replace("_", "").replace("-", "").replace(" ", "")
        if clean_key == "matchedskills":
            matched_raw = value
        elif clean_key == "gapanalysis":
            gap_data = value
        elif clean_key == "suggestions":
            suggestions_data = value

    matched = _normalize_list(matched_raw)
    minor: list[str] = []
    major: list[str] = []
    if isinstance(gap_data, dict):
        for key, value in gap_data.items():
            clean_key = str(key).lower().replace("_", "").replace("-", "").replace(" ", "")
            if clean_key in {"minor", "minorgaps"}:
                minor = _normalize_list(value)
            elif clean_key in {"major", "majorgaps"}:
                major = _normalize_list(value)

    matched_keys = {_normalize(skill).strip() for skill in matched}
    minor = [skill for skill in minor if _normalize(skill).strip() not in matched_keys]
    major = [skill for skill in major if _normalize(skill).strip() not in matched_keys]

    resume_improvements = ""
    skills_to_add: list[str] = []
    learning_resources: list[dict[str, str]] = []
    if isinstance(suggestions_data, dict):
        resume_improvements = suggestions_data.get("resume_improvements", "")
        if isinstance(resume_improvements, list):
            resume_improvements = " ".join(str(item) for item in resume_improvements)
        skills_to_add = _normalize_list(suggestions_data.get("skills_to_add", []))
        raw_resources = suggestions_data.get("learning_resources", [])
        if isinstance(raw_resources, list):
            for resource in raw_resources:
                if not isinstance(resource, dict):
                    continue
                skill = str(resource.get("skill") or "").strip()
                url = str(resource.get("resource") or resource.get("url") or "").strip()
                if skill:
                    learning_resources.append({"skill": skill, "resource": url})

    gaps = minor + major
    gap_keys = {_normalize(skill).strip() for skill in gaps}
    skills_to_add = [skill for skill in skills_to_add if _normalize(skill).strip() in gap_keys]
    learning_resources = [
        resource
        for resource in learning_resources
        if _normalize(resource.get("skill", "")).strip() in gap_keys
    ]

    return {
        "gap_analysis": {"minor": minor, "major": major},
        "suggestions": {
            "resume_improvements": str(resume_improvements or ""),
            "skills_to_add": skills_to_add,
            "learning_resources": learning_resources,
        },
        "matched_skills": matched,
    }


def _ground_fitment_against_resume(cleaned: dict[str, Any], resume_text: str) -> dict[str, Any]:
    matched = cleaned.get("matched_skills", [])
    minor = cleaned.get("gap_analysis", {}).get("minor", [])
    major = cleaned.get("gap_analysis", {}).get("major", [])

    grounded_matched = [skill for skill in matched if _has_strong_skill_evidence(skill, resume_text)]
    true_minor: list[str] = []
    true_major: list[str] = []
    rescued: list[str] = []

    for skill in minor:
        (rescued if _has_strong_skill_evidence(skill, resume_text) else true_minor).append(skill)
    for skill in major:
        (rescued if _has_strong_skill_evidence(skill, resume_text) else true_major).append(skill)

    final_matched = _dedup_by_canon(grounded_matched + rescued)
    gap_keys = {_normalize(skill).strip() for skill in true_minor + true_major}
    suggestions = cleaned.get("suggestions", {})

    skills_to_add = [
        skill for skill in suggestions.get("skills_to_add", [])
        if _normalize(str(skill)).strip() in gap_keys
    ]
    resources = [
        resource for resource in suggestions.get("learning_resources", [])
        if isinstance(resource, dict)
        and _normalize(str(resource.get("skill", ""))).strip() in gap_keys
    ]

    return {
        "gap_analysis": {
            "minor": sorted(_dedup_by_canon(true_minor)),
            "major": sorted(_dedup_by_canon(true_major)),
        },
        "suggestions": {
            "resume_improvements": suggestions.get("resume_improvements", ""),
            "skills_to_add": sorted(_dedup_by_canon(skills_to_add)),
            "learning_resources": resources,
        },
        "matched_skills": sorted(final_matched),
    }


# -----------------------------------------------------------------------------
# Tolerant parser. Any malformed output -> None -> deterministic fallback.
# NEVER raise for model formatting.
# -----------------------------------------------------------------------------
def _parse_llm_payload(raw_output: Any) -> dict[str, Any] | None:
    if isinstance(raw_output, dict):
        return raw_output
    if raw_output is None:
        return None

    text = str(raw_output).strip()
    if not text:
        return None

    # Remove common Markdown fences even though JSON mode should avoid them.
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)

    candidates = [text]
    match = re.search(r"\{[\s\S]*\}", text)
    if match and match.group(0) != text:
        candidates.append(match.group(0))

    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        if isinstance(value, dict):
            # Some providers/models wrap the actual object one level deep.
            for wrapper_key in ("result", "output", "data", "fitment"):
                nested = value.get(wrapper_key)
                if isinstance(nested, dict):
                    return nested
            return value
    return None


def _analysis_has_signal(cleaned: dict[str, Any]) -> bool:
    return bool(
        cleaned.get("matched_skills")
        or cleaned.get("gap_analysis", {}).get("minor")
        or cleaned.get("gap_analysis", {}).get("major")
    )


def _fallback_analysis(message: str) -> dict[str, Any]:
    return {
        "matched_skills": [],
        "gap_analysis": {"minor": [], "major": []},
        "suggestions": {
            "resume_improvements": message,
            "skills_to_add": [],
            "learning_resources": [],
        },
    }


# -----------------------------------------------------------------------------
# Scoring helpers.
# -----------------------------------------------------------------------------
def _normalise_cosine(raw: float) -> float:
    if raw <= COSINE_FLOOR:
        return 0.0
    if raw >= COSINE_CEILING:
        return 100.0
    return round((raw - COSINE_FLOOR) / (COSINE_CEILING - COSINE_FLOOR) * 100, 2)


def _display_semantic(raw: float) -> float:
    if raw <= COSINE_FLOOR:
        return 0.0
    if raw >= COSINE_CEILING:
        return 1.0
    return round((raw - COSINE_FLOOR) / (COSINE_CEILING - COSINE_FLOOR), 4)


def _llm_skill_score(matched: list[Any], minor: list[Any], major: list[Any]) -> float:
    total = len(matched) + len(minor) + len(major)
    if total == 0:
        return 0.0
    weighted = len(matched) + (len(minor) * MINOR_GAP_WEIGHT)
    return round((weighted / total) * 100, 2)


def _blend(cosine_score: float | None, technical_score: float) -> tuple[float, dict[str, float]]:
    if cosine_score is None:
        return round(min(technical_score, HARD_CAP), 2), {"semantic": 0.0, "technical": 1.0}
    blended = cosine_score * WEIGHT_COSINE + technical_score * WEIGHT_TECHNICAL
    return round(min(blended, HARD_CAP), 2), {
        "semantic": WEIGHT_COSINE,
        "technical": WEIGHT_TECHNICAL,
    }


def _get_vector_by_id(collection: str, point_id: Any) -> np.ndarray | None:
    try:
        result = client.retrieve(
            collection_name=collection,
            ids=[point_id],
            with_vectors=True,
        )
    except Exception:
        return None

    if result and getattr(result[0], "vector", None):
        return np.array(result[0].vector).reshape(1, -1)
    return None


def _compute_semantic_component(
    candidate_id: str,
    role_id: Any,
    resume_text: str,
    jd_text: str,
) -> tuple[float | None, float | None, float | None, str | None]:
    try:
        resume_id = int(str(candidate_id).replace("CND-", ""))
    except (TypeError, ValueError):
        resume_id = candidate_id

    try:
        jd_vector_id: Any = int(role_id)
    except (TypeError, ValueError):
        jd_vector_id = role_id

    resume_vector = _get_vector_by_id(RESUME_COLLECTION, resume_id)
    jd_vector = _get_vector_by_id(JD_COLLECTION, jd_vector_id)

    try:
        if resume_vector is None:
            resume_vector = np.array(_embed_document(resume_text)).reshape(1, -1)
        if jd_vector is None:
            jd_vector = np.array(_embed_document(jd_text)).reshape(1, -1)
        if resume_vector.shape != jd_vector.shape:
            raise ValueError(
                f"Embedding dimensions differ: resume={resume_vector.shape}, jd={jd_vector.shape}"
            )
        raw = float(cosine_similarity(resume_vector, jd_vector)[0][0])
        return _normalise_cosine(raw), raw, _display_semantic(raw), None
    except Exception as exc:
        # Semantic failure never blocks fitment. Technical/ATS signal is reweighted to 100%.
        return None, None, None, f"Semantic component unavailable: {exc}"


def _role_id_variants(role_id: Any) -> list[Any]:
    variants: list[Any] = [role_id, str(role_id)]
    try:
        variants.append(int(role_id))
    except (TypeError, ValueError):
        pass
    return list(dict.fromkeys(variants))


def _find_role(role_id: Any) -> dict[str, Any] | None:
    return roles_collection.find_one(
        {"role_id": {"$in": _role_id_variants(role_id)}},
        {"_id": 0, "role_id": 1, "role": 1, "job_description": 1},
    )


def is_current_fitment_result(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.get("scoring_method") in COMPATIBLE_SCORING_METHODS
        and isinstance(value.get("fitment_score"), (int, float))
    )


def get_cached_fitment_result(candidate_id: str) -> dict[str, Any] | None:
    candidate = candidates_collection.find_one(
        {"candidate_id": candidate_id},
        {"_id": 0, "candidate_id": 1, "results": 1},
    )
    if not candidate:
        raise CandidateNotFoundError(f"Candidate '{candidate_id}' was not found.")
    result = candidate.get("results")
    return result if is_current_fitment_result(result) else None


# -----------------------------------------------------------------------------
# Main entry point.
# -----------------------------------------------------------------------------
def score_fitment_logic(candidate_id: str, force_rescore: bool = False) -> dict[str, Any] | None:
    candidate = candidates_collection.find_one(
        {"candidate_id": candidate_id},
        {
            "_id": 0,
            "candidate_id": 1,
            "applied_role_id": 1,
            "resume_text": 1,
            "results": 1,
        },
    )
    if not candidate:
        raise CandidateNotFoundError(f"Candidate '{candidate_id}' was not found.")

    cached = candidate.get("results")
    if not force_rescore:
        return cached if is_current_fitment_result(cached) else None

    acquired = _FITMENT_EXECUTION_LOCK.acquire(
        timeout=max(0.0, FITMENT_EXECUTION_WAIT_SECONDS)
    )
    if not acquired:
        raise FitmentBusyError(
            "Another fitment calculation is still running. Try Re-score again shortly."
        )

    try:
        role_id = candidate.get("applied_role_id")
        role = _find_role(role_id)
        if not role:
            raise RoleNotFoundError(
                f"Role '{role_id}' for candidate '{candidate_id}' was not found."
            )

        jd_text = str(role.get("job_description") or "").strip()
        resume_text = str(candidate.get("resume_text") or "").strip()
        if not jd_text:
            raise FitmentJDUnavailableError(
                f"Role '{role.get('role', role_id)}' has no usable job description."
            )
        if not resume_text:
            raise ValueError(f"Candidate '{candidate_id}' has no extracted resume text.")

        # This deterministic scorer is already designed to accept arbitrary JD format
        # and never reject it. It is both a diagnostic breakdown and the no-LLM fallback.
        ats_details = calculate_ats_details(resume_text, jd_text)
        ats_score = float(ats_details.get("ats_score") or 0.0)

        semantic_score, raw_cosine, semantic_display, semantic_warning = (
            _compute_semantic_component(candidate_id, role_id, resume_text, jd_text)
        )

        jd_for_llm = _balanced_crop(_strip_html(jd_text), FITMENT_MAX_JD_CHARS)
        resume_for_llm = prepare_resume_for_llm(resume_text)
        prompt = _build_prompt(jd_for_llm, resume_for_llm)

        raw_output, llm_transport = _call_fitment_llm(prompt)
        parsed = _parse_llm_payload(raw_output)

        analysis_source = "gpt_oss_single_pass"
        llm_warning: str | None = None

        if parsed is not None:
            cleaned = _clean_llm_gap_output(parsed)
            grounded = _ground_fitment_against_resume(cleaned, resume_text)
        else:
            grounded = _fallback_analysis(
                "Detailed LLM skill analysis was unavailable for this run. "
                "The fitment score was still calculated using deterministic ATS coverage "
                "and semantic similarity where available."
            )

        if parsed is None or not _analysis_has_signal(grounded):
            # No second LLM call. This is the central reliability guarantee.
            technical_score = ats_score
            analysis_source = "deterministic_ats_fallback"
            if parsed is not None and not _analysis_has_signal(grounded):
                llm_warning = "LLM JSON contained no usable matched/gap skill signal; ATS fallback used."
            else:
                llm_warning = "LLM output was empty/malformed/unavailable; ATS fallback used."
        else:
            matched = grounded.get("matched_skills", [])
            minor = grounded.get("gap_analysis", {}).get("minor", [])
            major = grounded.get("gap_analysis", {}).get("major", [])
            technical_score = _llm_skill_score(matched, minor, major)

        fitment_score, weights = _blend(semantic_score, technical_score)

        required_section = ats_details.get("required") or {}
        preferred_section = ats_details.get("preferred") or {}

        score_calculation: dict[str, Any] = {
            "method": SCORING_METHOD,
            "semantic": {
                "coverage": round(float(semantic_score or 0.0), 2),
                "weight": weights["semantic"],
                "available": semantic_score is not None,
            },
            "technical": {
                "coverage": round(float(technical_score), 2),
                "weight": weights["technical"],
                "source": analysis_source,
            },
            "required": {
                "coverage": round(float(required_section.get("coverage") or 0.0), 2),
            },
            "preferred": {
                "coverage": round(float(preferred_section.get("coverage") or 0.0), 2),
            },
            "formula": (
                "40% semantic + 60% technical, capped at 94%"
                if semantic_score is not None
                else "technical component reweighted to 100% because semantic embeddings were unavailable; capped at 94%"
            ),
        }

        result: dict[str, Any] = {
            "candidate_id": candidate_id,
            "applied_role_id": str(role_id),
            "fitment_score": fitment_score,
            "scoring_method": SCORING_METHOD,
            "fitment_jd_stale": False,
            "semantic_similarity": semantic_display,
            "raw_cosine": round(raw_cosine, 4) if raw_cosine is not None else None,
            "cosine_component": round(float(semantic_score), 2) if semantic_score is not None else None,
            "llm_component": round(float(technical_score), 2),
            "analysis_source": analysis_source,
            "score_calculation": score_calculation,
            "gap_analysis": grounded.get("gap_analysis", {"minor": [], "major": []}),
            "matched_skills": grounded.get("matched_skills", []),
            "suggestions": grounded.get("suggestions", {}),
            "requirement_analysis": [],
            "scored_at": datetime.now(),
        }

        diagnostics = {
            "semantic_warning": semantic_warning,
            "llm_warning": llm_warning,
            "transport_warnings": llm_transport.get("warnings", []),
            "requested_model": FITMENT_GROQ_MODEL,
            "analysis_source": analysis_source,
            "ats_fallback_score": ats_score,
        }
        if FITMENT_INCLUDE_DIAGNOSTICS:
            result["diagnostics"] = diagnostics

        update = candidates_collection.update_one(
            {"candidate_id": candidate_id},
            {"$set": {"results": result}},
        )
        if update.matched_count != 1:
            raise CandidateNotFoundError(
                f"Candidate '{candidate_id}' disappeared before the fitment result could be saved."
            )

        print(
            f"📊 Fitment [{candidate_id}] source={analysis_source} "
            f"semantic={semantic_score if semantic_score is not None else 'NA'} "
            f"technical={technical_score:.2f} final={fitment_score:.2f}"
        )
        if semantic_warning:
            print(f"⚠️ {semantic_warning}")
        if llm_warning:
            print(f"⚠️ {llm_warning}")
        for warning in llm_transport.get("warnings", []):
            print(f"⚠️ {warning}")

        return result
    finally:
        _FITMENT_EXECUTION_LOCK.release()


__all__ = [
    "CandidateNotFoundError",
    "ConfigurationError",
    "FitmentBusyError",
    "FitmentCooldownError",
    "FitmentJDUnavailableError",
    "LLMVerificationError",
    "RoleNotFoundError",
    "SCORING_METHOD",
    "get_cached_fitment_result",
    "is_current_fitment_result",
    "score_fitment_logic",
]
