"""One-time MongoDB correction for fitment scores above the 94% cap.

Run from the backend project root:

    python3 cap_existing_fitment_scores.py

The script:
- reads candidates from the existing services.mongo_service connection;
- finds only documents where results.fitment_score > 94;
- prints the affected candidate IDs and previous scores;
- changes only results.fitment_score to 94.0;
- does not modify ATS, fitment analysis, gaps, matched skills, stale flags, or other fields.
"""

from __future__ import annotations

from services.mongo_service import candidates_collection


MAX_FITMENT_SCORE = 94.0


def main() -> None:
    query = {
        "results.fitment_score": {"$gt": MAX_FITMENT_SCORE},
    }

    affected = list(
        candidates_collection.find(
            query,
            {
                "_id": 0,
                "candidate_id": 1,
                "name": 1,
                "results.fitment_score": 1,
            },
        )
    )

    if not affected:
        print("No candidate fitment scores are above 94%. Nothing to update.")
        return

    print(f"Found {len(affected)} candidate(s) with fitment score above 94%:")
    for candidate in affected:
        score = (candidate.get("results") or {}).get("fitment_score")
        print(
            f"  {candidate.get('candidate_id', '<unknown>')} | "
            f"{candidate.get('name', '')} | {score}% -> {MAX_FITMENT_SCORE}%"
        )

    result = candidates_collection.update_many(
        query,
        {"$set": {"results.fitment_score": MAX_FITMENT_SCORE}},
    )

    print(
        f"Done. Matched {result.matched_count} candidate(s); "
        f"updated {result.modified_count} candidate(s)."
    )


if __name__ == "__main__":
    main()
