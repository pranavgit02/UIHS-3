#!/usr/bin/env python3
"""
One-time/backfillable migration for role JD hashes.

Safe to re-run:
- reads each existing role's job_description;
- calculates the exact-JD hash using the SAME function as normal role creation;
- writes only jd_hash and jd_hash_version;
- does not modify role_id, role, positions, job_description, status or timestamps.

Run from the backend directory:
    python3 scripts/backfill_role_jd_hashes.py
"""

from pathlib import Path
import sys

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.mongo_service import (  # noqa: E402
    JD_HASH_VERSION,
    calculate_job_description_hash,
    roles_collection,
)


def main():
    scanned = 0
    updated = 0
    unchanged = 0
    skipped_empty = 0

    cursor = roles_collection.find(
        {},
        {
            "_id": 1,
            "role_id": 1,
            "role": 1,
            "job_description": 1,
            "jd_hash": 1,
            "jd_hash_version": 1,
        },
    )

    for role in cursor:
        scanned += 1
        jd_text = role.get("job_description") or ""
        jd_hash = calculate_job_description_hash(jd_text)

        if not jd_hash:
            skipped_empty += 1
            print(
                f"SKIP empty JD: {role.get('role')} "
                f"(Role ID: {role.get('role_id')})"
            )
            continue

        if (
            role.get("jd_hash") == jd_hash
            and role.get("jd_hash_version") == JD_HASH_VERSION
        ):
            unchanged += 1
            continue

        roles_collection.update_one(
            {"_id": role["_id"]},
            {
                "$set": {
                    "jd_hash": jd_hash,
                    "jd_hash_version": JD_HASH_VERSION,
                }
            },
        )
        updated += 1
        print(
            f"UPDATED: {role.get('role')} "
            f"(Role ID: {role.get('role_id')})"
        )

    print()
    print("JD hash backfill complete.")
    print(f"Scanned: {scanned}")
    print(f"Updated: {updated}")
    print(f"Already current: {unchanged}")
    print(f"Skipped empty JD: {skipped_empty}")
    print()
    print(
        "Existing historical duplicate hashes are allowed to remain. "
        "The application now blocks NEW duplicate role names/JDs."
    )


if __name__ == "__main__":
    main()
