import hashlib
import html
import re
from difflib import SequenceMatcher

from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError

client = MongoClient("mongodb+srv://uihs:uihs321@cluster0.zl0xkn7.mongodb.net/?appName=Cluster0")
db = client["test-positions"]

# Collections
roles_collection = db["roles"]
candidates_collection = db["candidates"]
interviewers_collection = db["interviewers"]
users_collection = db["users"]
closed_roles_collection = db["closed_roles"]

# Unique indexes
candidates_collection.create_index("candidate_id", unique=True)
# Existing candidates do not have resume_text_hash until the one-time backfill.
# A partial unique index excludes those legacy documents while guaranteeing that
# two newly-hashed candidates cannot be inserted with the exact same resume.
candidates_collection.create_index(
    "resume_text_hash",
    unique=True,
    name="candidate_resume_text_hash_unique_v1",
    partialFilterExpression={"resume_text_hash": {"$exists": True}},
)
candidates_collection.create_index([("hr_id", 1), ("applied_role_id", 1), ("_id", 1)])
# Global HR UI reads no longer use hr_id as a visibility boundary.
candidates_collection.create_index([("applied_role_id", 1), ("_id", 1)])
candidates_collection.create_index([
    ("candidate_selected", 1),
    ("candidate_rejected", 1),
    ("status", 1),
    ("applied_role_id", 1),
    ("_id", 1),
])
candidates_collection.create_index([
    ("hr_id", 1),
    ("candidate_selected", 1),
    ("candidate_rejected", 1),
    ("status", 1),
    ("applied_role_id", 1),
    ("_id", 1),
])
candidates_collection.create_index([
    ("interview_details.interviewer_email", 1),
    ("status", 1),
    ("applied_role_id", 1),
    ("_id", 1),
])
candidates_collection.create_index([
    ("interviews.interviewer_id", 1),
    ("applied_role_id", 1),
    ("_id", 1),
])
interviewers_collection.create_index("interviewer_id", unique=True)
users_collection.create_index("user_id", unique=True)
roles_collection.create_index("role_id", unique=True)
# jd_hash is deliberately NON-UNIQUE. Historical duplicate JDs may already exist;
# the application blocks new duplicates without breaking startup on old data.
roles_collection.create_index("jd_hash")
roles_collection.create_index([("hr_id", 1), ("status", 1), ("_id", 1)])
roles_collection.create_index([("status", 1), ("_id", 1)])

def get_role_id_by_name(role_name, hr_id=None):
    """
    Legacy/global role-name lookup.

    hr_id is accepted only for backwards compatibility and is intentionally
    ignored. New candidate flows should send the globally unique role_id.
    """
    del hr_id
    result = roles_collection.find_one({"role": role_name})
    return result["role_id"] if result else None


JD_HASH_VERSION = 1
ROLE_NAME_SIMILARITY_THRESHOLD = 0.78


def normalize_role_name_for_duplicate_check(role_name):
    """
    Normalize only harmless title differences for duplicate-name checks:
    trim, collapse whitespace and compare case-insensitively.
    """
    return re.sub(r"\s+", " ", str(role_name or "").strip()).casefold()


def normalize_job_description_for_hash(jd_text):
    """
    Canonical text used by the exact-JD hash.

    ReactQuill stores HTML while uploaded/plain JDs may be plain text. Formatting
    tags are therefore removed, HTML entities are decoded, and harmless
    whitespace differences are normalized. Letter case and punctuation remain
    significant, so this is still an exact-content duplicate check rather than
    semantic similarity.
    """
    text = str(jd_text or "").replace("\r\n", "\n").replace("\r", "\n")

    # Strip markup only when the input actually looks like HTML. This avoids
    # treating ordinary '<' / '>' characters in a plain-text technical JD as tags.
    if re.search(r"</?[A-Za-z][^>]*>", text):
        text = re.sub(r"(?i)<br\s*/?>", "\n", text)
        text = re.sub(
            r"(?i)</(?:p|div|li|ul|ol|h[1-6]|tr|td|th)>",
            "\n",
            text,
        )
        text = re.sub(r"<[^>]+>", " ", text)

    text = html.unescape(text).replace("\xa0", " ")

    normalized_lines = []
    for line in text.split("\n"):
        line = re.sub(r"[ \t\f\v]+", " ", line).strip()
        if line:
            normalized_lines.append(line)

    return "\n".join(normalized_lines).strip()


def calculate_job_description_hash(jd_text):
    normalized = normalize_job_description_for_hash(jd_text)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _role_duplicate_summary(role_doc, similarity=None):
    summary = {
        "role_id": str(role_doc.get("role_id") or ""),
        "role": str(role_doc.get("role") or ""),
        "status": str(role_doc.get("status") or ""),
    }
    if similarity is not None:
        summary["similarity"] = round(float(similarity), 4)
    return summary


def find_role_creation_conflicts(role_name, jd_text):
    """
    Check ALL roles (open + closed) using the agreed creation priority:

    1. Exact normalized role name -> block.
    2. Exact normalized JD hash anywhere -> block.
    3. Similar lexical role name + different JD -> confirmation warning.

    Existing roles without a backfilled hash are still checked safely by
    calculating their hash from job_description in memory.
    """
    normalized_name = normalize_role_name_for_duplicate_check(role_name)
    jd_hash = calculate_job_description_hash(jd_text)

    roles = list(
        roles_collection.find(
            {},
            {
                "_id": 0,
                "role_id": 1,
                "role": 1,
                "status": 1,
                "job_description": 1,
                "jd_hash": 1,
                "jd_hash_version": 1,
            },
        )
    )

    exact_name_matches = []
    exact_jd_matches = []
    similar_matches = []

    for existing in roles:
        existing_name = normalize_role_name_for_duplicate_check(existing.get("role"))
        if normalized_name and existing_name == normalized_name:
            exact_name_matches.append(_role_duplicate_summary(existing))

        existing_hash = str(existing.get("jd_hash") or "")
        existing_hash_version = existing.get("jd_hash_version")

        # If the migration has not been run yet, or the stored hash belongs to a
        # different future normalization version, compute the current hash live.
        if not existing_hash or existing_hash_version != JD_HASH_VERSION:
            existing_hash = calculate_job_description_hash(
                existing.get("job_description") or ""
            )

        if jd_hash and existing_hash == jd_hash:
            exact_jd_matches.append(_role_duplicate_summary(existing))

        if normalized_name and existing_name and existing_name != normalized_name:
            similarity = SequenceMatcher(
                None,
                normalized_name,
                existing_name,
            ).ratio()
            if similarity >= ROLE_NAME_SIMILARITY_THRESHOLD:
                similar_matches.append(
                    _role_duplicate_summary(existing, similarity=similarity)
                )

    # Highest lexical similarity first, then stable role ID for deterministic UI.
    similar_matches.sort(
        key=lambda item: (
            -float(item.get("similarity") or 0),
            str(item.get("role_id") or ""),
        )
    )

    return {
        "normalized_role_name": normalized_name,
        "jd_hash": jd_hash,
        "jd_hash_version": JD_HASH_VERSION,
        "exact_name_matches": exact_name_matches,
        "exact_jd_matches": exact_jd_matches,
        "similar_name_matches": similar_matches[:5],
    }


# ── ROLES ──────────────────────────────────────────────────────────────────────

def store_job_description(role_id, role, positions, jd_text, filename, hr_id=None):
    """Insert a role and persist the canonical exact-JD hash for future checks."""
    from datetime import datetime
    try:
        doc = {
            "role_id": role_id,
            "role": role,
            "positions": positions,
            "job_description": jd_text,
            "jd_filename": filename,
            "jd_hash": calculate_job_description_hash(jd_text),
            "jd_hash_version": JD_HASH_VERSION,
            "status": "open",
            "created_at": datetime.now()
        }
        if hr_id:
            doc["hr_id"] = hr_id
        result = roles_collection.insert_one(doc)
        return str(result.inserted_id)
    except DuplicateKeyError:
        return None

def get_all_roles(hr_id=None):
    """
    Return all roles globally.

    hr_id is preserved as stored provenance metadata but is no longer a
    visibility filter for the HR portal.
    """
    del hr_id
    return list(roles_collection.find({}, {"_id": 0}))

def get_paginated_roles(hr_id=None, status="open", page=1, page_size=20):
    """
    Return one server-side paginated page for HR -> Roles.

    Open and closed roles are paginated independently. Counts for both tabs are
    returned so the frontend can show full totals without downloading every role.
    """
    if status not in {"open", "closed"}:
        raise ValueError("status must be 'open' or 'closed'")

    page = max(int(page), 1)
    page_size = max(int(page_size), 1)

    # HR portal role visibility is global. hr_id remains only as provenance
    # on stored role documents.
    base_query = {}

    counts = {
        "open": roles_collection.count_documents({**base_query, "status": "open"}),
        "closed": roles_collection.count_documents({**base_query, "status": "closed"}),
    }

    total = counts[status]
    total_pages = (total + page_size - 1) // page_size if total else 0
    skip = (page - 1) * page_size

    items = list(
        roles_collection
        .find({**base_query, "status": status}, {"_id": 0})
        .sort("_id", 1)
        .skip(skip)
        .limit(page_size)
    )

    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": total_pages,
        "counts": counts,
    }

def update_role(role_id, update_data):
    result = roles_collection.update_one(
        {"role_id": role_id},
        {"$set": update_data}
    )
    return result.modified_count

def delete_role(role_id):
    result = roles_collection.delete_one({"role_id": role_id})
    return result.deleted_count

def close_role(role_id):
    from datetime import datetime
    role = roles_collection.find_one({"role_id": role_id})
    if not role or role.get("status") != "open":
        return None
    roles_collection.update_one(
        {"role_id": role_id},
        {"$set": {"status": "closed", "closed_on": datetime.now()}}
    )
    closed_roles_collection.insert_one({
        "role_id": role["role_id"],
        "role": role["role"],
        "closed_on": datetime.now()
    })
    return True

def get_all_closed_roles():
    return list(closed_roles_collection.find({}, {"_id": 0}))


RESUME_HASH_VERSION = 1


def normalize_resume_text_for_hash(resume_text):
    """
    Canonical text for exact-resume duplicate detection.

    Only extraction-noise whitespace is normalized. Letter case, punctuation,
    wording and ordering remain significant: this is NOT semantic matching.
    """
    text = str(resume_text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def calculate_resume_text_hash(resume_text):
    normalized = normalize_resume_text_for_hash(resume_text)
    if not normalized:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _candidate_duplicate_summary(candidate):
    hr_id = str(candidate.get("hr_id") or "")
    added_by_name = None

    if hr_id:
        hr_user = users_collection.find_one(
            {"user_id": hr_id, "role": "HR"},
            {"_id": 0, "name": 1},
        )
        if hr_user:
            added_by_name = str(hr_user.get("name") or "").strip() or None

    return {
        "candidate_id": str(candidate.get("candidate_id") or ""),
        "name": str(candidate.get("name") or ""),
        "applied_role": str(candidate.get("applied_role") or ""),
        "applied_role_id": str(candidate.get("applied_role_id") or ""),
        "hr_id": hr_id,
        "added_by_name": added_by_name,
    }


def find_candidate_resume_duplicate(resume_text):
    """
    Find an existing candidate whose normalized extracted resume text is exact.

    Fast path:
    - indexed resume_text_hash lookup.

    Legacy safety path:
    - until every old record is backfilled, inspect only records that do not
      yet have a current hash and calculate the current hash in memory.
    """
    resume_hash = calculate_resume_text_hash(resume_text)
    if not resume_hash:
        return None

    projection = {
        "_id": 0,
        "candidate_id": 1,
        "name": 1,
        "applied_role": 1,
        "applied_role_id": 1,
        "hr_id": 1,
        "resume_text": 1,
        "resume_text_hash": 1,
        "resume_hash_version": 1,
    }

    existing = candidates_collection.find_one(
        {
            "resume_text_hash": resume_hash,
            "resume_hash_version": RESUME_HASH_VERSION,
        },
        projection,
    )
    if existing:
        return _candidate_duplicate_summary(existing)

    # Compatibility before/while the migration is run. This path disappears
    # naturally once every stored candidate has a current hash.
    legacy_query = {
        "$or": [
            {"resume_text_hash": {"$exists": False}},
            {"resume_text_hash": None},
            {"resume_text_hash": ""},
            {"resume_hash_version": {"$ne": RESUME_HASH_VERSION}},
        ]
    }
    for candidate in candidates_collection.find(legacy_query, projection):
        if calculate_resume_text_hash(candidate.get("resume_text") or "") == resume_hash:
            return _candidate_duplicate_summary(candidate)

    return None


# ── CANDIDATES ─────────────────────────────────────────────────────────────────

def store_candidate(candidate_id, name, applied_role, applied_role_id, resume_text,
                    file_bytes, stored_file_name, email, github, location, phone,
                    timestamp, hr_id=None, ats_score=None, ats_method=None,
                    resume_extraction=None):
    """Insert candidate with an exact-resume hash and HR provenance."""
    resume_text_hash = calculate_resume_text_hash(resume_text)
    if not resume_text_hash:
        raise ValueError("Cannot store a candidate with empty extracted resume text.")

    try:
        doc = {
            "candidate_id": candidate_id,
            "name": name,
            "applied_role": applied_role,
            "applied_role_id": applied_role_id,
            "datetime": timestamp,
            "resume_text": resume_text,
            "resume_text_hash": resume_text_hash,
            "resume_hash_version": RESUME_HASH_VERSION,
            "email": email,
            "github": github,
            "location": location,
            "phone": phone,
            "file_name": stored_file_name,
            "resume_file": file_bytes,
            "ats_score": ats_score,
            "ats_method": ats_method,
            "resume_extraction": resume_extraction or {}
        }
        if hr_id:
            doc["hr_id"] = hr_id
        result = candidates_collection.insert_one(doc)
        return str(result.inserted_id)
    except DuplicateKeyError:
        return None

def get_all_candidates(hr_id=None):
    """
    Return all candidates globally for HR-facing reads.

    hr_id remains stored on candidate documents as provenance (who added the
    candidate) but is no longer a visibility boundary.
    """
    del hr_id
    return list(candidates_collection.find(
        {},
        {
            "_id": 0,
            "resume_file": 0,
            "resume_text_hash": 0,
            "resume_hash_version": 0,
        },
    ))

def get_paginated_fitment_candidates(
    hr_id,
    role_id,
    page=1,
    page_size=20,
    search="",
):
    """
    Return one MongoDB-paginated page for the HR Fitment screen.

    Important:
    - Filters are applied in MongoDB before pagination.
    - Search covers the full global role candidate set, not only the current page.
    - Joined candidates are excluded to preserve the current HR Fitment behavior.
    - Large/unneeded fields such as resume_text and resume_file are never returned.
    - _id is used only for stable insertion-order sorting and is not returned.
    """
    page = max(int(page), 1)
    page_size = max(int(page_size), 1)

    role_variants = [role_id, str(role_id)]
    try:
        role_variants.append(int(role_id))
    except (TypeError, ValueError):
        pass
    role_variants = list(dict.fromkeys(role_variants))

    query = {
        "applied_role_id": {"$in": role_variants},
        "candidate_joined": {"$ne": True},
    }

    search = str(search or "").strip()
    if search:
        escaped = re.escape(search)
        query["$or"] = [
            {"name": {"$regex": escaped, "$options": "i"}},
            {"candidate_id": {"$regex": escaped, "$options": "i"}},
        ]

    total = candidates_collection.count_documents(query)
    skip = (page - 1) * page_size

    projection = {
        "_id": 0,
        "candidate_id": 1,
        "name": 1,
        "applied_role": 1,
        "applied_role_id": 1,
        "file_name": 1,
        "ats_score": 1,
        "status": 1,
        "manual_override": 1,
        "candidate_selected": 1,
        "candidate_rejected": 1,
        "candidate_joined": 1,
        "candidate_not_joined": 1,
        "results": 1,
    }

    items = list(
        candidates_collection
        .find(query, projection)
        .sort("_id", 1)
        .skip(skip)
        .limit(page_size)
    )

    total_pages = (total + page_size - 1) // page_size if total else 0

    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": total_pages,
    }


def _candidate_role_variants(role_id):
    variants = [role_id, str(role_id)]
    try:
        variants.append(int(role_id))
    except (TypeError, ValueError):
        pass
    return list(dict.fromkeys(variants))


def _view_candidates_base_query(hr_id, role_id):
    # hr_id is intentionally ignored: HR UI candidate visibility is global.
    del hr_id
    return {
        "applied_role_id": {"$in": _candidate_role_variants(role_id)},
    }


def _view_candidates_tab_query(hr_id, role_id, tab):
    """
    Mirror the current ViewCandidates.js tab membership rules exactly.
    """
    base = _view_candidates_base_query(hr_id, role_id)

    if tab == "completed":
        return {
            **base,
            "$or": [
                {"candidate_selected": True},
                {"candidate_rejected": True},
            ],
        }

    if tab == "rejected":
        return {
            **base,
            "candidate_selected": {"$ne": True},
            "candidate_rejected": {"$ne": True},
            "manual_override": {"$ne": True},
            "ats_score": {"$ne": None, "$lt": 30},
        }

    if tab == "pending":
        return {
            **base,
            "candidate_selected": {"$ne": True},
            "candidate_rejected": {"$ne": True},
            "$or": [
                {"ats_score": None},
                {"ats_score": {"$gte": 30}},
                {"manual_override": True},
            ],
        }

    raise ValueError(f"Unsupported View Candidates tab: {tab}")


def get_paginated_view_candidates(
    hr_id,
    role_id,
    tab="pending",
    page=1,
    page_size=20,
):
    """
    Return one MongoDB-paginated page for HR -> View Candidates.

    Only the active tab's rows are returned. Counts for all three tabs are
    calculated server-side so React does not need to download every candidate.
    """
    page = max(int(page), 1)
    page_size = max(int(page_size), 1)

    counts = {
        "pending": candidates_collection.count_documents(
            _view_candidates_tab_query(hr_id, role_id, "pending")
        ),
        "rejected": candidates_collection.count_documents(
            _view_candidates_tab_query(hr_id, role_id, "rejected")
        ),
        "completed": candidates_collection.count_documents(
            _view_candidates_tab_query(hr_id, role_id, "completed")
        ),
    }

    query = _view_candidates_tab_query(hr_id, role_id, tab)
    total = counts[tab]
    total_pages = (total + page_size - 1) // page_size if total else 0
    skip = (page - 1) * page_size

    projection = {
        "_id": 0,
        "candidate_id": 1,
        "name": 1,
        "email": 1,
        "applied_role": 1,
        "applied_role_id": 1,
        "ats_score": 1,
        "status": 1,
        "manual_override": 1,
        "candidate_selected": 1,
        "candidate_rejected": 1,
        "candidate_joined": 1,
        "candidate_not_joined": 1,
        "interviews": 1,
        "interview_details": 1,
        "file_name": 1,
        "hr_id": 1,
    }

    items = list(
        candidates_collection
        .find(query, projection)
        .sort("_id", 1)
        .skip(skip)
        .limit(page_size)
    )

    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": total_pages,
        "counts": counts,
    }



def locate_view_candidate(candidate_id, page_size=20):
    """
    Locate a candidate inside HR -> View Candidates without duplicating tab rules.

    Returns the candidate's:
    - applied role ID
    - current View Candidates tab
    - exact 1-based page under that tab

    The tab is determined by reusing _view_candidates_tab_query(), and page
    position uses the same _id ascending order as get_paginated_view_candidates().
    """
    page_size = max(int(page_size), 1)

    candidate = candidates_collection.find_one(
        {"candidate_id": candidate_id},
        {
            "_id": 1,
            "candidate_id": 1,
            "applied_role_id": 1,
            "applied_role": 1,
        },
    )
    if not candidate:
        return None

    role_id = candidate.get("applied_role_id")
    if role_id in (None, ""):
        return None

    # Completed is checked first because final-verdict candidates belong there
    # even if their ATS score would otherwise match another rule.
    for tab in ("completed", "rejected", "pending"):
        tab_query = _view_candidates_tab_query(None, role_id, tab)

        belongs_here = candidates_collection.find_one(
            {
                "$and": [
                    tab_query,
                    {"_id": candidate["_id"]},
                ]
            },
            {"_id": 1},
        )
        if not belongs_here:
            continue

        before_count = candidates_collection.count_documents(
            {
                "$and": [
                    tab_query,
                    {"_id": {"$lt": candidate["_id"]}},
                ]
            }
        )
        page = (before_count // page_size) + 1

        return {
            "candidate_id": str(candidate.get("candidate_id") or candidate_id),
            "role_id": str(role_id),
            "role": str(candidate.get("applied_role") or ""),
            "tab": tab,
            "page": page,
        }

    return None


def search_paginated_hr_candidates(
    hr_id,
    search,
    page=1,
    page_size=20,
):
    """
    Server-side version of the existing global View Candidates search.

    Search runs across all candidates globally, across roles, and
    matches name, candidate ID, email, or applied role.
    """
    page = max(int(page), 1)
    page_size = max(int(page_size), 1)
    search = str(search or "").strip()

    # Search is global across all HR-owned candidate records.
    query = {}

    if search:
        escaped = re.escape(search)
        query["$or"] = [
            {"name": {"$regex": escaped, "$options": "i"}},
            {"candidate_id": {"$regex": escaped, "$options": "i"}},
            {"email": {"$regex": escaped, "$options": "i"}},
            {"applied_role": {"$regex": escaped, "$options": "i"}},
        ]

    total = candidates_collection.count_documents(query)
    total_pages = (total + page_size - 1) // page_size if total else 0
    skip = (page - 1) * page_size

    projection = {
        "_id": 0,
        "candidate_id": 1,
        "name": 1,
        "email": 1,
        "applied_role": 1,
        "applied_role_id": 1,
        "ats_score": 1,
        "manual_override": 1,
        "candidate_selected": 1,
        "candidate_rejected": 1,
        "candidate_joined": 1,
        "candidate_not_joined": 1,
        "status": 1,
    }

    items = list(
        candidates_collection
        .find(query, projection)
        .sort("_id", 1)
        .skip(skip)
        .limit(page_size)
    )

    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": total_pages,
    }




def _schedule_base_query(hr_id, role_id=""):
    # hr_id is intentionally ignored for visibility. It remains stored as
    # candidate provenance and scheduled_by_hr_id metadata.
    del hr_id
    query = {}

    role_id = str(role_id or "").strip()
    if role_id:
        query["applied_role_id"] = {
            "$in": _candidate_role_variants(role_id)
        }

    return query


def _schedule_open_role_variants(hr_id):
    """
    Match the frontend's openRoles rule:
    role.status.trim().toLowerCase() == "open".
    """
    del hr_id
    role_query = {
        "status": {"$regex": r"^\s*open\s*$", "$options": "i"}
    }

    variants = []
    for role in roles_collection.find(role_query, {"_id": 0, "role_id": 1}):
        role_id = role.get("role_id")
        if role_id is None:
            continue
        variants.extend(_candidate_role_variants(role_id))

    return list(dict.fromkeys(variants))


def _schedule_truly_scheduled_expr():
    """
    MongoDB equivalent of ScheduleInterview.js isTrulyScheduled(candidate).

    A candidate is truly scheduled only when:
    - status == "Scheduled"
    - the scheduled round has not already been submitted in interviews[].
    """
    scheduled_round_expr = {
        "$ifNull": [
            "$interview_details.scheduled_round",
            {
                "$add": [
                    {"$size": {"$ifNull": ["$interviews", []]}},
                    1,
                ]
            },
        ]
    }

    interview_rounds_expr = {
        "$map": {
            "input": {"$ifNull": ["$interviews", []]},
            "as": "iv",
            "in": "$$iv.round",
        }
    }

    return {
        "$not": [
            {
                "$in": [
                    scheduled_round_expr,
                    interview_rounds_expr,
                ]
            }
        ]
    }


def _auto_reject_failed_schedule_candidates(hr_id):
    """
    Preserve ScheduleInterview.js autoRejectIfNeeded() without downloading all
    candidates to React.

    Existing behavior is effectively:
    - not already selected/rejected
    - status is NOT "Scheduled"
    - latest completed round average is below 3.0
      -> mark candidate_rejected = True.

    The aggregation reads only interview ratings/rounds for eligible candidates.
    """
    del hr_id
    match_query = {
        "candidate_selected": {"$ne": True},
        "candidate_rejected": {"$ne": True},
        "status": {"$ne": "Scheduled"},
        "interviews.0": {"$exists": True},
    }

    pipeline = [
        {"$match": match_query},
        {"$unwind": "$interviews"},
        {
            "$set": {
                "_schedule_round_avg": {
                    "$avg": {
                        "$map": {
                            "input": {
                                "$objectToArray": {
                                    "$ifNull": ["$interviews.ratings", {}]
                                }
                            },
                            "as": "rating",
                            "in": "$$rating.v",
                        }
                    }
                }
            }
        },
        {"$sort": {"_id": 1, "interviews.round": -1}},
        {
            "$group": {
                "_id": "$_id",
                "last_round_avg": {"$first": "$_schedule_round_avg"},
            }
        },
        {
            "$match": {
                "last_round_avg": {
                    "$ne": None,
                    "$lt": 3,
                }
            }
        },
        {"$project": {"_id": 1}},
    ]

    ids = [row["_id"] for row in candidates_collection.aggregate(pipeline)]
    if not ids:
        return 0

    result = candidates_collection.update_many(
        {"_id": {"$in": ids}},
        {
            "$set": {
                "candidate_rejected": True,
                "candidate_selected": False,
            }
        },
    )
    return result.modified_count


def _schedule_tab_query(hr_id, role_id, tab):
    base = _schedule_base_query(hr_id, role_id)

    if tab == "selected":
        return {
            **base,
            "candidate_selected": True,
        }

    if tab == "rejected":
        return {
            **base,
            "candidate_rejected": True,
        }

    if tab == "scheduled":
        return {
            **base,
            "candidate_selected": {"$ne": True},
            "candidate_rejected": {"$ne": True},
            "status": "Scheduled",
            "$expr": _schedule_truly_scheduled_expr(),
        }

    if tab == "pending":
        open_role_variants = _schedule_open_role_variants(hr_id)

        # Pending is restricted to open roles in the existing frontend.
        selected_role = str(role_id or "").strip()
        if selected_role:
            if str(selected_role) not in {str(v) for v in open_role_variants}:
                return {
                    **base,
                    "candidate_id": {"$exists": False},
                }
            applied_role_filter = {
                "$in": _candidate_role_variants(selected_role)
            }
        else:
            applied_role_filter = {"$in": open_role_variants}

        scheduled_round_expr = {
            "$ifNull": [
                "$interview_details.scheduled_round",
                {
                    "$add": [
                        {"$size": {"$ifNull": ["$interviews", []]}},
                        1,
                    ]
                },
            ]
        }
        interview_rounds_expr = {
            "$map": {
                "input": {"$ifNull": ["$interviews", []]},
                "as": "iv",
                "in": "$$iv.round",
            }
        }

        return {
            **{k: v for k, v in base.items() if k != "applied_role_id"},
            "applied_role_id": applied_role_filter,
            "candidate_selected": {"$ne": True},
            "candidate_rejected": {"$ne": True},
            "$and": [
                {
                    "$or": [
                        {"ats_score": None},
                        {"ats_score": {"$exists": False}},
                        {"ats_score": {"$gte": 30}},
                        {"manual_override": True},
                    ]
                },
                {
                    "$or": [
                        {"status": {"$ne": "Scheduled"}},
                        {
                            "$expr": {
                                "$in": [
                                    scheduled_round_expr,
                                    interview_rounds_expr,
                                ]
                            }
                        },
                    ]
                },
            ],
        }

    raise ValueError(f"Unsupported HR Schedule tab: {tab}")


def get_paginated_hr_schedule_candidates(
    hr_id,
    role_id="",
    tab="pending",
    page=1,
    page_size=20,
    search="",
    from_date="",
    to_date="",
):
    """
    Server-side pagination for HR -> Schedule.

    The four tab rules mirror ScheduleInterview.js:
    - Pending: open role, no final verdict, ATS accepted/overridden, not truly scheduled.
    - Scheduled: truly scheduled, no final verdict.
    - Selected: candidate_selected == True.
    - Rejected: candidate_rejected == True.

    Search is applied server-side by candidate name or candidate ID after the
    role + active-tab rules (and after Scheduled date filtering), before pagination.
    Tab badge counts remain the full unsearched totals.

    The old automatic interview-failure rejection is run server-side first so
    pagination does not hide failed candidates on pages React has not loaded.
    """
    if tab not in {"pending", "scheduled", "selected", "rejected"}:
        raise ValueError(f"Unsupported HR Schedule tab: {tab}")

    page = max(int(page), 1)
    page_size = max(int(page_size), 1)

    _auto_reject_failed_schedule_candidates(hr_id)

    counts = {
        key: candidates_collection.count_documents(
            _schedule_tab_query(hr_id, role_id, key)
        )
        for key in ("pending", "scheduled", "selected", "rejected")
    }

    query = _schedule_tab_query(hr_id, role_id, tab)

    # Scheduled Interviews date-range filter.
    # This only narrows the read query; it does not modify candidate documents.
    from_date = str(from_date or "").strip()
    to_date = str(to_date or "").strip()

    if tab == "scheduled" and (from_date or to_date):
        date_bounds = {}
        if from_date:
            date_bounds["$gte"] = from_date
        if to_date:
            # Inclusive end date for ISO-like datetime-local strings:
            # YYYY-MM-DDTHH:MM
            date_bounds["$lte"] = f"{to_date}\uffff"

        query = {
            "$and": [
                query,
                {
                    "$or": [
                        {"interview_details.scheduled_datetime": date_bounds},
                        # Legacy compatibility if older records used this field.
                        {"interview_details.scheduled_date": date_bounds},
                    ]
                },
            ]
        }

    # Search is scoped to the already-selected role + active Schedule tab.
    # For Scheduled Interviews it also composes with the optional date range.
    # Apply search before counting/pagination so it covers the full eligible set,
    # not just the currently loaded page.
    search = str(search or "").strip()
    if search:
        escaped = re.escape(search)
        query = {
            "$and": [
                query,
                {
                    "$or": [
                        {"name": {"$regex": escaped, "$options": "i"}},
                        {"candidate_id": {"$regex": escaped, "$options": "i"}},
                    ]
                },
            ]
        }

    # Tab badge counts remain the full unsearched role/tab totals. 'total' is
    # the filtered total used by pagination for search/date-filter results.
    total = candidates_collection.count_documents(query)
    total_pages = (total + page_size - 1) // page_size if total else 0
    skip = (page - 1) * page_size

    projection = {
        "_id": 0,
        "candidate_id": 1,
        "name": 1,
        "email": 1,
        "applied_role": 1,
        "applied_role_id": 1,
        "file_name": 1,
        "ats_score": 1,
        "manual_override": 1,
        "candidate_selected": 1,
        "candidate_rejected": 1,
        "status": 1,
        "interview_details": 1,
        "interviews": 1,
    }

    items = list(
        candidates_collection
        .find(query, projection)
        .sort("_id", 1)
        .skip(skip)
        .limit(page_size)
    )

    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": total_pages,
        "counts": counts,
    }


def _interviewer_assignment_query(interviewer_email):
    """
    Mirror get_candidates_for_interviewer() eligibility without loading candidates.

    Eligible means:
    - currently scheduled to this interviewer by email, OR
    - has a completed interview round recorded with this interviewer's user_id.
    """
    user = users_collection.find_one(
        {"email": interviewer_email},
        {"_id": 0, "user_id": 1},
    )
    interviewer_id = user.get("user_id") if user else None

    conditions = [
        {
            "status": "Scheduled",
            "interview_details.interviewer_email": interviewer_email,
        }
    ]

    if interviewer_id:
        conditions.append(
            {"interviews": {"$elemMatch": {"interviewer_id": interviewer_id}}}
        )
    else:
        # Preserve the legacy fallback from get_candidates_for_interviewer().
        conditions.append(
            {"interview_details.interviewer_email": interviewer_email}
        )

    return {"$or": conditions}


def get_fitment_roles_for_interviewer(interviewer_email):
    """
    Return only the distinct roles represented in this interviewer's assigned set.

    This replaces downloading every assigned candidate merely to build the role
    dropdown on Interviewer -> Fitment.
    """
    assignment_query = _interviewer_assignment_query(interviewer_email)

    pipeline = [
        {
            "$match": {
                "$and": [
                    assignment_query,
                    {"applied_role_id": {"$exists": True, "$ne": None}},
                    {"applied_role": {"$exists": True, "$ne": ""}},
                ]
            }
        },
        {
            "$group": {
                "_id": {"$toString": "$applied_role_id"},
                "role": {"$first": "$applied_role"},
            }
        },
        {"$sort": {"role": 1, "_id": 1}},
    ]

    return [
        {"role_id": str(row["_id"]), "role": row.get("role", "")}
        for row in candidates_collection.aggregate(pipeline)
    ]


def _interviewer_completed_query():
    """
    MongoDB equivalent of FitmentScorer.js isCompleted(candidate).

    JS behavior:
    - interview_completed === true  -> completed
    - interview_completed === false -> pending
    - otherwise, completed only when interviews has at least one entry and
      status is not Scheduled.
    """
    return {
        "$or": [
            {"interview_completed": True},
            {
                "$and": [
                    {"interview_completed": {"$nin": [True, False]}},
                    {"interviews.0": {"$exists": True}},
                    {"status": {"$ne": "Scheduled"}},
                ]
            },
        ]
    }


def _interviewer_fitment_tab_query(interviewer_email, role_id, tab):
    base = {
        "$and": [
            _interviewer_assignment_query(interviewer_email),
            {
                "applied_role_id": {
                    "$in": _candidate_role_variants(role_id)
                }
            },
        ]
    }

    completed_query = _interviewer_completed_query()

    if tab == "completed":
        return {
            "$and": [
                base,
                completed_query,
            ]
        }

    if tab == "pending":
        return {
            "$and": [
                base,
                {"$nor": [completed_query]},
            ]
        }

    raise ValueError(f"Unsupported Interviewer Fitment tab: {tab}")


def get_paginated_interviewer_fitment_candidates(
    interviewer_email,
    role_id,
    tab="pending",
    page=1,
    page_size=20,
    search="",
):
    """
    Return one server-side page for Interviewer -> Fitment.

    - Assignment eligibility matches get_candidates_for_interviewer().
    - Pending/completed membership matches the current frontend isCompleted().
    - Search is applied before pagination across the full selected role + tab.
    - Tab badge counts remain unsearched full-role totals.
    - resume_text and resume_file are never returned.
    """
    page = max(int(page), 1)
    page_size = max(int(page_size), 1)

    counts = {
        "pending": candidates_collection.count_documents(
            _interviewer_fitment_tab_query(
                interviewer_email, role_id, "pending"
            )
        ),
        "completed": candidates_collection.count_documents(
            _interviewer_fitment_tab_query(
                interviewer_email, role_id, "completed"
            )
        ),
    }

    query = _interviewer_fitment_tab_query(
        interviewer_email,
        role_id,
        tab,
    )

    search = str(search or "").strip()
    if search:
        escaped = re.escape(search)
        query = {
            "$and": [
                query,
                {
                    "$or": [
                        {"name": {"$regex": escaped, "$options": "i"}},
                        {"candidate_id": {"$regex": escaped, "$options": "i"}},
                    ]
                },
            ]
        }

    total = candidates_collection.count_documents(query)
    total_pages = (total + page_size - 1) // page_size if total else 0
    skip = (page - 1) * page_size

    projection = {
        "_id": 0,
        "candidate_id": 1,
        "name": 1,
        "applied_role": 1,
        "applied_role_id": 1,
        "file_name": 1,
        "hr_id": 1,
        "status": 1,
        "interview_completed": 1,
        "interview_details": 1,
        "last_interview_info": 1,
        "interviews.round": 1,
        "interviews.datetime": 1,
        "interviews.scheduled_datetime": 1,
        "interviews.scheduled_by_hr_name": 1,
        "results.fitment_score": 1,
        "results.scoring_method": 1,
        "results.fitment_jd_stale": 1,
    }

    items = list(
        candidates_collection
        .find(query, projection)
        .sort("_id", 1)
        .skip(skip)
        .limit(page_size)
    )

    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": total_pages,
        "counts": counts,
    }



def get_interview_roles_for_interviewer(interviewer_email):
    """
    Lightweight distinct-role list for Interviewer -> Interview.

    Uses the same assignment universe as the legacy interviewer candidate list:
    currently scheduled candidates plus candidates this interviewer has already
    interviewed.
    """
    return get_fitment_roles_for_interviewer(interviewer_email)


def _interviewer_pending_interview_query(interviewer_email, role_id):
    """
    Exact MongoDB equivalent of the current InterviewPage.js pending rule:

    - status == "Scheduled"
    - scheduled specifically for this interviewer email
    - the scheduled round does not already exist in interviews[]
    """
    role_filter = {
        "applied_role_id": {"$in": _candidate_role_variants(role_id)}
    }

    scheduled_round_expr = {
        "$ifNull": [
            "$interview_details.scheduled_round",
            {
                "$add": [
                    {"$size": {"$ifNull": ["$interviews", []]}},
                    1,
                ]
            },
        ]
    }

    interview_rounds_expr = {
        "$map": {
            "input": {"$ifNull": ["$interviews", []]},
            "as": "iv",
            "in": "$$iv.round",
        }
    }

    return {
        **role_filter,
        "status": "Scheduled",
        "interview_details.interviewer_email": interviewer_email,
        "$expr": {
            "$not": [
                {
                    "$in": [
                        scheduled_round_expr,
                        interview_rounds_expr,
                    ]
                }
            ]
        },
    }


def _interviewer_completed_interview_query(interviewer_email, role_id):
    """
    Exact MongoDB equivalent of the current InterviewPage.js completed rule:

    Completed means this interviewer has at least one entry in interviews[].
    It intentionally does not depend on status or feedback_given.
    """
    user = users_collection.find_one(
        {"email": interviewer_email},
        {"_id": 0, "user_id": 1},
    )
    interviewer_id = user.get("user_id") if user else None

    if not interviewer_id:
        # No saved interviewer identity means no completed rows can be attributed
        # safely to this interviewer.
        return {
            "applied_role_id": {"$in": _candidate_role_variants(role_id)},
            "_id": {"$exists": False},
        }

    return {
        "applied_role_id": {"$in": _candidate_role_variants(role_id)},
        "interviews": {
            "$elemMatch": {
                "interviewer_id": interviewer_id,
            }
        },
    }


def _interviewer_interview_tab_query(interviewer_email, role_id, tab):
    if tab == "pending":
        return _interviewer_pending_interview_query(interviewer_email, role_id)
    if tab == "completed":
        return _interviewer_completed_interview_query(interviewer_email, role_id)
    raise ValueError(f"Unsupported Interviewer Interview tab: {tab}")


def get_paginated_interviewer_interview_candidates(
    interviewer_email,
    role_id,
    tab="pending",
    page=1,
    page_size=20,
    search="",
    from_date="",
    to_date="",
):
    """
    Return one server-side page for Interviewer -> Interview.

    Preserves the current page's exact tab membership rules:
    - Pending: scheduled to this interviewer and scheduled round not yet submitted.
    - Completed: this interviewer has at least one completed round in interviews[].

    Search is applied before pagination across the full selected role + active tab.
    For Pending only, from_date / to_date filter interview_details.scheduled_datetime
    before pagination. The date filter is read-only and does not modify documents.
    Tab badge counts remain the full unsearched/unfiltered selected-role counts.
    """
    page = max(int(page), 1)
    page_size = max(int(page_size), 1)

    counts = {
        "pending": candidates_collection.count_documents(
            _interviewer_interview_tab_query(
                interviewer_email, role_id, "pending"
            )
        ),
        "completed": candidates_collection.count_documents(
            _interviewer_interview_tab_query(
                interviewer_email, role_id, "completed"
            )
        ),
    }

    query = _interviewer_interview_tab_query(
        interviewer_email,
        role_id,
        tab,
    )

    # Pending Interview date-range filter.
    #
    # scheduled_datetime is currently stored by /schedule-interview/ from an
    # HTML datetime-local value (ISO-like string: YYYY-MM-DDTHH:MM). ISO date
    # strings sort chronologically, so string range comparison is sufficient
    # and keeps this operation read-only.
    from_date = str(from_date or "").strip()
    to_date = str(to_date or "").strip()

    if tab == "pending" and (from_date or to_date):
        date_bounds = {}
        if from_date:
            date_bounds["$gte"] = from_date

        if to_date:
            # Inclusive "To date": every timestamp beginning with YYYY-MM-DD
            # sorts below YYYY-MM-DD followed by a high Unicode suffix.
            date_bounds["$lte"] = f"{to_date}\uffff"

        query = {
            "$and": [
                query,
                {
                    "$or": [
                        {"interview_details.scheduled_datetime": date_bounds},
                        # Legacy compatibility if an older record used
                        # scheduled_date instead of scheduled_datetime.
                        {"interview_details.scheduled_date": date_bounds},
                    ]
                },
            ]
        }

    search = str(search or "").strip()
    if search:
        escaped = re.escape(search)
        query = {
            "$and": [
                query,
                {
                    "$or": [
                        {"name": {"$regex": escaped, "$options": "i"}},
                        {"candidate_id": {"$regex": escaped, "$options": "i"}},
                    ]
                },
            ]
        }

    total = candidates_collection.count_documents(query)
    total_pages = (total + page_size - 1) // page_size if total else 0
    skip = (page - 1) * page_size

    # InterviewPage needs the full interviews array because its edit action
    # replaces that array after modifying one round. Large resume fields are
    # deliberately excluded.
    projection = {
        "_id": 0,
        "candidate_id": 1,
        "name": 1,
        "applied_role": 1,
        "applied_role_id": 1,
        "file_name": 1,
        "hr_id": 1,
        "status": 1,
        "interview_details": 1,
        "last_interview_info": 1,
        "interviews": 1,
        "interviewer_notes": 1,
    }

    items = list(
        candidates_collection
        .find(query, projection)
        .sort("_id", 1)
        .skip(skip)
        .limit(page_size)
    )

    return {
        "items": items,
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": total_pages,
        "counts": counts,
    }


def get_candidates_for_interviewer(interviewer_email):
    """
    Return ALL candidates relevant to this interviewer:
    - Currently scheduled for them (pending round), OR
    - Have a completed interview round conducted by them (by interviewer_id lookup)
    This ensures candidates remain visible in the Completed section after feedback
    clears the status/interview_details fields.
    """
    # First resolve interviewer_email → interviewer_id (user_id in users collection)
    user = users_collection.find_one({"email": interviewer_email}, {"user_id": 1})
    interviewer_id = user.get("user_id") if user else None

    query_conditions = [
        # Scheduled (pending feedback) — matched by email in interview_details
        {
            "status": "Scheduled",
            "interview_details.interviewer_email": interviewer_email
        }
    ]

    if interviewer_id:
        # Completed rounds — matched by interviewer_id inside interviews array
        query_conditions.append(
            {"interviews": {"$elemMatch": {"interviewer_id": interviewer_id}}}
        )
    else:
        # Fallback: match by email stored in interview_details even after status cleared
        query_conditions.append(
            {"interview_details.interviewer_email": interviewer_email}
        )

    return list(candidates_collection.find(
        {"$or": query_conditions},
        {"_id": 0, "resume_file": 0}
    ))

def update_candidate(candidate_id, update_data):
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": update_data}
    )
    return result.modified_count

def delete_candidate(candidate_id):
    result = candidates_collection.delete_one({"candidate_id": candidate_id})
    return result.deleted_count

def add_interview_to_candidate(candidate_id, interview_data):
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$push": {"interviews": interview_data}}
    )
    return result.modified_count


def update_single_interview_feedback(
    candidate_id,
    round_num,
    interviewer_id,
    ratings,
    comments,
    interview_datetime,
):
    """
    Atomically update ONE existing interview round.

    This deliberately does not replace the complete interviews[] array. Replacing
    the whole array from a frontend snapshot can erase rounds added by another
    interviewer after that snapshot was loaded.
    """
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {
            "$set": {
                "interviews.$[target].ratings": ratings,
                "interviews.$[target].comments": comments,
                "interviews.$[target].datetime": interview_datetime,
            },
            # Any stored aggregate was calculated from the old ratings/comments.
            # Force the next aggregate request to rebuild it from current rounds.
            "$unset": {
                "interview_aggregate": "",
            },
        },
        array_filters=[
            {
                "target.round": round_num,
                "target.interviewer_id": interviewer_id,
            }
        ],
    )
    return {
        "matched_count": result.matched_count,
        "modified_count": result.modified_count,
    }


def get_candidate_interviews(candidate_id):
    return candidates_collection.find_one(
        {"candidate_id": candidate_id},
        {"_id": 0, "interviews": 1, "interview_aggregate": 1}
    )

# ── INTERVIEWERS ───────────────────────────────────────────────────────────────

def store_interviewer(interviewer_id, name, email, department, joined_on):
    try:
        result = interviewers_collection.insert_one({
            "interviewer_id": interviewer_id,
            "name": name,
            "email": email,
            "department": department,
            "joined_on": joined_on,
            "interviews_taken": []
        })
        return str(result.inserted_id)
    except DuplicateKeyError:
        return None

def get_all_interviewers():
    return list(interviewers_collection.find({}, {"_id": 0}))

def add_interview_to_interviewer(interviewer_id, log_data):
    result = interviewers_collection.update_one(
        {"interviewer_id": interviewer_id},
        {"$push": {"interviews_taken": log_data}}
    )
    return result.modified_count

# ── USERS ──────────────────────────────────────────────────────────────────────

def add_user(user_id, name, email, hashed_password, role, department):
    try:
        result = users_collection.insert_one({
            "user_id": user_id,
            "name": name,
            "email": email,
            "password_hash": hashed_password,
            "role": role,
            "department": department
        })
        if role == "Interviewer":
            from datetime import datetime
            interviewers_collection.insert_one({
                "interviewer_id": user_id,
                "name": name,
                "email": email,
                "department": department,
                "joined_on": datetime.now(),
                "interviews_taken": []
            })
        return str(result.inserted_id)
    except DuplicateKeyError:
        return None