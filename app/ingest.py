from app.config import get_data_dir
from app.db import get_connection, init_schema, upsert_candidates
from app.extraction import load_all_profiles


def ingest_pack() -> int:
    data_dir = get_data_dir()
    profiles, raw_texts = load_all_profiles(data_dir)
    with get_connection() as db:
        init_schema(db)
        count = upsert_candidates(db, profiles, raw_texts)
        backend = db.backend
    rq = sum(1 for p in profiles if p.in_review_queue)
    print(f"Ingested {count} candidates into {backend} ({rq} routed to review queue).")
    return count


if __name__ == "__main__":
    ingest_pack()
