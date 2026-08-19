#!/usr/bin/env python3
"""
Backfill exact-resume hashes for all existing candidates.

Place this file directly in backend/ and run:

    python3 backfill_candidate_resume_hashes.py

Safe fields only:
- writes resume_text_hash
- writes resume_hash_version

It does NOT change candidate IDs, names, roles, resumes, ATS, fitment,
interviews, verdicts, HR provenance or timestamps.
"""

from pymongo.errors import DuplicateKeyError

from services.mongo_service import (
    RESUME_HASH_VERSION,
    calculate_resume_text_hash,
    candidates_collection,
)


def main():
    scanned = 0
    updated = 0
    unchanged = 0
    skipped_empty = 0
    duplicate_conflicts = 0

    cursor = candidates_collection.find(
        {},
        {
            "_id": 1,
            "candidate_id": 1,
            "name": 1,
            "resume_text": 1,
            "resume_text_hash": 1,
            "resume_hash_version": 1,
        },
    )

    for candidate in cursor:
        scanned += 1
        candidate_id = candidate.get("candidate_id")
        name = candidate.get("name") or ""
        resume_hash = calculate_resume_text_hash(candidate.get("resume_text") or "")

        if not resume_hash:
            skipped_empty += 1
            print(f"SKIP empty resume text: {candidate_id} {name}")
            continue

        if (
            candidate.get("resume_text_hash") == resume_hash
            and candidate.get("resume_hash_version") == RESUME_HASH_VERSION
        ):
            unchanged += 1
            continue

        try:
            candidates_collection.update_one(
                {"_id": candidate["_id"]},
                {
                    "$set": {
                        "resume_text_hash": resume_hash,
                        "resume_hash_version": RESUME_HASH_VERSION,
                    }
                },
            )
            updated += 1
            print(f"UPDATED: {candidate_id} {name}")
        except DuplicateKeyError:
            # This should not occur if there are no existing duplicate resumes.
            # Do not modify/delete either candidate automatically.
            duplicate_conflicts += 1
            print(
                f"DUPLICATE HASH CONFLICT: {candidate_id} {name}. "
                "No fields were changed for this candidate."
            )

    print()
    print("Candidate resume hash backfill complete.")
    print(f"Scanned: {scanned}")
    print(f"Updated: {updated}")
    print(f"Already current: {unchanged}")
    print(f"Skipped empty resume text: {skipped_empty}")
    print(f"Duplicate conflicts: {duplicate_conflicts}")

    if duplicate_conflicts:
        raise SystemExit(
            "Backfill found duplicate resume content. Review the listed candidates manually."
        )


if __name__ == "__main__":
    main()
