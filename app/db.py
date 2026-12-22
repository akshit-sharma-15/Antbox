import json
import logging
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import duckdb
import psycopg
from psycopg.rows import dict_row

from app.config import REPO_ROOT, get_database_url
from app.schemas import CandidateProfile, ParsedRequirement, RunTrace

logger = logging.getLogger(__name__)

ONSITE_CITY_ALIASES = {
    "bhubaneswar": ["Bhubaneswar", "Cuttack"],
}

PG_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS candidates (
    candidate_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    university TEXT NOT NULL,
    program TEXT NOT NULL,
    batch INTEGER NOT NULL,
    form_cgpa DOUBLE PRECISION NOT NULL,
    resume_cgpa DOUBLE PRECISION,
    effective_cgpa DOUBLE PRECISION NOT NULL,
    city TEXT NOT NULL,
    available_from DATE NOT NULL,
    in_review_queue BOOLEAN NOT NULL DEFAULT FALSE,
    overall_confidence DOUBLE PRECISION NOT NULL,
    sprint_name TEXT,
    sprint_score INTEGER,
    sprint_note TEXT,
    profile_json JSONB NOT NULL,
    raw_text TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_candidates_elig
ON candidates (in_review_queue, batch, effective_cgpa, city, available_from);

CREATE TABLE IF NOT EXISTS run_traces (
    trace_id TEXT PRIMARY KEY,
    endpoint TEXT NOT NULL,
    requirement_id TEXT,
    status TEXT NOT NULL,
    tools_called JSONB NOT NULL,
    llm_calls INTEGER NOT NULL,
    tokens_in INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL,
    latency_ms DOUBLE PRECISION NOT NULL,
    cost_usd DOUBLE PRECISION NOT NULL,
    trace_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

DUCKDB_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS candidates (
    candidate_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    university TEXT NOT NULL,
    program TEXT NOT NULL,
    batch INTEGER NOT NULL,
    form_cgpa DOUBLE NOT NULL,
    resume_cgpa DOUBLE,
    effective_cgpa DOUBLE NOT NULL,
    city TEXT NOT NULL,
    available_from DATE NOT NULL,
    in_review_queue BOOLEAN NOT NULL DEFAULT FALSE,
    overall_confidence DOUBLE NOT NULL,
    sprint_name TEXT,
    sprint_score INTEGER,
    sprint_note TEXT,
    profile_json JSON NOT NULL,
    raw_text TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_traces (
    trace_id TEXT PRIMARY KEY,
    endpoint TEXT NOT NULL,
    requirement_id TEXT,
    status TEXT NOT NULL,
    tools_called JSON NOT NULL,
    llm_calls INTEGER NOT NULL,
    tokens_in INTEGER NOT NULL,
    tokens_out INTEGER NOT NULL,
    latency_ms DOUBLE NOT NULL,
    cost_usd DOUBLE NOT NULL,
    trace_json JSON NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def _duckdb_path_from_url(url: str) -> Path:
    if url.startswith("duckdb:///"):
        raw = url[len("duckdb:///"):]
        p = Path(raw)
        path = p if p.is_absolute() else (REPO_ROOT / p)
    else:
        path = REPO_ROOT / "data" / "antbox.duckdb"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


class DBHandle:
    """Unified SQL handle supporting PostgreSQL (psycopg) and local embedded DuckDB."""

    def __init__(self, backend: str, conn: Any):
        self.backend = backend  # "postgresql" | "duckdb"
        self.conn = conn

    def close(self) -> None:
        self.conn.close()


@contextmanager
def get_connection(database_url: Optional[str] = None) -> Iterator[DBHandle]:
    url = database_url or get_database_url()
    if url.startswith("postgresql://") or url.startswith("postgres://"):
        try:
            pg_conn = psycopg.connect(url, row_factory=dict_row, connect_timeout=3)
            handle = DBHandle("postgresql", pg_conn)
            try:
                yield handle
            finally:
                handle.close()
            return
        except Exception as exc:
            logger.warning(f"PostgreSQL unavailable ({exc}); falling back to on-machine DuckDB.")

    db_path = _duckdb_path_from_url(url)
    duck_conn = duckdb.connect(str(db_path))
    handle = DBHandle("duckdb", duck_conn)
    try:
        yield handle
    finally:
        handle.close()


def get_active_backend(database_url: Optional[str] = None) -> str:
    with get_connection(database_url) as db:
        return db.backend


def init_schema(db: DBHandle) -> None:
    if db.backend == "postgresql":
        with db.conn.cursor() as cur:
            cur.execute(PG_SCHEMA_SQL)
        db.conn.commit()
    else:
        db.conn.execute(DUCKDB_SCHEMA_SQL)


def upsert_candidates(
    db: DBHandle,
    profiles: List[CandidateProfile],
    raw_texts: Dict[str, str],
) -> int:
    ph = "%s" if db.backend == "postgresql" else "?"
    cast_json = "::jsonb" if db.backend == "postgresql" else ""
    sql = f"""
    INSERT INTO candidates (
        candidate_id, name, university, program, batch,
        form_cgpa, resume_cgpa, effective_cgpa, city, available_from,
        in_review_queue, overall_confidence, sprint_name, sprint_score, sprint_note,
        profile_json, raw_text
    ) VALUES (
        {ph}, {ph}, {ph}, {ph}, {ph},
        {ph}, {ph}, {ph}, {ph}, {ph},
        {ph}, {ph}, {ph}, {ph}, {ph},
        {ph}{cast_json}, {ph}
    )
    ON CONFLICT (candidate_id) DO UPDATE SET
        name = EXCLUDED.name,
        university = EXCLUDED.university,
        program = EXCLUDED.program,
        batch = EXCLUDED.batch,
        form_cgpa = EXCLUDED.form_cgpa,
        resume_cgpa = EXCLUDED.resume_cgpa,
        effective_cgpa = EXCLUDED.effective_cgpa,
        city = EXCLUDED.city,
        available_from = EXCLUDED.available_from,
        in_review_queue = EXCLUDED.in_review_queue,
        overall_confidence = EXCLUDED.overall_confidence,
        sprint_name = EXCLUDED.sprint_name,
        sprint_score = EXCLUDED.sprint_score,
        sprint_note = EXCLUDED.sprint_note,
        profile_json = EXCLUDED.profile_json,
        raw_text = EXCLUDED.raw_text;
    """
    rows = [
        (
            p.candidate_id,
            p.name,
            p.university,
            p.program,
            p.batch,
            p.form_cgpa,
            p.resume_cgpa,
            p.effective_cgpa,
            p.city,
            p.available_from,
            p.in_review_queue,
            p.overall_confidence,
            p.sprint_name,
            p.sprint_score,
            p.sprint_note,
            p.model_dump_json(),
            raw_texts.get(p.candidate_id, ""),
        )
        for p in profiles
    ]
    if db.backend == "postgresql":
        with db.conn.cursor() as cur:
            cur.executemany(sql, rows)
        db.conn.commit()
    else:
        db.conn.executemany(sql, rows)
    return len(rows)


def expand_onsite_cities(cities: List[str]) -> List[str]:
    expanded: List[str] = []
    for c in cities:
        low = c.strip().lower()
        if low in ONSITE_CITY_ALIASES:
            for alias in ONSITE_CITY_ALIASES[low]:
                if alias not in expanded:
                    expanded.append(alias)
        else:
            cleaned = c.strip()
            if cleaned and cleaned not in expanded:
                expanded.append(cleaned)
    return expanded


def build_eligibility_sql(req: ParsedRequirement, backend: str = "postgresql") -> Tuple[str, List[Any]]:
    """
    Build deterministic SQL WHERE query for hard eligibility (PostgreSQL or DuckDB).
    Applied BEFORE any LLM call. The LLM never decides eligibility.
    """
    ph = "%s" if backend == "postgresql" else "?"
    clauses = ["in_review_queue = FALSE"]
    params: List[Any] = []

    if req.allowed_batches:
        placeholders = ", ".join([ph] * len(req.allowed_batches))
        clauses.append(f"batch IN ({placeholders})")
        params.extend(req.allowed_batches)

    if req.min_cgpa is not None:
        clauses.append(f"effective_cgpa >= {ph}")
        params.append(float(req.min_cgpa))

    if req.start_date:
        clauses.append(f"available_from <= CAST({ph} AS DATE)")
        params.append(req.start_date)

    if req.work_mode == "onsite" and req.onsite_cities:
        expanded = expand_onsite_cities(req.onsite_cities)
        placeholders = ", ".join([ph] * len(expanded))
        clauses.append(f"city IN ({placeholders})")
        params.extend(expanded)

    where_sql = " AND ".join(clauses)
    sql = (
        "SELECT candidate_id, profile_json, raw_text "
        f"FROM candidates WHERE {where_sql} ORDER BY candidate_id ASC"
    )
    return sql, params


def fetch_eligible_candidates(
    db: DBHandle,
    req: ParsedRequirement,
) -> Tuple[List[CandidateProfile], dict, int]:
    """Run hard eligibility SQL query and return eligible profiles, raw texts, and review queue count."""
    sql, params = build_eligibility_sql(req, backend=db.backend)

    if db.backend == "postgresql":
        with db.conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM candidates WHERE in_review_queue = TRUE")
            rq_row = cur.fetchone()
            review_queue_count = int(rq_row["cnt"]) if rq_row else 0
            cur.execute(sql, params)
            rows = cur.fetchall()
            parsed_rows = [(r["profile_json"], r["raw_text"]) for r in rows]
    else:
        rq_row = db.conn.execute("SELECT COUNT(*) FROM candidates WHERE in_review_queue = TRUE").fetchone()
        review_queue_count = int(rq_row[0]) if rq_row else 0
        rows = db.conn.execute(sql, params).fetchall()
        parsed_rows = [(r[1], r[2]) for r in rows]

    profiles: List[CandidateProfile] = []
    raw_texts = {}
    for pdata, rtext in parsed_rows:
        if isinstance(pdata, str):
            pdata = json.loads(pdata)
        prof = CandidateProfile.model_validate(pdata)
        profiles.append(prof)
        raw_texts[prof.candidate_id] = rtext
    return profiles, raw_texts, review_queue_count


def save_run_trace(
    db: DBHandle,
    trace: RunTrace,
    endpoint: str,
    status: str,
    requirement_id: Optional[str] = None,
) -> None:
    ph = "%s" if db.backend == "postgresql" else "?"
    cast_json = "::jsonb" if db.backend == "postgresql" else ""
    sql = f"""
    INSERT INTO run_traces (
        trace_id, endpoint, requirement_id, status,
        tools_called, llm_calls, tokens_in, tokens_out,
        latency_ms, cost_usd, trace_json
    ) VALUES (
        {ph}, {ph}, {ph}, {ph},
        {ph}{cast_json}, {ph}, {ph}, {ph},
        {ph}, {ph}, {ph}{cast_json}
    )
    """
    params = (
        trace.trace_id,
        endpoint,
        requirement_id,
        status,
        json.dumps(trace.tools_called),
        trace.llm_calls,
        trace.tokens_in,
        trace.tokens_out,
        trace.latency_ms,
        trace.cost_usd,
        trace.model_dump_json(),
    )
    if db.backend == "postgresql":
        with db.conn.cursor() as cur:
            cur.execute(sql, params)
        db.conn.commit()
    else:
        db.conn.execute(sql, params)
