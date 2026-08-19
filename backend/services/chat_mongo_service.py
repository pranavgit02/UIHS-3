from __future__ import annotations

import re
import unicodedata
from typing import Any

from pymongo import ASCENDING, DESCENDING

from services.mongo_service import candidates_collection, roles_collection


# Inclusion projections are deliberate. The chat layer cannot accidentally load
# resume_file, contact fields, ATS data, interview data, or fitment analysis.
IDENTITY_PROJECTION = {
    "_id": 0,
    "candidate_id": 1,
    "name": 1,
    "applied_role": 1,
    "applied_role_id": 1,
}
RANK_PROJECTION = {
    **IDENTITY_PROJECTION,
    "results.fitment_score": 1,
}
DETAIL_PROJECTION = {
    **IDENTITY_PROJECTION,
    "resume_text": 1,
}
ROLE_LIST_PROJECTION = {
    "_id": 0,
    "role_id": 1,
    "role": 1,
    "positions": 1,
    "status": 1,
}
ROLE_DETAIL_PROJECTION = {
    **ROLE_LIST_PROJECTION,
    "job_description": 1,
}

# New candidate-record operations use topic-specific inclusion projections.
# Keeping them separate from DETAIL_PROJECTION prevents existing resume-detail
# operations from gaining access to ATS, scheduling, interview or lifecycle data.
CANDIDATE_APPLICATION_PROJECTION = {
    **IDENTITY_PROJECTION,
    "datetime": 1,
    "hr_id": 1,
}
CANDIDATE_ATS_PROJECTION = {
    **IDENTITY_PROJECTION,
    "ats_score": 1,
    "ats_method": 1,
    "manual_override": 1,
}
CANDIDATE_FITMENT_PROJECTION = {
    **IDENTITY_PROJECTION,
    "results.fitment_score": 1,
    "results.scoring_method": 1,
    "results.scored_at": 1,
    "results.fitment_jd_stale": 1,
}
CANDIDATE_SCHEDULE_PROJECTION = {
    **IDENTITY_PROJECTION,
    "status": 1,
    "interview_details.interviewer_id": 1,
    "interview_details.interviewer_name": 1,
    "interview_details.interviewer_email": 1,
    "interview_details.scheduled_datetime": 1,
    "interview_details.meeting_link": 1,
    "interview_details.scheduled_by_hr_id": 1,
    "interview_details.scheduled_by_hr_name": 1,
    "interview_details.scheduled_round": 1,
}
CANDIDATE_INTERVIEWS_PROJECTION = {
    **IDENTITY_PROJECTION,
    "interviews.round": 1,
    "interviews.interviewer_id": 1,
    "interviews.ratings.communication": 1,
    "interviews.ratings.problem_solving": 1,
    "interviews.ratings.domain_knowledge": 1,
    "interviews.comments": 1,
    "interviews.datetime": 1,
}
CANDIDATE_LIFECYCLE_PROJECTION = {
    **IDENTITY_PROJECTION,
    "candidate_selected": 1,
    "candidate_rejected": 1,
    "candidate_joined": 1,
    "candidate_not_joined": 1,
}
CANDIDATE_OFFER_STATUS_PROJECTION = {
    **IDENTITY_PROJECTION,
    "offer_generated": 1,
}

_CANDIDATE_STORED_DATA_PROJECTIONS = {
    "application": CANDIDATE_APPLICATION_PROJECTION,
    "ats": CANDIDATE_ATS_PROJECTION,
    "fitment": CANDIDATE_FITMENT_PROJECTION,
    "schedule": CANDIDATE_SCHEDULE_PROJECTION,
    "interviews": CANDIDATE_INTERVIEWS_PROJECTION,
    "lifecycle": CANDIDATE_LIFECYCLE_PROJECTION,
    "offer_status": CANDIDATE_OFFER_STATUS_PROJECTION,
}

_ROLE_NOISE_TOKENS = {
    "role",
    "roles",
    "job",
    "jobs",
    "position",
    "positions",
    "opening",
    "openings",
    "vacancy",
    "vacancies",
}


def normalise_label(value: object) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii")
    text = text.lower().replace("_", " ").replace("-", " ").replace(".", " ")
    text = re.sub(r"[^a-z0-9+# ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def display_name(value: object) -> str:
    text = re.sub(r"[_-]+", " ", str(value or "")).strip()
    return re.sub(r"\s+", " ", text).title()


def canonical_candidate_id(value: object) -> str | None:
    text = str(value or "")
    match = re.search(r"\bCND[-\s]?(\d+)\b", text, re.IGNORECASE)
    if not match:
        return None
    return f"CND-{match.group(1)}"



def _role_id_values(role_id: object) -> list[object]:
    values: list[object] = [str(role_id)]
    try:
        numeric = int(str(role_id))
        if numeric not in values:
            values.append(numeric)
    except (TypeError, ValueError):
        pass
    return values


def list_candidate_identities(role_id: str | None = None) -> list[dict[str, Any]]:
    query: dict[str, Any] = {}
    if role_id is not None:
        query["applied_role_id"] = {"$in": _role_id_values(role_id)}
    return list(
        candidates_collection.find(query, IDENTITY_PROJECTION).sort(
            [("name", ASCENDING), ("candidate_id", ASCENDING)]
        )
    )


def count_candidates(role_id: str | None = None) -> int:
    query: dict[str, Any] = {}
    if role_id is not None:
        query["applied_role_id"] = {"$in": _role_id_values(role_id)}
    return int(candidates_collection.count_documents(query))


def get_candidate_identities(candidate_ids: list[str]) -> list[dict[str, Any]]:
    if not candidate_ids:
        return []
    ordered_ids = list(dict.fromkeys(candidate_ids))
    docs = list(
        candidates_collection.find(
            {"candidate_id": {"$in": ordered_ids}},
            IDENTITY_PROJECTION,
        )
    )
    by_id = {str(doc.get("candidate_id")): doc for doc in docs}
    return [by_id[cid] for cid in ordered_ids if cid in by_id]


def get_candidate_details(candidate_ids: list[str]) -> list[dict[str, Any]]:
    if not candidate_ids:
        return []
    ordered_ids = list(dict.fromkeys(candidate_ids))
    docs = list(
        candidates_collection.find(
            {"candidate_id": {"$in": ordered_ids}},
            DETAIL_PROJECTION,
        )
    )
    by_id = {str(doc.get("candidate_id")): doc for doc in docs}
    return [by_id[cid] for cid in ordered_ids if cid in by_id]


def get_candidate_stored_data(
    candidate_ids: list[str],
    topic: str,
) -> list[dict[str, Any]]:
    """Read one tightly allowlisted family of directly stored candidate fields.

    This helper deliberately does not expose contact fields, resume_file, fitment
    analysis internals, offer_details, or interview_aggregate generated prose.
    """
    projection = _CANDIDATE_STORED_DATA_PROJECTIONS.get(str(topic or "").strip())
    if projection is None or not candidate_ids:
        return []

    ordered_ids = list(dict.fromkeys(str(cid) for cid in candidate_ids if str(cid)))
    docs = list(
        candidates_collection.find(
            {"candidate_id": {"$in": ordered_ids}},
            projection,
        )
    )
    by_id = {str(doc.get("candidate_id")): doc for doc in docs}
    return [by_id[cid] for cid in ordered_ids if cid in by_id]


def resolve_candidate_reference(reference: object) -> list[dict[str, Any]]:
    """Resolve IDs/names without fuzzy-nearest guessing."""
    raw = str(reference or "").strip()
    if not raw:
        return []

    candidate_id = canonical_candidate_id(raw)
    if candidate_id:
        doc = candidates_collection.find_one(
            {"candidate_id": candidate_id}, IDENTITY_PROJECTION
        )
        return [doc] if doc else []

    requested = normalise_label(raw)
    if not requested:
        return []
    requested_tokens = requested.split()

    exact: list[dict[str, Any]] = []
    token_matches: list[dict[str, Any]] = []
    for candidate in list_candidate_identities():
        candidate_name = normalise_label(candidate.get("name"))
        if candidate_name == requested:
            exact.append(candidate)
            continue
        candidate_tokens = candidate_name.split()
        if requested_tokens and all(token in candidate_tokens for token in requested_tokens):
            token_matches.append(candidate)

    return exact if exact else token_matches


def list_roles(status: str | None = None) -> list[dict[str, Any]]:
    query: dict[str, Any] = {}
    if status is not None:
        query["status"] = status
    return list(
        roles_collection.find(query, ROLE_LIST_PROJECTION).sort("role_id", ASCENDING)
    )


def resolve_role_reference(reference: object) -> list[dict[str, Any]]:
    """
    Resolve a natural role reference against existing roles.

    Example: "python role" can resolve to "Python Developer" because "role"
    is ignored as query noise while "python" must still be present in the role.
    No fuzzy vector/name guessing is used.
    """
    raw = str(reference or "").strip()
    if not raw:
        return []

    roles = list_roles()
    exact_id = [role for role in roles if str(role.get("role_id")) == raw]
    if exact_id:
        return exact_id

    requested = normalise_label(raw)
    exact_name = [
        role for role in roles if normalise_label(role.get("role")) == requested
    ]
    if exact_name:
        return exact_name

    requested_tokens = [
        token for token in requested.split() if token not in _ROLE_NOISE_TOKENS
    ]
    if requested_tokens:
        token_matches = []
        for role in roles:
            role_tokens = set(normalise_label(role.get("role")).split())
            if all(token in role_tokens for token in requested_tokens):
                token_matches.append(role)
        if token_matches:
            return token_matches

    contains = []
    for role in roles:
        role_name = normalise_label(role.get("role"))
        if requested and (requested in role_name or role_name in requested):
            contains.append(role)
    return contains


def get_role_detail(role_id: str) -> dict[str, Any] | None:
    return roles_collection.find_one(
        {"role_id": {"$in": _role_id_values(role_id)}},
        ROLE_DETAIL_PROJECTION,
    )


def rank_candidates(role_id: str, limit: int) -> list[dict[str, Any]]:
    query = {
        "applied_role_id": {"$in": _role_id_values(role_id)},
        "results.fitment_score": {"$type": "number"},
        # A score calculated against the previous JD remains visible in the
        # fitment UI with *, but must not silently drive current top-N ranking.
        "results.fitment_jd_stale": {"$ne": True},
    }
    docs = list(
        candidates_collection.find(query, RANK_PROJECTION)
        .sort(
            [
                ("results.fitment_score", DESCENDING),
                ("name", ASCENDING),
                ("candidate_id", ASCENDING),
            ]
        )
        .limit(int(limit))
    )
    for doc in docs:
        results = doc.pop("results", {})
        doc["fitment_score"] = results.get("fitment_score")
    return docs


def count_candidates_by_role(status: str | None = None) -> list[dict[str, Any]]:
    """
    Return deterministic candidate counts for every stored role.

    Candidate applied_role_id values may be strings or integers, so the
    aggregation normalizes them to strings before joining them back to the
    roles collection. Roles with zero candidates are retained with count 0.
    """
    query: dict[str, Any] = {}
    if status is not None:
        query["status"] = status

    roles = list(
        roles_collection.find(query, ROLE_LIST_PROJECTION).sort("role_id", ASCENDING)
    )
    if not roles:
        return []

    grouped = candidates_collection.aggregate(
        [
            {
                "$match": {
                    "applied_role_id": {"$exists": True, "$ne": None}
                }
            },
            {
                "$group": {
                    "_id": {"$toString": "$applied_role_id"},
                    "candidate_count": {"$sum": 1},
                }
            },
        ]
    )
    counts = {str(row.get("_id")): int(row.get("candidate_count") or 0) for row in grouped}

    result: list[dict[str, Any]] = []
    for role in roles:
        item = dict(role)
        item["candidate_count"] = counts.get(str(role.get("role_id")), 0)
        result.append(item)
    return result



def _literal_resume_term_regex(term: str) -> str:
    """Strict literal regex with harmless separator tolerance only."""
    raw = str(term or "").strip()
    if not raw:
        return r"(?!x)x"

    pieces = [
        re.escape(piece)
        for piece in re.split(r"[\s_-]+", raw)
        if piece
    ]
    core = r"[\s_-]*".join(pieces) if pieces else re.escape(raw)
    return rf"(?<![A-Za-z0-9]){core}(?![A-Za-z0-9])"


def search_candidate_resume_terms(
    terms: list[str],
    *,
    match_mode: str,
    limit: int,
    role_id: str | None = None,
) -> list[dict[str, Any]]:
    """Literal resume-text search only; no aliases, ATS, or fitment fields."""
    clean_terms = [str(term).strip() for term in terms if str(term).strip()]
    if not clean_terms:
        return []

    conditions = [
        {"resume_text": {"$regex": _literal_resume_term_regex(term), "$options": "i"}}
        for term in clean_terms
    ]
    query: dict[str, Any] = {}
    if role_id is not None:
        query["applied_role_id"] = {"$in": _role_id_values(role_id)}
    if match_mode == "any":
        query["$or"] = conditions
    else:
        query["$and"] = conditions

    return list(
        candidates_collection.find(query, DETAIL_PROJECTION)
        .sort([("name", ASCENDING), ("candidate_id", ASCENDING)])
        .limit(int(limit))
    )


def list_candidate_details_for_search(
    *, role_id: str | None = None
) -> list[dict[str, Any]]:
    """Bounded-batch semantic fallback source. Still excludes every non-chat field."""
    query: dict[str, Any] = {}
    if role_id is not None:
        query["applied_role_id"] = {"$in": _role_id_values(role_id)}
    return list(
        candidates_collection.find(query, DETAIL_PROJECTION).sort(
            [("name", ASCENDING), ("candidate_id", ASCENDING)]
        )
    )
