import csv
import json
import re
from pathlib import Path
import chromadb
from rank_bm25 import BM25Okapi
from sentence_transformers import CrossEncoder

DB_PATH = "./chroma_db_v2"
BM25_CACHE = Path("./bm25_corpus.json")
COLLECTION_NAME = "meridian_v2"
DATE_RE = re.compile(r"(?:effective|updated|date)[:\s]+(\d{4}-\d{2}-\d{2})", re.I)

_reranker = None


def get_reranker() -> CrossEncoder:
    global _reranker
    if _reranker is None:
        _reranker = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")
    return _reranker


def tokenize(text: str) -> list[str]:
    """Keep exact alphanumeric SKUs like MS-VLV-0200 intact as single tokens."""
    return re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)*", text.lower())


def parse_markdown_sections(path: Path) -> list[dict]:
    """Split on headings, keep Markdown tables intact, prepend context header."""
    text = path.read_text(encoding="utf-8")
    date_match = DATE_RE.search(text)
    effective_date = date_match.group(1) if date_match else "2020-01-01"

    title = path.stem.replace("_", " ").title()
    sections = []
    cur_heading = "Overview"
    cur_lines = []

    def flush():
        body = "\n".join(cur_lines).strip()
        if not body:
            return
        header = (
            f"[Document: {path.name} | Title: {title} | "
            f"Section: {cur_heading} | Effective: {effective_date}]"
        )
        sections.append({
            "source": path.name,
            "section": cur_heading,
            "effective_date": effective_date,
            "text": f"{header}\n{body}",
        })

    for line in text.splitlines():
        if line.startswith("# "):
            title = line.lstrip("# ").strip()
            continue
        if line.startswith("## ") or line.startswith("### "):
            flush()
            cur_heading = line.lstrip("# ").strip()
            cur_lines = []
        else:
            cur_lines.append(line)
    flush()
    return sections


def parse_catalog(catalog_path: Path) -> list[dict]:
    """Index catalog.csv rows so exact SKU lookups succeed."""
    if not catalog_path.exists():
        return []
    chunks = []
    with open(catalog_path, encoding="utf-8", newline="") as f:
        for i, row in enumerate(csv.DictReader(f), start=1):
            sku = (row.get("sku") or "").strip()
            body = " | ".join(f"{k}: {v}" for k, v in row.items())
            header = f"[Document: catalog.csv | Section: {sku or f'row-{i}'} | Effective: 2026-01-01]"
            chunks.append({
                "source": "catalog.csv",
                "section": sku or f"row-{i}",
                "effective_date": "2026-01-01",
                "text": f"{header}\n{body}",
            })
    return chunks


def get_collection(db_path: str = DB_PATH):
    client = chromadb.PersistentClient(path=db_path)
    return client.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )


def ingest_v2(
    policies_dir: str = "D:/policies",
    catalog_path: str = "D:/catalog.csv",
    db_path: str = DB_PATH,
) -> tuple[int, int]:
    """Idempotent ingestion of policies/*.md and optional catalog.csv."""
    pdir = Path(policies_dir)
    md_files = sorted(pdir.glob("*.md"))
    if not md_files:
        raise FileNotFoundError(f"No .md files found in {pdir.resolve()}")

    col = get_collection(db_path)
    all_docs = []

    for path in md_files:
        chunks = parse_markdown_sections(path)
        col.delete(where={"source": path.name})
        ids, texts, metas = [], [], []
        for idx, ch in enumerate(chunks, start=1):
            cid = f"{path.name}#{idx}"
            ids.append(cid)
            texts.append(ch["text"])
            meta = {
                "source": ch["source"],
                "section": ch["section"],
                "effective_date": ch["effective_date"],
            }
            metas.append(meta)
            all_docs.append({"id": cid, "text": ch["text"], **meta})
        if ids:
            col.upsert(ids=ids, documents=texts, metadatas=metas)

    cat_file = Path(catalog_path)
    cat_chunks = parse_catalog(cat_file)
    if cat_chunks:
        col.delete(where={"source": "catalog.csv"})
        ids, texts, metas = [], [], []
        for ch in cat_chunks:
            cid = f"catalog.csv#{ch['section']}"
            ids.append(cid)
            texts.append(ch["text"])
            meta = {
                "source": ch["source"],
                "section": ch["section"],
                "effective_date": ch["effective_date"],
            }
            metas.append(meta)
            all_docs.append({"id": cid, "text": ch["text"], **meta})
        col.upsert(ids=ids, documents=texts, metadatas=metas)

    BM25_CACHE.write_text(json.dumps(all_docs, indent=2), encoding="utf-8")
    return len(md_files) + (1 if cat_chunks else 0), col.count()


def retrieve_v2(
    query: str,
    k: int = 5,
    use_hybrid: bool = True,
    use_rerank: bool = True,
    prefer_latest: bool = True,
    db_path: str = DB_PATH,
) -> list[dict]:
    col = get_collection(db_path)
    if col.count() == 0:
        return []

    pool_k = min(20 if use_rerank else k, col.count())

    # 1. Dense vector search
    res = col.query(
        query_texts=[query],
        n_results=pool_k,
        include=["documents", "metadatas", "distances"],
    )
    dense_hits = {}
    dense_order = []
    for cid, text, meta, dist in zip(
        res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0]
    ):
        dense_order.append(cid)
        dense_hits[cid] = {
            "id": cid,
            "text": text,
            "source": meta["source"],
            "section": meta["section"],
            "effective_date": meta.get("effective_date", "2020-01-01"),
            "score": round(1.0 - dist, 4),
        }

    # 2. Hybrid: BM25 + Reciprocal Rank Fusion (RRF)
    if use_hybrid and BM25_CACHE.exists():
        corpus = json.loads(BM25_CACHE.read_text(encoding="utf-8"))
        bm25 = BM25Okapi([tokenize(d["text"]) for d in corpus])
        scores = bm25.get_scores(tokenize(query))
        bm25_ranked = sorted(zip(corpus, scores), key=lambda x: x[1], reverse=True)[:pool_k]

        rrf_scores = {}
        by_id = dict(dense_hits)
        for rank, cid in enumerate(dense_order, start=1):
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (60 + rank)
        for rank, (doc, sc) in enumerate(bm25_ranked, start=1):
            if sc <= 0:
                continue
            cid = doc["id"]
            by_id[cid] = doc
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + 1.0 / (60 + rank)

        candidates = [
            {**by_id[cid], "score": round(sc, 5)}
            for cid, sc in sorted(rrf_scores.items(), key=lambda x: x[1], reverse=True)[:pool_k]
        ]
    else:
        candidates = [dense_hits[cid] for cid in dense_order[:pool_k]]

    # 3. Cross-encoder reranking (20 -> k)
    if use_rerank and candidates:
        reranker = get_reranker()
        pairs = [(query, c["text"]) for c in candidates]
        ce_scores = reranker.predict(pairs)
        for c, sc in zip(candidates, ce_scores):
            c["score"] = round(float(sc), 4)
        candidates.sort(key=lambda x: x["score"], reverse=True)

    top = candidates[:k]

    # 4. Prefer newer effective_date among top results
    if prefer_latest and top:
        top.sort(key=lambda x: (x["effective_date"], x["score"]), reverse=True)

    return top