from __future__ import annotations

from services.chat_config import QDRANT_CHAT_COLLECTION, validate_chat_environment
from services.mongo_service import candidates_collection
from services.qdrant_service import (
    rebuild_chat_resume_collection,
    store_chat_resume_chunks,
)


def main() -> None:
    validate_chat_environment()

    candidates = list(
        candidates_collection.find(
            {},
            {
                "_id": 0,
                "candidate_id": 1,
                "name": 1,
                "applied_role": 1,
                "resume_text": 1,
            },
        ).sort("candidate_id", 1)
    )

    print(f"Rebuilding Qdrant chat collection: {QDRANT_CHAT_COLLECTION}")
    print("Existing pooled 'resumes' and 'job_descriptions' collections are not changed.")
    rebuild_chat_resume_collection()

    total = len(candidates)
    completed = 0
    skipped = 0
    failed = 0

    for index, candidate in enumerate(candidates, 1):
        candidate_id = str(candidate.get("candidate_id") or "").strip()
        name = str(candidate.get("name") or "").strip()
        applied_role = str(candidate.get("applied_role") or "").strip()
        resume_text = str(candidate.get("resume_text") or "").strip()

        if not candidate_id or not resume_text:
            skipped += 1
            print(f"[{index}/{total}] Skipped candidate with missing ID/resume text.")
            continue

        try:
            message = store_chat_resume_chunks(
                candidate_id,
                resume_text,
                name,
                applied_role,
            )
            completed += 1
            print(f"[{index}/{total}] {candidate_id}: {message}")
        except Exception as exc:
            failed += 1
            print(f"[{index}/{total}] {candidate_id}: FAILED — {exc}")

    print("\nBackfill complete.")
    print(f"Completed: {completed}")
    print(f"Skipped: {skipped}")
    print(f"Failed: {failed}")

    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
