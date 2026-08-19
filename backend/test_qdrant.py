import os
import sys

from dotenv import load_dotenv
from qdrant_client import QdrantClient


COLLECTIONS = ["job_descriptions", "resumes"]


def main() -> None:
    load_dotenv()

    url = os.getenv("QDRANT_URL")
    api_key = os.getenv("QDRANT_API_KEY")

    if not url:
        print("ERROR: QDRANT_URL is missing")
        sys.exit(1)

    print(f"Connecting to: {url}")
    print(f"API key loaded: {bool(api_key)}")

    try:
        client = QdrantClient(
            url=url,
            api_key=api_key,
            timeout=15,
        )

        collections = client.get_collections()
        available = {
            collection.name for collection in collections.collections
        }

        print("\nConnection successful")
        print("Available collections:", sorted(available))

        for collection_name in COLLECTIONS:
            print(f"\nChecking '{collection_name}'...")

            if collection_name not in available:
                print("  Collection does not exist")
                continue

            info = client.get_collection(collection_name)
            print("  Collection accessible")
            print("  Status:", info.status)
            print("  Points count:", info.points_count)
            print("  Vector configuration:", info.config.params.vectors)

    except Exception as exc:
        print("\nQdrant connection failed")
        print("Exception type:", type(exc).__name__)
        print("Details:", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()