"""Policy lookup: hybrid search over the AP policy's clauses, returning clause IDs to cite.

The policy is chunked by clause (`**AP-3.3 Title.** text`), never by character count, so a
citation always points at one whole rule. Each search runs two rankings in Postgres:
full-text (exact words like "IGST", "GRN") and pgvector cosine similarity on local
bge-small embeddings (paraphrases like "billed more than ordered"). They are merged with
reciprocal rank fusion, which needs no score calibration between the two.
"""

import re
from functools import lru_cache
from pathlib import Path

import psycopg

POLICY = Path(__file__).resolve().parents[2] / "data" / "policy.md"
MODEL = "BAAI/bge-small-en-v1.5"  # 384 dims, ~130 MB ONNX, runs on CPU
DIM = 384
RRF_K = 60  # standard constant: dampens the advantage of rank 1 over rank 2
CLAUSE = re.compile(r"^\*\*(AP-\d+\.\d+) ([^*]+?)\.\*\* (.+)$", re.M)


def parse_policy(text: str) -> list[dict]:
    return [{"id": m[1], "title": m[2], "body": m[3].strip()} for m in CLAUSE.finditer(text)]


@lru_cache(maxsize=1)
def _embedder():
    from fastembed import TextEmbedding  # heavy import: only when embedding is needed

    return TextEmbedding(MODEL)


def embed(texts: list[str]) -> list[list[float]]:
    return [v.tolist() for v in _embedder().embed(texts)]


def embed_query(q: str) -> list[float]:
    # bge models are trained with this prefix on the query side only.
    return embed([f"Represent this sentence for searching relevant passages: {q}"])[0]


def index_policy(conn: psycopg.Connection, path: Path = POLICY) -> int:
    """(Re)build the clause index when the policy text changed. Returns clauses indexed."""
    clauses = parse_policy(path.read_text())
    current = conn.execute("SELECT id, title, body FROM policy_clauses ORDER BY id").fetchall()
    if sorted(clauses, key=lambda c: c["id"]) == current:
        return 0
    vectors = embed([f"{c['title']}. {c['body']}" for c in clauses])
    with conn.transaction():
        conn.execute("DELETE FROM policy_clauses")
        for c, v in zip(clauses, vectors, strict=True):
            conn.execute("INSERT INTO policy_clauses (id, title, body, embedding)"
                         " VALUES (%s, %s, %s, %s::vector)", (c["id"], c["title"], c["body"],
                                                              str(v)))
    return len(clauses)


def search(conn: psycopg.Connection, query: str, k: int = 4) -> list[dict]:
    """Top-k clauses for the query: [{id, title, body, score}], best first."""
    rows = conn.execute("""
        WITH fts AS (
            SELECT id, row_number() OVER (ORDER BY ts_rank_cd(tsv, q) DESC) AS r
            FROM policy_clauses, websearch_to_tsquery('english', %(q)s) q
            WHERE tsv @@ q LIMIT 20
        ), vec AS (
            SELECT id, row_number() OVER (ORDER BY embedding <=> %(v)s::vector) AS r
            FROM policy_clauses ORDER BY embedding <=> %(v)s::vector LIMIT 20
        )
        SELECT p.id, p.title, p.body,
               coalesce(1.0 / (%(k)s + fts.r), 0) + coalesce(1.0 / (%(k)s + vec.r), 0) AS score
        FROM policy_clauses p
        LEFT JOIN fts USING (id) LEFT JOIN vec USING (id)
        WHERE fts.id IS NOT NULL OR vec.id IS NOT NULL
        ORDER BY score DESC, p.id LIMIT %(n)s""",
        {"q": query, "v": str(embed_query(query)), "k": RRF_K, "n": k}).fetchall()
    return [{**r, "score": round(float(r["score"]), 4)} for r in rows]


def get_clauses(conn: psycopg.Connection, ids: list[str]) -> list[dict]:
    return conn.execute("SELECT id, title, body FROM policy_clauses WHERE id = ANY(%s)"
                        " ORDER BY id", (ids,)).fetchall()
