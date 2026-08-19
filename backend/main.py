import json
import re
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, UploadFile, Form, File, HTTPException, Body, Query, BackgroundTasks

from fastapi.middleware.cors import CORSMiddleware


from services.mongo_service import (
    store_job_description,
    store_candidate,
    find_candidate_resume_duplicate,
    calculate_resume_text_hash,
    update_candidate,
    update_role,
    delete_role,
    delete_candidate,
    get_all_roles,
    get_paginated_roles,
    find_role_creation_conflicts,
    get_all_candidates,
    get_paginated_fitment_candidates,
    get_paginated_view_candidates,
    search_paginated_hr_candidates,
    locate_view_candidate,
    get_paginated_hr_schedule_candidates,
    get_fitment_roles_for_interviewer,
    get_paginated_interviewer_fitment_candidates,
    get_interview_roles_for_interviewer,
    get_paginated_interviewer_interview_candidates,
    get_candidates_for_interviewer,
    store_interviewer,
    get_all_interviewers,
    add_interview_to_candidate,
    update_single_interview_feedback,
    add_interview_to_interviewer,
    get_candidate_interviews,
    candidates_collection,
    users_collection,
    close_role, get_all_closed_roles,
    db
)

from services.qdrant_service import (
    store_jd_embedding,
    store_resume_embeddings,
    delete_resume_vector,
    delete_jd_vector
)

from services.jd_parser import extract_text_from_pdf, extract_text_from_docx, parse_resume_fields

from services.resume_utils import (
    extract_text_from_resume,
    extract_text_from_resume_with_diagnostics,
    generate_numeric_id,
    extract_skills_with_llm,
    extract_all_contact_metadata_from_context
)

from services.fitment_service import (
    CandidateNotFoundError,
    ConfigurationError,
    FitmentBusyError,
    FitmentCooldownError,
    FitmentJDUnavailableError,
    LLMVerificationError,
    RoleNotFoundError,
    SCORING_METHOD,
    is_current_fitment_result,
    score_fitment_logic,
)

from services.ats_service import ATS_METHOD, calculate_ats_details, calculate_ats_score
from services.skill_normalizer import clean_extracted_text

from services.ollama_utils import (
    build_aggregator_prompt,
    call_fitment_llm
)

from services.auth_utils import verify_password


from fastapi.responses import StreamingResponse
from bson import ObjectId
import io


app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Thread-Id"]
)

# ═══════════════════════════════════════════════════════════════════════════════
# ROLES
# ═══════════════════════════════════════════════════════════════════════════════

def _next_role_id() -> str:
    """
    Compute the next auto-increment role_id by scanning ALL existing roles
    (across every HR account) and returning max(numeric role_ids) + 1.
    Returns a string so the existing schema (role_id as str) stays unchanged.
    Existing roles with non-numeric IDs are ignored — the increment is based
    only on roles whose IDs parse as integers.
    """
    max_id = 0
    for doc in db["roles"].find({}, {"role_id": 1, "_id": 0}):
        rid = doc.get("role_id")
        try:
            n = int(rid)
            if n > max_id:
                max_id = n
        except (TypeError, ValueError):
            continue  # skip legacy / non-numeric IDs
    return str(max_id + 1)


def _role_id_variants(role_id):
    variants = [role_id, str(role_id)]
    try:
        variants.append(int(role_id))
    except (TypeError, ValueError):
        pass
    return list(dict.fromkeys(variants))


def _enforce_new_role_duplicate_rules(
    role_name: str,
    jd_text: str,
    *,
    allow_similar: bool = False,
):
    """
    Enforce new-role creation rules globally across open + closed roles.

    Priority matters:
    exact name -> exact JD -> similar-name confirmation.
    """
    conflicts = find_role_creation_conflicts(role_name, jd_text)

    exact_name = conflicts.get("exact_name_matches") or []
    if exact_name:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "ROLE_NAME_DUPLICATE",
                "message": "A role with this name already exists.",
                "matching_roles": exact_name,
            },
        )

    exact_jd = conflicts.get("exact_jd_matches") or []
    if exact_jd:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "ROLE_JD_DUPLICATE",
                "message": "This exact Job Description is already used by another role.",
                "matching_roles": exact_jd,
            },
        )

    similar = conflicts.get("similar_name_matches") or []
    if similar and not allow_similar:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "SIMILAR_ROLE_CONFIRMATION_REQUIRED",
                "message": (
                    "One or more similarly named roles already exist, but their "
                    "Job Descriptions are different."
                ),
                "matching_roles": similar,
            },
        )

    return conflicts


def _resolve_candidate_role(applied_role: str, applied_role_id: Optional[str] = None):
    """
    Resolve candidate role globally.

    New frontend requests send the globally unique applied_role_id. The role-name
    path is retained only as a backwards-compatible fallback for older clients.
    """
    if applied_role_id not in (None, ""):
        role_doc = db["roles"].find_one(
            {"role_id": {"$in": _role_id_variants(applied_role_id)}},
            {"_id": 0, "role_id": 1, "role": 1, "job_description": 1},
        )
        if not role_doc:
            raise HTTPException(
                status_code=404,
                detail=f"Role ID '{applied_role_id}' not found.",
            )
        return role_doc

    matches = list(
        db["roles"].find(
            {"role": applied_role},
            {"_id": 0, "role_id": 1, "role": 1, "job_description": 1},
        ).limit(2)
    )
    if not matches:
        raise HTTPException(status_code=404, detail=f"Role '{applied_role}' not found.")
    if len(matches) > 1:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Multiple roles are named '{applied_role}'. "
                "Please select the role by its unique role ID."
            ),
        )
    return matches[0]


@app.post("/add-role/", status_code=201)
async def add_role(
    role: str = Form(...),
    positions: int = Form(...),
    hr_id: Optional[str] = Form(None),
    jd_text: Optional[str] = Form(None),
    jd_file: Optional[UploadFile] = Form(None),
    allow_similar: bool = Form(False),
):
    """
    Create a role from the HR-authored JD only.

    Creation duplicate policy:
    - exact normalized role name: blocked;
    - exact normalized JD hash anywhere: blocked;
    - similar lexical role name with a different JD: requires allow_similar=True.
    """
    role = str(role or "").strip()
    if not role:
        raise HTTPException(status_code=422, detail="Role name cannot be empty.")

    if not jd_text and (jd_file is None or jd_file.filename == ""):
        raise HTTPException(
            status_code=422,
            detail="Please provide either JD text or upload a JD file.",
        )

    # Parse an uploaded JD once before duplicate checking / role-ID retries.
    if jd_file and jd_file.filename:
        file_content = await jd_file.read()
        lower_name = jd_file.filename.lower()
        if lower_name.endswith(".pdf"):
            jd_text = extract_text_from_pdf(file_content)
        elif lower_name.endswith(".docx"):
            jd_text = extract_text_from_docx(file_content)
        else:
            raise HTTPException(
                status_code=400,
                detail="Only PDF and DOCX files are supported.",
            )

    jd_text = str(jd_text or "")
    conflicts = find_role_creation_conflicts(role, jd_text)
    if not conflicts.get("jd_hash"):
        raise HTTPException(
            status_code=422,
            detail="Job Description cannot be empty.",
        )

    # First server-side check. The frontend converts these structured conflict
    # responses into proper acknowledgement/confirmation dialogs.
    _enforce_new_role_duplicate_rules(
        role,
        jd_text,
        allow_similar=allow_similar,
    )

    for attempt in range(5):
        # Re-check immediately before insertion so another HR creating a role
        # during this request is less likely to slip past the application check.
        if attempt > 0:
            _enforce_new_role_duplicate_rules(
                role,
                jd_text,
                allow_similar=allow_similar,
            )

        role_id = _next_role_id()
        try:
            role_id_int = int(role_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=500,
                detail="Generated role_id is not numeric — data corruption.",
            ) from exc

        filename = f"{role.replace(' ', '_')}_{role_id}_jd"

        mongo_status = store_job_description(
            role_id,
            role,
            positions,
            jd_text,
            filename,
            hr_id=hr_id,
        )
        if mongo_status is not None:
            break
    else:
        raise HTTPException(
            status_code=500,
            detail="Failed to allocate a unique role_id after several attempts. Please try again.",
        )

    db["roles"].update_one(
        {"role_id": role_id},
        {"$set": {"last_edited_at": datetime.now()}},
    )

    qdrant_status = store_jd_embedding(role_id_int, jd_text)
    return {
        "role_id": role_id,
        "stored_as_filename": f"{filename}.ext",
        "mongo_status": mongo_status,
        "qdrant_status": qdrant_status,
    }

@app.get("/get-roles/")
async def get_roles():
    """
    Return all roles globally to HR-facing screens.
    Each role is augmented with hired_count and vacancies_left computed live.
    """
    roles = get_all_roles()
    if not roles:
        return roles

    role_id_strs = [str(r.get("role_id")) for r in roles if r.get("role_id") is not None]

    hired_by_role = {}
    if role_id_strs:
        pipeline = [
            {"$match": {"candidate_selected": True}},
            {"$group": {"_id": "$applied_role_id", "count": {"$sum": 1}}},
        ]
        for row in candidates_collection.aggregate(pipeline):
            hired_by_role[str(row["_id"])] = row["count"]

    for r in roles:
        rid = str(r.get("role_id"))
        hired = hired_by_role.get(rid, 0)
        positions = r.get("positions", 0) or 0
        r["hired_count"] = hired
        r["vacancies_left"] = max(positions - hired, 0)

    return roles

@app.get("/hr/roles/")
async def get_hr_roles_paginated(
    tab: str = Query("open"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """
    Server-side pagination for HR -> Roles.

    Open and closed positions are paginated independently. The existing
    /get-roles/ endpoint remains unchanged for other screens.
    """
    if tab not in {"open", "closed"}:
        raise HTTPException(status_code=422, detail="tab must be either open or closed")

    result = get_paginated_roles(
        status=tab,
        page=page,
        page_size=page_size,
    )

    # Closing, reopening, or deleting a role can remove the last item from the
    # current last page. Return the new last valid page automatically.
    if result["total_pages"] > 0 and page > result["total_pages"]:
        result = get_paginated_roles(
            status=tab,
            page=result["total_pages"],
            page_size=page_size,
        )

    role_items = result.get("items", [])
    role_ids = [str(r.get("role_id")) for r in role_items if r.get("role_id") is not None]

    # Preserve the live hired_count / vacancies_left behavior of /get-roles/,
    # but calculate it only for the roles on the requested page.
    hired_by_role = {}
    if role_ids:
        variants = list(role_ids)
        for rid in role_ids:
            try:
                variants.append(int(rid))
            except (TypeError, ValueError):
                pass

        pipeline = [
            {
                "$match": {
                    "candidate_selected": True,
                    "applied_role_id": {"$in": list(dict.fromkeys(variants))},
                }
            },
            {"$group": {"_id": "$applied_role_id", "count": {"$sum": 1}}},
        ]
        for row in candidates_collection.aggregate(pipeline):
            hired_by_role[str(row["_id"])] = row["count"]

    # Resolve role creator names in one users query for only the current page.
    # role.hr_id remains the stored provenance field; created_by_name is a
    # response-only convenience field for the Roles table.
    creator_ids = list({
        str(role.get("hr_id"))
        for role in role_items
        if role.get("hr_id") not in (None, "")
    })

    creator_names = {}
    if creator_ids:
        for user in users_collection.find(
            {"user_id": {"$in": creator_ids}},
            {"_id": 0, "user_id": 1, "name": 1},
        ):
            creator_names[str(user.get("user_id"))] = str(user.get("name") or "").strip()

    for role in role_items:
        rid = str(role.get("role_id"))
        hired = hired_by_role.get(rid, 0)
        positions = role.get("positions", 0) or 0
        role["hired_count"] = hired
        role["vacancies_left"] = max(positions - hired, 0)

        creator_id = str(role.get("hr_id") or "")
        role["created_by_name"] = creator_names.get(creator_id) or None

    return result

@app.put("/update-role/{role_id}")
async def update_role_api(role_id: str, update_data: dict = Body(...)):
    # fitment_jd is now an internal generated field. Ignore any client attempt
    # to write it directly.
    update_data = dict(update_data or {})
    update_data.pop("fitment_jd", None)

    variants = _role_id_variants(role_id)
    existing = db["roles"].find_one(
        {"role_id": {"$in": variants}},
        {"_id": 0, "role_id": 1, "role": 1, "job_description": 1},
    )
    if not existing:
        raise HTTPException(status_code=404, detail="Role not found.")

    jd_changed = (
        "job_description" in update_data
        and clean_extracted_text(str(update_data.get("job_description") or ""))
        != clean_extracted_text(str(existing.get("job_description") or ""))
    )

    update_data["last_edited_at"] = datetime.now()

    if jd_changed:
        result = db["roles"].update_one(
            {"role_id": {"$in": variants}},
            {
                "$set": update_data,
                "$unset": {"fitment_jd": ""},
            },
        )
        modified = result.modified_count

        # Keep old candidate fitment results for reference, but mark them as
        # stale so the frontend displays 72.5%* until each candidate is
        # manually re-scored against the regenerated fitment JD.
        candidates_collection.update_many(
            {
                "applied_role_id": {"$in": variants},
                "results.fitment_score": {"$exists": True},
            },
            {"$set": {"results.fitment_jd_stale": True}},
        )

        # Keep the existing pooled JD vector synchronized with the normal JD.
        try:
            store_jd_embedding(int(existing.get("role_id", role_id)), update_data["job_description"])
        except Exception as exc:
            print(f"⚠️ JD embedding refresh failed for role {role_id}: {exc}")
    else:
        modified = update_role(role_id, update_data)

    if modified:
        if "role" in update_data:
            candidates_collection.update_many(
                {"applied_role_id": {"$in": variants}},
                {"$set": {"applied_role": update_data["role"]}},
            )
        return {
            "message": f"Role {role_id} updated.",
            "job_description_changed": jd_changed,
            "fitment_scores_marked_stale": jd_changed,
        }
    raise HTTPException(status_code=404, detail="Role not found or no change applied.")

@app.delete("/delete-role/{role_id}")
async def delete_role_api(role_id: str):
    scheduled_count = candidates_collection.count_documents({
        "applied_role_id": role_id,
        "status": "Scheduled"
    })
    if scheduled_count > 0:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete — {scheduled_count} candidate(s) have a scheduled interview for this role. "
                   f"Cancel those interviews first."
        )

    interviewed_count = candidates_collection.count_documents({
        "applied_role_id": role_id,
        "interviews.0": {"$exists": True}
    })
    if interviewed_count > 0:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete — {interviewed_count} candidate(s) have already completed interview round(s) for this role. "
                   f"Candidate interview history would be lost."
        )

    verdict_count = candidates_collection.count_documents({
        "applied_role_id": role_id,
        "$or": [
            {"candidate_selected": True},
            {"candidate_rejected": True}
        ]
    })
    if verdict_count > 0:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot delete — {verdict_count} candidate(s) have already received a verdict (selected/rejected) for this role."
        )

    deleted = delete_role(role_id)
    if deleted:
        delete_jd_vector(int(role_id))
        return {"message": f"Role {role_id} deleted."}
    else:
        raise HTTPException(status_code=404, detail="Role not found.")

@app.post("/close-role/{role_id}")
async def close_role_api(role_id: str):
    success = close_role(role_id)
    if success:
        return {"message": f"Role {role_id} successfully closed."}
    else:
        raise HTTPException(status_code=400, detail="Role not found or already closed.")

@app.get("/roles-closed/")
async def get_roles_closed():
    return get_all_closed_roles()


def _raise_candidate_resume_duplicate(existing_candidate):
    """Return one stable structured 409 payload for Add Candidate."""
    raise HTTPException(
        status_code=409,
        detail={
            "code": "CANDIDATE_RESUME_DUPLICATE",
            "message": "Candidate already exists.",
            "candidate": existing_candidate,
        },
    )


# ═══════════════════════════════════════════════════════════════════════════════
# CANDIDATES
# ═══════════════════════════════════════════════════════════════════════════════


@app.post("/find-role-matches/", status_code=200)
async def find_role_matches(
    resume_file: UploadFile = File(...),
):
    """
    Read-only helper for HR -> Add Candidate.

    - Extract the uploaded resume temporarily.
    - Score it against every currently OPEN role using the existing ATS scorer.
    - Return the top 5 roles by ATS score.
    - Do not create/update candidates, generate IDs, write hashes, embed vectors,
      run fitment, or call an LLM.
    """
    if not resume_file.filename.lower().endswith((".pdf", ".docx")):
        raise HTTPException(
            status_code=400,
            detail="Only PDF and DOCX files are supported.",
        )

    file_bytes = await resume_file.read()

    try:
        resume_text, _, _ = extract_text_from_resume_with_diagnostics(
            file_bytes,
            resume_file.filename,
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if not str(resume_text or "").strip():
        raise HTTPException(
            status_code=422,
            detail="No usable text could be extracted from the resume.",
        )

    open_roles = list(
        db["roles"].find(
            {
                "status": {
                    "$regex": r"^\s*open\s*$",
                    "$options": "i",
                }
            },
            {
                "_id": 0,
                "role_id": 1,
                "role": 1,
                "job_description": 1,
            },
        )
    )

    matches = []
    for role_doc in open_roles:
        jd_text = str(role_doc.get("job_description") or "")
        ats_score = calculate_ats_score(resume_text, jd_text)

        matches.append(
            {
                "role_id": str(role_doc.get("role_id") or ""),
                "role": str(role_doc.get("role") or ""),
                "ats_score": round(float(ats_score), 2),
            }
        )

    # Highest ATS first. The secondary keys make ties deterministic.
    matches.sort(
        key=lambda item: (
            -float(item.get("ats_score") or 0),
            str(item.get("role") or "").casefold(),
            str(item.get("role_id") or ""),
        )
    )

    return {
        "roles_checked": len(open_roles),
        "matches": matches[:5],
        "ats_method": ATS_METHOD,
    }


@app.post("/parse-resume/", status_code=200)
async def parse_resume_endpoint(
    applied_role: str = Form(...),
    resume_file: UploadFile = File(...),
    applied_role_id: Optional[str] = Form(None),
):
    """Extract fields and deterministic ATS without saving a candidate."""
    if not resume_file.filename.lower().endswith((".pdf", ".docx")):
        raise HTTPException(status_code=400, detail="Only PDF and DOCX files are supported.")

    file_bytes = await resume_file.read()
    role_doc = _resolve_candidate_role(applied_role, applied_role_id)
    applied_role_id = role_doc.get("role_id")
    applied_role = str(role_doc.get("role") or applied_role)

    try:
        resume_text, extraction_diagnostics, _ = extract_text_from_resume_with_diagnostics(
            file_bytes, resume_file.filename
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    parsed = parse_resume_fields(resume_text)
    job_description_for_ats = str(role_doc.get("job_description") or "")
    # ATS intentionally accepts arbitrary HR-authored JD formatting and never
    # depends on the LLM-generated fitment_jd.
    ats_details = calculate_ats_details(resume_text, job_description_for_ats)

    return {
        "applied_role_id": applied_role_id,
        "ats_score": ats_details["ats_score"],
        "ats_method": ATS_METHOD,
        "resume_extraction": extraction_diagnostics,
        "name": parsed.get("name", ""),
        "email": parsed.get("email", ""),
        "phone": parsed.get("phone", ""),
        "linkedin": parsed.get("linkedin", ""),
        "github": parsed.get("github", ""),
        "location": parsed.get("location", ""),
    }


@app.post("/add-candidate/", status_code=201)
async def add_candidate(
    background_tasks: BackgroundTasks,
    name: str = Form(...),
    applied_role: str = Form(...),
    resume_file: UploadFile = File(...),
    applied_role_id: Optional[str] = Form(None),
    hr_id: Optional[str] = Form(None),
    email: Optional[str] = Form(None),
    phone: Optional[str] = Form(None),
    linkedin: Optional[str] = Form(None),
    github: Optional[str] = Form(None),
    location: Optional[str] = Form(None),
):
    """
    Persist a candidate only when the extracted resume text is not an exact
    duplicate of an existing candidate.

    Candidate names are intentionally NOT part of duplicate detection.
    """
    del background_tasks

    if not resume_file.filename.lower().endswith((".pdf", ".docx")):
        raise HTTPException(status_code=400, detail="Only PDF and DOCX files are supported.")

    file_bytes = await resume_file.read()
    role_doc = _resolve_candidate_role(applied_role, applied_role_id)
    applied_role_id = role_doc.get("role_id")
    applied_role = str(role_doc.get("role") or applied_role)

    try:
        resume_text, extraction_diagnostics, _ = extract_text_from_resume_with_diagnostics(
            file_bytes, resume_file.filename
        )
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    resume_text_hash = calculate_resume_text_hash(resume_text)
    if not resume_text_hash:
        raise HTTPException(
            status_code=422,
            detail="No usable text could be extracted from the resume.",
        )

    # Duplicate check happens BEFORE candidate ID generation, ATS persistence,
    # Mongo insert, Qdrant embedding, or any other candidate write.
    existing_candidate = find_candidate_resume_duplicate(resume_text)
    if existing_candidate:
        _raise_candidate_resume_duplicate(existing_candidate)

    candidate_id_num = generate_numeric_id()
    candidate_id_str = f"CND-{candidate_id_num}"

    parsed = parse_resume_fields(resume_text)
    email = email or parsed.get("email", "")
    phone = phone or parsed.get("phone", "")
    linkedin = linkedin or parsed.get("linkedin", "")
    github = github or parsed.get("github", "")
    location = location or parsed.get("location", "")

    job_description_for_ats = str(role_doc.get("job_description") or "")
    # ATS intentionally accepts arbitrary HR-authored JD formatting and never
    # depends on the LLM-generated fitment_jd.
    ats_details = calculate_ats_details(resume_text, job_description_for_ats)
    ats_score = ats_details["ats_score"]

    ext = resume_file.filename.split(".")[-1]
    stored_file_name = (
        f"{name.replace(' ', '_')}_{applied_role.replace(' ', '_')}_{candidate_id_str}.{ext}"
    )

    mongo_status = store_candidate(
        candidate_id=candidate_id_str,
        name=name,
        applied_role=applied_role,
        applied_role_id=applied_role_id,
        resume_text=resume_text,
        file_bytes=file_bytes,
        stored_file_name=stored_file_name,
        email=email,
        github=github,
        location=location,
        phone=phone,
        timestamp=datetime.now(),
        hr_id=hr_id,
        ats_score=ats_score,
        ats_method=ATS_METHOD,
        resume_extraction=extraction_diagnostics,
    )

    if mongo_status is None:
        # The unique resume hash index also protects against two HRs submitting
        # the same resume concurrently. Re-resolve the duplicate so the loser
        # gets the same useful dialog payload instead of a generic DB error.
        concurrent_duplicate = find_candidate_resume_duplicate(resume_text)
        if concurrent_duplicate:
            _raise_candidate_resume_duplicate(concurrent_duplicate)

        raise HTTPException(
            status_code=409,
            detail=f"Candidate ID '{candidate_id_str}' already exists.",
        )

    if linkedin:
        candidates_collection.update_one(
            {"candidate_id": candidate_id_str},
            {"$set": {"linkedin": linkedin}},
        )

    import threading

    def _embed_in_background():
        try:
            store_resume_embeddings(candidate_id_str, resume_text, name, applied_role)
            print(f"✅ Background embedding done for {candidate_id_str}")
        except Exception as exc:
            print(f"⚠️ Background embedding failed for {candidate_id_str}: {exc}")

    threading.Thread(target=_embed_in_background, daemon=True).start()

    # UIHS 3: calculate the low-token fitment result immediately after the
    # candidate is safely persisted. Candidate creation is never rolled back if
    # Groq/Qdrant fitment has a temporary problem; the HR can still Re-score.
    fitment_status = "failed"
    fitment_score = None
    fitment_message = None
    try:
        fitment_result = score_fitment_logic(candidate_id_str, force_rescore=True)
        if fitment_result is not None:
            fitment_status = "scored"
            fitment_score = fitment_result.get("fitment_score")
        else:
            fitment_message = "Candidate was saved, but automatic fitment returned no result."
    except FitmentCooldownError as exc:
        fitment_status = "deferred"
        fitment_message = (
            "Candidate was saved. Automatic fitment hit a temporary provider limit; "
            f"Re-score later (provider retry estimate: {int(exc.retry_after_seconds)}s)."
        )
        print(f"⚠️ Automatic fitment deferred for {candidate_id_str}: {exc}")
    except (
        CandidateNotFoundError,
        RoleNotFoundError,
        FitmentJDUnavailableError,
        FitmentBusyError,
        ConfigurationError,
        LLMVerificationError,
        ValueError,
        RuntimeError,
    ) as exc:
        fitment_message = (
            "Candidate was saved, but automatic fitment could not be completed. "
            "Use Re-score from the Fitment page."
        )
        print(f"⚠️ Automatic fitment failed for {candidate_id_str}: {exc}")

    return {
        "candidate_id": candidate_id_str,
        "stored_as": stored_file_name,
        "applied_role_id": applied_role_id,
        "ats_score": ats_score,
        "ats_method": ATS_METHOD,
        "fitment_status": fitment_status,
        "fitment_score": fitment_score,
        "fitment_message": fitment_message,
        "mongo_status": mongo_status,
        "qdrant_status": "queued",
    }

@app.get("/get-candidates/")
async def get_candidates():
    return get_all_candidates()

@app.get("/hr/fitment-candidates/")
async def get_hr_fitment_candidates(
    role_id: str = Query(...),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str = Query(""),
):
    """
    Pilot server-side pagination endpoint for HR -> Fitment only.

    The existing /get-candidates/ endpoint is intentionally unchanged so other
    candidate screens keep their current behavior while this pilot is tested.
    """
    result = get_paginated_fitment_candidates(
        hr_id=None,
        role_id=role_id,
        page=page,
        page_size=page_size,
        search=search,
    )

    # If data changed between requests and the requested page is now beyond the
    # last page, return the last valid page instead of an empty impossible page.
    if result["total_pages"] > 0 and page > result["total_pages"]:
        result = get_paginated_fitment_candidates(
            hr_id=None,
            role_id=role_id,
            page=result["total_pages"],
            page_size=page_size,
            search=search,
        )

    return result

@app.get("/hr/view-candidates/")
async def get_hr_view_candidates(
    role_id: str = Query(...),
    tab: str = Query("pending"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """
    Server-side pagination for HR -> View Candidates.

    Each sub-tab has its own page number in the frontend. This endpoint returns
    one tab page plus counts for all tabs.
    """
    if tab not in {"pending", "rejected", "completed"}:
        raise HTTPException(
            status_code=422,
            detail="tab must be one of: pending, rejected, completed",
        )

    result = get_paginated_view_candidates(
        hr_id=None,
        role_id=role_id,
        tab=tab,
        page=page,
        page_size=page_size,
    )

    # A delete or move-between-tabs action can remove the last row of the last
    # page. Return the new last valid page automatically.
    if result["total_pages"] > 0 and page > result["total_pages"]:
        result = get_paginated_view_candidates(
            hr_id=None,
            role_id=role_id,
            tab=tab,
            page=result["total_pages"],
            page_size=page_size,
        )

    # Pending Interviews shows the HR who originally added each candidate.
    # candidate.hr_id remains provenance metadata only; HR visibility stays global.
    # Resolve all names for the current page in one batched users query.
    if tab == "pending":
        candidate_items = result.get("items", [])
        added_by_ids = list({
            str(candidate.get("hr_id"))
            for candidate in candidate_items
            if candidate.get("hr_id") not in (None, "")
        })

        added_by_names = {}
        if added_by_ids:
            for user in users_collection.find(
                {"user_id": {"$in": added_by_ids}, "role": "HR"},
                {"_id": 0, "user_id": 1, "name": 1},
            ):
                added_by_names[str(user.get("user_id"))] = str(
                    user.get("name") or ""
                ).strip()

        for candidate in candidate_items:
            added_by_id = str(candidate.get("hr_id") or "")
            candidate["added_by_name"] = added_by_names.get(added_by_id) or None

    return result


@app.get("/hr/view-candidates/search/")
async def search_hr_view_candidates(
    search: str = Query(..., min_length=1),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """Server-side global search for the View Candidates search panel."""
    result = search_paginated_hr_candidates(
        hr_id=None,
        search=search,
        page=page,
        page_size=page_size,
    )

    if result["total_pages"] > 0 and page > result["total_pages"]:
        result = search_paginated_hr_candidates(
            hr_id=None,
            search=search,
            page=result["total_pages"],
            page_size=page_size,
        )

    return result



@app.get("/hr/view-candidates/locate/{candidate_id}")
async def locate_hr_view_candidate(
    candidate_id: str,
    page_size: int = Query(20, ge=1, le=100),
):
    """
    Return the candidate's current role, View Candidates sub-tab and exact page.

    This is read-only navigation metadata. The underlying tab membership logic
    is reused from mongo_service rather than reimplemented here.
    """
    location = locate_view_candidate(candidate_id, page_size=page_size)
    if not location:
        raise HTTPException(
            status_code=404,
            detail=f"Candidate '{candidate_id}' could not be located in View Candidates.",
        )
    return location


@app.put("/update-candidate/{candidate_id}")
async def update_candidate_api(candidate_id: str, update_data: dict = Body(...)):
    update_data = dict(update_data or {})

    # Completed-interview feedback must never replace the whole interviews[]
    # array from a browser snapshot. That can erase rounds added concurrently
    # by another interviewer. Use /update-interview-feedback/... instead.
    if "interviews" in update_data:
        raise HTTPException(
            status_code=400,
            detail=(
                "Direct replacement of interviews[] is not allowed. "
                "Use the dedicated interview-feedback update endpoint."
            ),
        )

    modified = update_candidate(candidate_id, update_data)
    if modified:
        return {"message": f"Candidate {candidate_id} updated."}
    else:
        raise HTTPException(status_code=404, detail="Candidate not found or no change applied.")

@app.post("/mark-offer-generated/{candidate_id}", status_code=200)
async def mark_offer_generated(candidate_id: str, body: dict = Body({})):
    """Mark offer as generated and save the offer form details for later preview/edit."""
    offer_details = body.get("offer_details", {})
    update_payload = {"offer_generated": True}
    if offer_details:
        update_payload["offer_details"] = offer_details
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": update_payload}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    return {"message": f"Offer marked as generated for {candidate_id}."}

@app.post("/select-candidate/{candidate_id}", status_code=200)
async def select_candidate(candidate_id: str):
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": {"candidate_selected": True, "candidate_rejected": False}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    return {"message": f"Candidate {candidate_id} marked as selected."}

@app.post("/reject-candidate/{candidate_id}", status_code=200)
async def reject_candidate(candidate_id: str):
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": {"candidate_rejected": True, "candidate_selected": False}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    return {"message": f"Candidate {candidate_id} marked as rejected."}

@app.post("/undo-candidate-verdict/{candidate_id}", status_code=200)
async def undo_candidate_verdict(candidate_id: str):
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": {
            "candidate_selected":   False,
            "candidate_rejected":   False,
            "candidate_joined":     False,
            "candidate_not_joined": False,
        }}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    return {"message": f"Candidate {candidate_id} moved back to Pending."}


# ─── Post-offer status tracking ─────────────────────────────────────────────

@app.post("/mark-joined/{candidate_id}", status_code=200)
async def mark_joined(candidate_id: str):
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": {"candidate_joined": True, "candidate_not_joined": False}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    return {"message": f"Candidate {candidate_id} marked as joined."}


@app.post("/mark-not-joined/{candidate_id}", status_code=200)
async def mark_not_joined(candidate_id: str):
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": {"candidate_not_joined": True, "candidate_joined": False}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    return {"message": f"Candidate {candidate_id} marked as not joined."}


@app.post("/undo-joined-status/{candidate_id}", status_code=200)
async def undo_joined_status(candidate_id: str):
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": {"candidate_joined": False, "candidate_not_joined": False}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    return {"message": f"Candidate {candidate_id} moved back to Selected."}


# ─── ATS Manual Override ─────────────────────────────────────────────────────

@app.post("/override-ats-rejection/{candidate_id}", status_code=200)
async def override_ats_rejection(candidate_id: str):
    candidate = candidates_collection.find_one({"candidate_id": candidate_id})
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": {"manual_override": True}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    return {"message": f"Candidate {candidate_id} manually moved to Pending."}


@app.post("/revoke-ats-override/{candidate_id}", status_code=200)
async def revoke_ats_override(candidate_id: str):
    result = candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$unset": {"manual_override": ""}}
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    return {"message": f"Candidate {candidate_id} moved back to ATS-rejected."}


@app.delete("/delete-candidate/{candidate_id}")
async def delete_candidate_api(candidate_id: str):
    deleted = delete_candidate(candidate_id)
    if deleted:
        delete_resume_vector(candidate_id)
        return {"message": f"Candidate {candidate_id} deleted."}
    else:
        raise HTTPException(status_code=404, detail="Candidate not found.")

@app.get("/get-resume/{candidate_id}")
async def get_resume(candidate_id: str):
    candidate = candidates_collection.find_one({"candidate_id": candidate_id})
    if not candidate or "resume_file" not in candidate:
        raise HTTPException(status_code=404, detail="Resume not found")
    file_name = candidate.get("file_name", f"{candidate_id}.pdf")
    return StreamingResponse(
        io.BytesIO(candidate["resume_file"]),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{file_name}"'}
    )

# ═══════════════════════════════════════════════════════════════════════════════
# USERS
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/get-users/")
async def get_users():
    users = list(users_collection.find({}, {"_id": 0, "password_hash": 0}))
    return users

# ═══════════════════════════════════════════════════════════════════════════════
# SCHEDULE INTERVIEW
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/hr/schedule-candidates/")
async def get_hr_schedule_candidates_paginated(
    tab: str = Query("pending"),
    role_id: str = Query(""),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str = Query(""),
    from_date: str = Query(""),
    to_date: str = Query(""),
):
    """
    Server-side pagination for HR -> Schedule.

    Each of Pending / Scheduled / Selected / Rejected keeps its own page in
    React. role_id may be empty to preserve the existing "All Roles" filter.
    """
    if tab not in {"pending", "scheduled", "selected", "rejected"}:
        raise HTTPException(
            status_code=422,
            detail="tab must be one of: pending, scheduled, selected, rejected",
        )

    from_date = str(from_date or "").strip()
    to_date = str(to_date or "").strip()

    # The date filter is supported only for Scheduled Interviews.
    # Validate values without writing anything to MongoDB.
    for label, value in (("from_date", from_date), ("to_date", to_date)):
        if value:
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"{label} must use YYYY-MM-DD format",
                ) from exc

    if from_date and to_date and from_date > to_date:
        raise HTTPException(
            status_code=422,
            detail="from_date cannot be after to_date",
        )

    result = get_paginated_hr_schedule_candidates(
        hr_id=None,
        role_id=role_id,
        tab=tab,
        page=page,
        page_size=page_size,
        search=search,
        from_date=from_date if tab == "scheduled" else "",
        to_date=to_date if tab == "scheduled" else "",
    )

    # Scheduling, cancelling, selecting, undoing or auto-rejection can remove
    # the final row from the current last page.
    if result["total_pages"] > 0 and page > result["total_pages"]:
        result = get_paginated_hr_schedule_candidates(
            hr_id=None,
            role_id=role_id,
            tab=tab,
            page=result["total_pages"],
            page_size=page_size,
            search=search,
            from_date=from_date if tab == "scheduled" else "",
            to_date=to_date if tab == "scheduled" else "",
        )

    return result


@app.post("/schedule-interview/", status_code=200)
async def schedule_interview(
    candidate_id: str = Body(...),
    interviewer_email: str = Body(...),
    scheduled_datetime: Optional[str] = Body(None),
    meeting_link: Optional[str] = Body(None),
    hr_id: Optional[str] = Body(None),
    hr_name: Optional[str] = Body(None),
):
    candidate = candidates_collection.find_one({"candidate_id": candidate_id})
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")

    interviewer = users_collection.find_one({"email": interviewer_email, "role": "Interviewer"})
    if not interviewer:
        raise HTTPException(status_code=404, detail=f"No interviewer account found with email '{interviewer_email}'. Please check the email and try again.")

    candidate_doc = candidates_collection.find_one({"candidate_id": candidate_id})
    completed_rounds = len(candidate_doc.get("interviews", []))
    scheduled_round = completed_rounds + 1

    update_data = {
        "status": "Scheduled",
        "feedback_given": False,
        "interview_details": {
            "interviewer_email": interviewer_email,
            "interviewer_id": interviewer.get("user_id"),
            "interviewer_name": interviewer.get("name"),
            "scheduled_datetime": scheduled_datetime,
            "meeting_link": meeting_link or "",
            "scheduled_by_hr_id": hr_id or "",
            "scheduled_by_hr_name": hr_name or "",
            "scheduled_round": scheduled_round,
        }
    }

    candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": update_data}
    )

    return {
        "message": f"Candidate {candidate_id} scheduled for {interviewer_email}.",
        "candidate_id": candidate_id,
        "interviewer_email": interviewer_email
    }


@app.post("/unschedule-interview/", status_code=200)
async def unschedule_interview(payload: dict = Body(...)):
    candidate_id = payload.get("candidate_id")
    if not candidate_id:
        raise HTTPException(status_code=422, detail="candidate_id is required.")
    candidate = candidates_collection.find_one({"candidate_id": candidate_id})
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")
    candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$unset": {"status": "", "interview_details": ""}}
    )
    return {"message": f"Candidate {candidate_id} unscheduled successfully."}

# ═══════════════════════════════════════════════════════════════════════════════
# INTERVIEWER
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/get-interviewer-candidates/{email}")
async def get_interviewer_candidates(email: str):
    return get_candidates_for_interviewer(email)


@app.get("/interviewer/fitment-roles/")
async def get_interviewer_fitment_roles(
    email: str = Query(...),
):
    """
    Lightweight role dropdown for Interviewer -> Fitment.

    The legacy /get-interviewer-candidates/{email} endpoint remains unchanged
    for other interviewer pages.
    """
    return get_fitment_roles_for_interviewer(email)


@app.get("/interviewer/fitment-candidates/")
async def get_interviewer_fitment_candidates_paginated(
    email: str = Query(...),
    role_id: str = Query(...),
    tab: str = Query("pending"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str = Query(""),
):
    """
    Server-side pagination for Interviewer -> Fitment.
    """
    if tab not in {"pending", "completed"}:
        raise HTTPException(
            status_code=422,
            detail="tab must be either pending or completed",
        )

    result = get_paginated_interviewer_fitment_candidates(
        interviewer_email=email,
        role_id=role_id,
        tab=tab,
        page=page,
        page_size=page_size,
        search=search,
    )

    # If assignments/interview status changed and the requested page is now
    # beyond the last page, return the new last valid page.
    if result["total_pages"] > 0 and page > result["total_pages"]:
        result = get_paginated_interviewer_fitment_candidates(
            interviewer_email=email,
            role_id=role_id,
            tab=tab,
            page=result["total_pages"],
            page_size=page_size,
            search=search,
        )

    return result



@app.get("/interviewer/interview-roles/")
async def get_interviewer_interview_roles(
    email: str = Query(...),
):
    """
    Lightweight role dropdown for Interviewer -> Interview.
    """
    return get_interview_roles_for_interviewer(email)


@app.get("/interviewer/interview-candidates/")
async def get_interviewer_interview_candidates_paginated(
    email: str = Query(...),
    role_id: str = Query(...),
    tab: str = Query("pending"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str = Query(""),
    from_date: str = Query(""),
    to_date: str = Query(""),
):
    """
    Server-side pagination for Interviewer -> Interview.
    """
    if tab not in {"pending", "completed"}:
        raise HTTPException(
            status_code=422,
            detail="tab must be either pending or completed",
        )

    # Date filtering is supported only for Pending Interview. Validate the
    # YYYY-MM-DD query values but do not write anything to MongoDB.
    from_date = str(from_date or "").strip()
    to_date = str(to_date or "").strip()

    for label, value in (("from_date", from_date), ("to_date", to_date)):
        if value:
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"{label} must use YYYY-MM-DD format",
                ) from exc

    if from_date and to_date and from_date > to_date:
        raise HTTPException(
            status_code=422,
            detail="from_date cannot be after to_date",
        )

    result = get_paginated_interviewer_interview_candidates(
        interviewer_email=email,
        role_id=role_id,
        tab=tab,
        page=page,
        page_size=page_size,
        search=search,
        from_date=from_date if tab == "pending" else "",
        to_date=to_date if tab == "pending" else "",
    )

    # Feedback submission can remove the last Pending row from the current
    # last page. Return the new last valid page automatically.
    if result["total_pages"] > 0 and page > result["total_pages"]:
        result = get_paginated_interviewer_interview_candidates(
            interviewer_email=email,
            role_id=role_id,
            tab=tab,
            page=result["total_pages"],
            page_size=page_size,
            search=search,
            from_date=from_date if tab == "pending" else "",
            to_date=to_date if tab == "pending" else "",
        )

    return result


@app.get("/get-interviewers/")
async def list_interviewers():
    return get_all_interviewers()

@app.post("/add-interviewer/", status_code=201)
async def add_interviewer(
    interviewer_id: str = Form(...),
    name: str = Form(...),
    email: str = Form(...),
    department: str = Form(...)
):
    joined_on = datetime.now()
    mongo_status = store_interviewer(interviewer_id, name, email, department, joined_on)
    if mongo_status is None:
        raise HTTPException(status_code=409, detail=f"Interviewer ID '{interviewer_id}' already exists.")
    return {
        "interviewer_id": interviewer_id,
        "mongo_status": mongo_status
    }

# ═══════════════════════════════════════════════════════════════════════════════
# INTERVIEW FEEDBACK
# ═══════════════════════════════════════════════════════════════════════════════

@app.post("/add-interview/", status_code=201)
async def add_interview(
    candidate_id: str = Form(...),
    round_num: int = Form(...),
    interviewer_id: str = Form(...),
    communication: int = Form(...),
    problem_solving: int = Form(...),
    domain_knowledge: int = Form(...),
    comments: str = Form(...)
):
    now = datetime.now()

    ratings = {
        "communication": communication,
        "problem_solving": problem_solving,
        "domain_knowledge": domain_knowledge
    }

    for rating, value in ratings.items():
        if not 1 <= value <= 5:
            raise HTTPException(status_code=400, detail=f"Rating '{rating}' must be between 1 and 5.")

    interview_data = {
        "round": round_num,
        "interviewer_id": interviewer_id,
        "ratings": ratings,
        "comments": comments,
        "datetime": now
    }

    candidate_updated = add_interview_to_candidate(candidate_id, interview_data)
    if candidate_updated == 0:
        raise HTTPException(status_code=404, detail=f"Candidate ID '{candidate_id}' not found.")

    candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$unset": {"status": "", "interview_details": ""}}
    )

    interview_log = {
        "candidate_id": candidate_id,
        "round": round_num,
        "datetime": now
    }

    add_interview_to_interviewer(interviewer_id, interview_log)

    return {
        "status": "success",
        "candidate_id": candidate_id,
        "round": round_num,
        "interviewer_id": interviewer_id,
        "timestamp": now.isoformat(),
        "message": "Interview successfully recorded."
    }

@app.put("/update-interview-feedback/{candidate_id}/{round_num}", status_code=200)
async def update_interview_feedback_api(
    candidate_id: str,
    round_num: int,
    body: dict = Body(...),
):
    """
    Atomically edit one completed interview round.

    Important:
    - never replaces the full interviews[] array;
    - only the interviewer who originally submitted the round can edit it;
    - only that interviewer's most recent round remains editable, matching the UI;
    - preserves MongoDB datetime type when the editable interview date changes;
    - invalidates interview_aggregate so it cannot remain stale.
    """
    interviewer_id = str(body.get("interviewer_id") or "").strip()
    comments = str(body.get("comments") or "").strip()
    interview_date = str(body.get("interview_date") or "").strip()
    ratings_raw = body.get("ratings") or {}

    if not interviewer_id:
        raise HTTPException(status_code=422, detail="interviewer_id is required.")
    if not comments:
        raise HTTPException(status_code=422, detail="Comments are required.")

    ratings = {}
    for key in ("communication", "domain_knowledge", "problem_solving"):
        try:
            value = int(ratings_raw.get(key))
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=422,
                detail=f"Rating '{key}' must be an integer between 1 and 5.",
            )
        if not 1 <= value <= 5:
            raise HTTPException(
                status_code=422,
                detail=f"Rating '{key}' must be between 1 and 5.",
            )
        ratings[key] = value

    candidate = candidates_collection.find_one(
        {"candidate_id": candidate_id},
        {
            "_id": 0,
            "candidate_id": 1,
            "interviews": 1,
        },
    )
    if not candidate:
        raise HTTPException(
            status_code=404,
            detail=f"Candidate '{candidate_id}' not found.",
        )

    interviews = list(candidate.get("interviews") or [])
    target = next(
        (
            interview
            for interview in interviews
            if int(interview.get("round") or 0) == int(round_num)
        ),
        None,
    )
    if not target:
        raise HTTPException(
            status_code=404,
            detail=f"Interview round L{round_num} was not found for {candidate_id}.",
        )

    stored_interviewer_id = str(target.get("interviewer_id") or "")
    if stored_interviewer_id != interviewer_id:
        raise HTTPException(
            status_code=403,
            detail="You can edit only feedback submitted by your interviewer account.",
        )

    own_rounds = [
        int(interview.get("round") or 0)
        for interview in interviews
        if str(interview.get("interviewer_id") or "") == interviewer_id
    ]
    if own_rounds and int(round_num) != max(own_rounds):
        raise HTTPException(
            status_code=409,
            detail="Only your most recent completed interview round can be edited.",
        )

    original_datetime = target.get("datetime")
    updated_datetime = original_datetime

    if interview_date:
        try:
            parsed_date = datetime.strptime(interview_date, "%Y-%m-%d")
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail="interview_date must use YYYY-MM-DD format.",
            ) from exc

        if isinstance(original_datetime, datetime):
            updated_datetime = original_datetime.replace(
                year=parsed_date.year,
                month=parsed_date.month,
                day=parsed_date.day,
            )
        else:
            # Legacy string/missing values are normalized back to a real Mongo
            # datetime instead of storing another frontend date string.
            updated_datetime = parsed_date

    if updated_datetime is None:
        updated_datetime = datetime.now()

    result = update_single_interview_feedback(
        candidate_id=candidate_id,
        round_num=int(round_num),
        interviewer_id=target.get("interviewer_id"),
        ratings=ratings,
        comments=comments,
        interview_datetime=updated_datetime,
    )

    # The candidate/round ownership checks above already proved the target
    # exists. modified_count may be zero when HR submits identical values; that
    # is still a successful, non-destructive request.
    return {
        "message": f"Feedback for {candidate_id} round L{round_num} updated.",
        "candidate_id": candidate_id,
        "round": int(round_num),
        "modified": bool(result.get("modified_count")),
    }


@app.get("/aggregate-interviews/{candidate_id}")
async def aggregate_interviews(candidate_id: str, force: bool = True):
    candidate = get_candidate_interviews(candidate_id)

    if not candidate or "interviews" not in candidate:
        raise HTTPException(status_code=404, detail=f"No interviews found for candidate ID '{candidate_id}'.")

    if "interview_aggregate" in candidate and candidate["interview_aggregate"] and not force:
        return candidate["interview_aggregate"]

    interviews = candidate["interviews"]

    if len(interviews) < 1:
        raise HTTPException(status_code=400, detail="Candidate must have at least one interview round.")

    categories = ["communication", "problem_solving", "domain_knowledge"]
    category_totals = {c: 0.0 for c in categories}
    category_counts = {c: 0   for c in categories}

    for interview in interviews:
        ratings = interview.get("ratings", {})
        for cat in categories:
            if cat in ratings:
                category_totals[cat] += ratings[cat]
                category_counts[cat] += 1

    average_scores = {}
    for cat in categories:
        if category_counts[cat] > 0:
            average_scores[cat] = round(category_totals[cat] / category_counts[cat], 2)
        else:
            average_scores[cat] = 0.0

    overall_avg = round(sum(average_scores.values()) / len(categories), 2)
    average_scores["overall_average"] = overall_avg

    if overall_avg >= 4:
        numeric_verdict = "Strong Hire"
    elif overall_avg >= 3:
        numeric_verdict = "Hire"
    elif overall_avg >= 2.5:
        numeric_verdict = "Weak Hire"
    else:
        numeric_verdict = "No Hire"

    sorted_interviews = sorted(interviews, key=lambda i: i["round"])
    combined_comments = "\n".join(
        f"Round {i['round']} Comments: {i.get('comments', '')}"
        for i in sorted_interviews
    )

    prompt = build_aggregator_prompt(average_scores, combined_comments)
    raw_output = call_fitment_llm(prompt, max_tokens=300)

    json_match = re.search(r"\{[\s\S]*\}", raw_output)
    parsed = {}
    if json_match:
        try:
            parsed = json.loads(json_match.group())
        except Exception:
            parsed = {}

    aggregate_result = {
        "average_scores": average_scores,
        "verdict": numeric_verdict,
        "strengths": parsed.get("strengths", []),
        "weaknesses": parsed.get("weaknesses", []),
        "combined_comments": combined_comments,
        "aggregated_at": datetime.now()
    }

    candidates_collection.update_one(
        {"candidate_id": candidate_id},
        {"$set": {"interview_aggregate": aggregate_result}}
    )

    return aggregate_result

# ═══════════════════════════════════════════════════════════════════════════════
# FITMENT
# ═══════════════════════════════════════════════════════════════════════════════

@app.get("/score-fitment/{candidate_id}")
async def score_fitment(candidate_id: str, force_rescore: bool = Query(False)):
    """Return a cached current result, or calculate only when explicitly requested."""
    try:
        result = score_fitment_logic(candidate_id, force_rescore=force_rescore)
        if result is None:
            return {
                "status": "unscored",
                "candidate_id": candidate_id,
                "fitment_score": None,
                "scoring_method": SCORING_METHOD,
                "message": "Fitment has not been calculated with the current scorer. Use Calculate Fitment/Re-score.",
            }
        return result
    except CandidateNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={"code": "CANDIDATE_NOT_FOUND", "message": str(exc)},
        ) from exc
    except RoleNotFoundError as exc:
        raise HTTPException(
            status_code=404,
            detail={"code": "ROLE_NOT_FOUND", "message": str(exc)},
        ) from exc
    except FitmentJDUnavailableError as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "FITMENT_JD_PREPARATION_FAILED", "message": str(exc)},
        ) from exc
    except FitmentBusyError as exc:
        raise HTTPException(
            status_code=409,
            detail={"code": "FITMENT_BUSY", "message": str(exc)},
        ) from exc
    except FitmentCooldownError as exc:
        retry_after = int(exc.retry_after_seconds)
        raise HTTPException(
            status_code=429,
            headers={"Retry-After": str(retry_after)},
            detail={
                "code": "FITMENT_COOLDOWN",
                "message": "Fitment API usage is cooling down. Please wait before trying again.",
                "retry_after_seconds": retry_after,
            },
        ) from exc
    except (ConfigurationError, LLMVerificationError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail={"code": "FITMENT_VALIDATION_FAILED", "message": str(exc)},
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=503,
            detail={"code": "FITMENT_PROVIDER_FAILED", "message": str(exc)},
        ) from exc

# ═══════════════════════════════════════════════════════════════════════════════
# AUTH
# ═══════════════════════════════════════════════════════════════════════════════

@app.post("/login/")
async def login_user(email: str = Form(...), password: str = Form(...)):
    user = users_collection.find_one({"email": email})

    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password")

    stored_hash = user.get("password_hash")
    if not stored_hash:
        raise HTTPException(status_code=500, detail="User data error")

    if not verify_password(password, stored_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")

    return {
        "user_id": user["user_id"],
        "name": user["name"],
        "role": user["role"],
        "email": user["email"]
    }

# ═══════════════════════════════════════════════════════════════════════════════
# CHAT SYSTEM
# ═══════════════════════════════════════════════════════════════════════════════

from services.rag_service import get_hr_chat_response, drop_chat_session
from uuid import uuid4

chat_collection = db["chat_history"]
chat_collection.create_index([("context", 1), ("user_id", 1), ("timestamp", -1)])
chat_collection.create_index([("context", 1), ("user_email", 1), ("timestamp", -1)])
chat_collection.create_index(
    [("thread_id", 1), ("timestamp", 1)],
    name="thread_timestamp"
)


def _resolve_chat_identity(
    *,
    expected_role: str,
    user_key: Optional[str] = None,
    user_id: Optional[str] = None,
    user_email: Optional[str] = None,
):
    """
    Resolve a chat owner to the stable users.user_id.

    - New requests should send user_id.
    - Existing HR/interviewer frontends that still send email remain compatible.
    - Canonical email is retained only for display/legacy-history fallback.
    """
    key = str(user_id or user_key or "").strip()
    email = str(user_email or "").strip()

    user = None
    if key:
        user = users_collection.find_one(
            {"user_id": key, "role": expected_role},
            {"_id": 0, "user_id": 1, "email": 1},
        )
        if not user and "@" in key:
            user = users_collection.find_one(
                {"email": key, "role": expected_role},
                {"_id": 0, "user_id": 1, "email": 1},
            )

    if not user and email:
        user = users_collection.find_one(
            {"email": email, "role": expected_role},
            {"_id": 0, "user_id": 1, "email": 1},
        )

    if not user:
        raise HTTPException(
            status_code=401,
            detail=f"Could not resolve the logged-in {expected_role} chat owner.",
        )

    return str(user.get("user_id") or ""), str(user.get("email") or "")


def _chat_owner_query(context: str, user_id: str, user_email: str) -> dict:
    """
    New history is owned by user_id. Old history that predates the user_id field
    is still visible to the same account through its canonical email.
    """
    owner_clauses = [{"user_id": user_id}]
    if user_email:
        owner_clauses.append(
            {
                "$and": [
                    {"user_email": user_email},
                    {
                        "$or": [
                            {"user_id": {"$exists": False}},
                            {"user_id": None},
                            {"user_id": ""},
                        ]
                    },
                ]
            }
        )
    return {"context": context, "$or": owner_clauses}


def _assert_chat_thread_owner(
    thread_id: str,
    *,
    context: str,
    user_id: str,
    user_email: str,
) -> None:
    if not thread_id:
        return

    any_thread = chat_collection.find_one(
        {"thread_id": thread_id},
        {"_id": 1},
    )
    if not any_thread:
        return

    owned = chat_collection.find_one(
        {
            "thread_id": thread_id,
            **_chat_owner_query(context, user_id, user_email),
        },
        {"_id": 1},
    )
    if not owned:
        raise HTTPException(
            status_code=403,
            detail="This chat thread belongs to another user.",
        )


def load_thread_history(
    thread_id: str,
    *,
    context: str,
    user_id: str,
    user_email: str,
) -> list:
    """Load only the bounded recent context needed by the RAG model.

    Full thread history remains stored in MongoDB and is still returned by the
    chat-history API. This inference path deliberately avoids loading an entire
    long-running thread into backend memory on every message.
    """
    from services.chat_config import CHAT_HISTORY_MESSAGES

    # Stored history alternates user/bot messages. Fetch at most twice the
    # configured logical history window so rag_service can retain up to the
    # requested number of recent user turns without loading the whole thread.
    history_limit = max(0, int(CHAT_HISTORY_MESSAGES)) * 2
    if history_limit <= 0:
        return []

    messages = list(
        chat_collection.find(
            {
                "thread_id": thread_id,
                **_chat_owner_query(context, user_id, user_email),
            },
            {"_id": 0, "sender": 1, "text": 1},
        )
        .sort("timestamp", -1)
        .limit(history_limit)
    )
    messages.reverse()
    return messages


def _list_chat_threads(context: str, user_id: str, user_email: str) -> list:
    pipeline = [
        {"$match": _chat_owner_query(context, user_id, user_email)},
        {"$sort": {"timestamp": 1}},
        {"$group": {
            "_id": "$thread_id",
            "title": {"$first": "$text"},
            "custom_title": {"$max": "$custom_title"},
            "last_updated": {"$last": "$timestamp"},
        }},
        {"$sort": {"last_updated": -1}},
    ]
    threads = list(chat_collection.aggregate(pipeline))
    result = []
    for thread in threads:
        display_title = thread.get("custom_title") or thread.get("title") or "Conversation"
        result.append({
            "id": thread["_id"],
            "title": display_title[:40] + ("..." if len(display_title) > 40 else ""),
        })
    return result


def _get_chat_history_for_api(
    thread_id: str,
    *,
    context: str,
    user_key: Optional[str],
    expected_role: str,
) -> list:
    if user_key:
        user_id, user_email = _resolve_chat_identity(
            expected_role=expected_role,
            user_key=user_key,
        )
        query = {
            "thread_id": thread_id,
            **_chat_owner_query(context, user_id, user_email),
        }
    else:
        # Backwards compatibility for older frontend builds. Thread IDs are UUIDs;
        # current frontends send user_key and therefore receive strict ownership.
        query = {"thread_id": thread_id, "context": context}

    messages = list(chat_collection.find(query).sort("timestamp", 1))
    for message in messages:
        message["_id"] = str(message["_id"])
    return messages


# ── HR Chat ──────────────────────────────────────────────────────────────────

@app.get("/hr/threads/{user_key}")
async def get_hr_threads(user_key: str):
    user_id, user_email = _resolve_chat_identity(
        expected_role="HR",
        user_key=user_key,
    )
    return _list_chat_threads("hr", user_id, user_email)


@app.get("/hr/chat-history/{thread_id}")
async def get_hr_history(
    thread_id: str,
    user_key: Optional[str] = Query(None),
):
    return _get_chat_history_for_api(
        thread_id,
        context="hr",
        user_key=user_key,
        expected_role="HR",
    )


@app.patch("/hr/threads/{thread_id}/rename")
async def rename_hr_thread(
    thread_id: str,
    body: dict = Body(...),
    user_key: Optional[str] = Query(None),
):
    new_title = body.get("title", "").strip()
    if not new_title:
        raise HTTPException(status_code=400, detail="Title cannot be empty.")

    query = {"thread_id": thread_id, "context": "hr"}
    if user_key:
        user_id, user_email = _resolve_chat_identity(
            expected_role="HR",
            user_key=user_key,
        )
        query = {
            "thread_id": thread_id,
            **_chat_owner_query("hr", user_id, user_email),
        }

    result = chat_collection.update_many(
        query,
        {"$set": {"custom_title": new_title}},
    )
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Thread not found.")
    return {"message": "Thread renamed successfully."}


@app.delete("/hr/threads/{thread_id}")
async def delete_hr_thread(
    thread_id: str,
    user_key: Optional[str] = Query(None),
):
    query = {"thread_id": thread_id, "context": "hr"}
    if user_key:
        user_id, user_email = _resolve_chat_identity(
            expected_role="HR",
            user_key=user_key,
        )
        query = {
            "thread_id": thread_id,
            **_chat_owner_query("hr", user_id, user_email),
        }

    result = chat_collection.delete_many(query)
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Thread not found.")
    drop_chat_session(thread_id)
    return {
        "message": f"Thread {thread_id} deleted ({result.deleted_count} messages removed)."
    }


@app.post("/hr-chat/")
async def hr_chat(request: dict):
    query = request.get("query")
    thread_id = request.get("thread_id")

    user_id, user_email = _resolve_chat_identity(
        expected_role="HR",
        user_id=request.get("user_id"),
        user_email=request.get("user_email"),
    )

    if not thread_id or thread_id == "null":
        thread_id = str(uuid4())
    else:
        _assert_chat_thread_owner(
            thread_id,
            context="hr",
            user_id=user_id,
            user_email=user_email,
        )

    chat_history = load_thread_history(
        thread_id,
        context="hr",
        user_id=user_id,
        user_email=user_email,
    )

    existing = chat_collection.find_one(
        {
            "thread_id": thread_id,
            **_chat_owner_query("hr", user_id, user_email),
            "custom_title": {"$exists": True, "$ne": None},
        },
        {"custom_title": 1},
    )
    custom_title = existing.get("custom_title") if existing else None

    chat_collection.insert_one({
        "thread_id": thread_id,
        "user_id": user_id,
        "user_email": user_email,
        "sender": "user",
        "text": query,
        "context": "hr",
        "timestamp": datetime.utcnow(),
        **({"custom_title": custom_title} if custom_title else {}),
    })

    def stream_generator():
        full_response = ""
        for chunk in get_hr_chat_response(
            query,
            chat_history=chat_history,
            stream=True,
            session_key=thread_id,
        ):
            full_response += chunk
            yield chunk

        chat_collection.insert_one({
            "thread_id": thread_id,
            "user_id": user_id,
            "user_email": user_email,
            "sender": "bot",
            "text": full_response,
            "context": "hr",
            "timestamp": datetime.utcnow(),
            **({"custom_title": custom_title} if custom_title else {}),
        })

    return StreamingResponse(
        stream_generator(),
        media_type="text/plain",
        headers={"X-Thread-Id": thread_id},
    )


# ── Interviewer Chat ──────────────────────────────────────────────────────────

@app.get("/interviewer/threads/{user_key}")
async def get_interviewer_threads(user_key: str):
    # Existing Interviewer_Rag builds that pass email remain compatible:
    # email is resolved to the stable interviewer user_id here.
    user_id, user_email = _resolve_chat_identity(
        expected_role="Interviewer",
        user_key=user_key,
    )
    return _list_chat_threads("interviewer", user_id, user_email)


@app.get("/interviewer/chat-history/{thread_id}")
async def get_interviewer_history(
    thread_id: str,
    user_key: Optional[str] = Query(None),
):
    return _get_chat_history_for_api(
        thread_id,
        context="interviewer",
        user_key=user_key,
        expected_role="Interviewer",
    )


@app.post("/interviewer-chat/")
async def interviewer_chat(request: dict):
    query = request.get("query")
    thread_id = request.get("thread_id")

    # If an older interviewer frontend sends only user_email, resolve it to the
    # stable interviewer ID before storing/listing history.
    user_id, user_email = _resolve_chat_identity(
        expected_role="Interviewer",
        user_id=request.get("user_id"),
        user_email=request.get("user_email"),
    )

    if not thread_id or thread_id == "null":
        thread_id = str(uuid4())
    else:
        _assert_chat_thread_owner(
            thread_id,
            context="interviewer",
            user_id=user_id,
            user_email=user_email,
        )

    chat_history = load_thread_history(
        thread_id,
        context="interviewer",
        user_id=user_id,
        user_email=user_email,
    )

    chat_collection.insert_one({
        "thread_id": thread_id,
        "user_id": user_id,
        "user_email": user_email,
        "sender": "user",
        "text": query,
        "context": "interviewer",
        "timestamp": datetime.utcnow(),
    })

    def stream_generator():
        full_response = ""
        for chunk in get_hr_chat_response(
            query,
            chat_history=chat_history,
            stream=True,
            session_key=thread_id,
        ):
            full_response += chunk
            yield chunk

        chat_collection.insert_one({
            "thread_id": thread_id,
            "user_id": user_id,
            "user_email": user_email,
            "sender": "bot",
            "text": full_response,
            "context": "interviewer",
            "timestamp": datetime.utcnow(),
        })

    return StreamingResponse(
        stream_generator(),
        media_type="text/plain",
        headers={"X-Thread-Id": thread_id},
    )

# ═══════════════════════════════════════════════════════════════════════════════
# TALENT POOL
# ═══════════════════════════════════════════════════════════════════════════════

@app.post("/talent-pool/search", status_code=200)
async def talent_pool_search(payload: dict = Body(...)):
    """Rank non-joined candidates with the same flexible LLM-free ATS."""
    role_id = payload.get("role_id")
    jd_text = str(payload.get("jd_text", "") or "").strip()

    if not jd_text and role_id:
        role_doc = (
            db["roles"].find_one({"role_id": str(role_id)})
            or db["roles"].find_one({"role_id": int(role_id)})
        )
        if not role_doc:
            raise HTTPException(status_code=404, detail=f"Role '{role_id}' not found.")
        jd_text = str(role_doc.get("job_description") or "").strip()

    if not jd_text:
        raise HTTPException(
            status_code=422,
            detail="Please provide either a role_id or job description text to search.",
        )
    all_candidates = list(
        candidates_collection.find(
            {"candidate_joined": {"$ne": True}},
            {"_id": 0, "resume_file": 0},
        )
    )

    results = []
    for candidate in all_candidates:
        resume_text = candidate.get("resume_text", "")
        if not resume_text:
            continue
        talent_score = calculate_ats_score(resume_text, jd_text)

        cached_results = candidate.get("results") or {}
        cached_fitment = (
            cached_results.get("fitment_score")
            if is_current_fitment_result(cached_results)
            else None
        )
        cached_fitment_stale = (
            is_current_fitment_result(cached_results)
            and cached_results.get("fitment_jd_stale") is True
        )
        if cached_fitment is not None:
            try:
                cached_fitment = round(float(cached_fitment), 2)
            except (TypeError, ValueError):
                cached_fitment = None

        if candidate.get("candidate_joined"):
            pipeline_status = "Joined"
        elif candidate.get("candidate_not_joined"):
            pipeline_status = "Not Joined"
        elif candidate.get("candidate_selected"):
            pipeline_status = "Selected"
        elif candidate.get("candidate_rejected"):
            pipeline_status = "Interview Rejected"
        elif candidate.get("status") == "Scheduled":
            pipeline_status = "Scheduled"
        elif candidate.get("ats_score", 100) < 30 and not candidate.get("manual_override"):
            pipeline_status = "ATS Rejected"
        else:
            pipeline_status = "Pending"

        not_sendable = pipeline_status in ("Pending", "Scheduled", "Selected", "Joined")
        results.append({
            "candidate_id": candidate.get("candidate_id"),
            "name": candidate.get("name"),
            "email": candidate.get("email", ""),
            "phone": candidate.get("phone", ""),
            "location": candidate.get("location", ""),
            "applied_role": candidate.get("applied_role"),
            "applied_role_id": candidate.get("applied_role_id"),
            "original_ats_score": candidate.get("ats_score", 0),
            "talent_score": talent_score,
            "fitment_score": cached_fitment,
            "fitment_score_stale": cached_fitment_stale,
            "pipeline_status": pipeline_status,
            "can_send_to_pending": not not_sendable,
            "interviews_count": len(candidate.get("interviews", [])),
            "hr_id": candidate.get("hr_id", ""),
        })

    results.sort(key=lambda item: item["talent_score"], reverse=True)
    return {"total": len(results), "results": results}


@app.post("/talent-pool/send-to-pending/{candidate_id}", status_code=200)
async def talent_pool_send_to_pending(candidate_id: str):
    """
    Move any eligible candidate back to Pending regardless of why they weren't:
    - ATS Rejected       → sets manual_override = True
    - Interview Rejected → clears candidate_rejected flag
    - Not Joined         → clears candidate_not_joined flag
    """
    candidate = candidates_collection.find_one({"candidate_id": candidate_id})
    if not candidate:
        raise HTTPException(status_code=404, detail=f"Candidate '{candidate_id}' not found.")

    if candidate.get("candidate_selected"):
        raise HTTPException(status_code=400, detail="Candidate is already Selected.")
    if candidate.get("candidate_joined"):
        raise HTTPException(status_code=400, detail="Candidate has already joined the company.")

    update_set   = {}
    update_unset = {}

    ats_score = candidate.get("ats_score", 100)
    if ats_score < 30 and not candidate.get("manual_override"):
        update_set["manual_override"] = True

    if candidate.get("candidate_rejected"):
        update_set["candidate_rejected"] = False

    if candidate.get("candidate_not_joined"):
        update_set["candidate_not_joined"] = False

    if candidate.get("status") == "Scheduled":
        update_unset["status"] = ""
        update_unset["interview_details"] = ""

    update_op = {}
    if update_set:
        update_op["$set"] = update_set
    if update_unset:
        update_op["$unset"] = update_unset

    if update_op:
        candidates_collection.update_one({"candidate_id": candidate_id}, update_op)

    return {
        "message": f"Candidate {candidate_id} moved to Pending successfully.",
        "candidate_id": candidate_id
    }
