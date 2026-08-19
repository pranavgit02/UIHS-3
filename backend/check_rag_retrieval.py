"""Read-only diagnostic for full-stack chat semantic retrieval."""

from __future__ import annotations

import os
import sys
import requests
from dotenv import load_dotenv
from qdrant_client import QdrantClient

load_dotenv()

HF_TOKEN = os.getenv("HUGGINGFACE_TOKEN", "").strip()
QDRANT_URL = os.getenv("QDRANT_URL", "").strip()
QDRANT_API_KEY = os.getenv("QDRANT_API_KEY", "").strip()
COLLECTION = os.getenv("QDRANT_CHAT_COLLECTION", "resume_chunks").strip()

HF_API_URL = (
    "https://router.huggingface.co/hf-inference/models/"
    "BAAI/bge-large-en-v1.5/pipeline/feature-extraction"
)


def main() -> int:
    if not HF_TOKEN:
        print("FAIL: HUGGINGFACE_TOKEN is missing.")
        return 2
    if not QDRANT_URL or not QDRANT_API_KEY:
        print("FAIL: QDRANT_URL/QDRANT_API_KEY is missing.")
        return 2

    print("1) Hugging Face embedding test...")
    try:
        response = requests.post(
            HF_API_URL,
            headers={"Authorization": f"Bearer {HF_TOKEN}"},
            json={"inputs": "FastAPI", "options": {"wait_for_model": True}},
            timeout=20,
        )
    except Exception as exc:
        print(f"FAIL HF network: {exc.__class__.__name__}: {exc}")
        return 3

    print(f"   HTTP {response.status_code}")
    if response.status_code != 200:
        print("FAIL HF provider:", (response.text or "").replace("\n", " ")[:500])
        return 4

    vector = response.json()
    if isinstance(vector, list) and vector and isinstance(vector[0], list):
        vector = vector[0]
    if not isinstance(vector, list) or not vector:
        print("FAIL HF response: embedding was not a non-empty list.")
        return 5
    print(f"   PASS embedding dimensions: {len(vector)}")

    print("2) Qdrant collection/query test...")
    client = QdrantClient(url=QDRANT_URL, api_key=QDRANT_API_KEY, timeout=30)
    try:
        info = client.get_collection(COLLECTION)
        print(f"   Collection: {COLLECTION}; points: {getattr(info, 'points_count', None)}")
        response = client.query_points(
            collection_name=COLLECTION,
            query=vector,
            limit=3,
            with_payload=True,
            with_vectors=False,
        )
    except Exception as exc:
        print(f"FAIL Qdrant: {exc.__class__.__name__}: {exc}")
        return 6

    hits = list(response.points)
    print(f"   PASS query returned {len(hits)} hit(s).")
    for index, hit in enumerate(hits, 1):
        payload = hit.payload or {}
        print(
            f"   {index}. candidate_id={payload.get('candidate_id')} "
            f"score={float(getattr(hit, 'score', 0.0) or 0.0):.4f}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
