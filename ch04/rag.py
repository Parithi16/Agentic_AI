from pathlib import Path
import chromadb

DB_PATH = "./chroma_db"
COLLECTION_NAME = "meridian_policies"


def chunk_text(text: str, chunk_size: int = 500, overlap: int = 50) -> list[str]:
    """Split text into fixed-size word chunks (~500 tokens, 50 overlap)."""
    words = text.split()
    if not words:
        return []
    chunks = []
    step = max(1, chunk_size - overlap)
    for start in range(0, len(words), step):
        piece = " ".join(words[start : start + chunk_size])
        chunks.append(piece)
        if start + chunk_size >= len(words):
            break
    return chunks


def get_collection(db_path: str = DB_PATH):
    client = chromadb.PersistentClient(path=db_path)
    return client.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )


def ingest_policies(policies_dir: str = "policies", db_path: str = DB_PATH) -> tuple[int, int]:
    """Load *.md files, chunk, and upsert into Chroma without creating duplicates."""
    pdir = Path(policies_dir)
    files = sorted(pdir.glob("*.md"))
    if not files:
        raise FileNotFoundError(f"No .md files found in {pdir.resolve()}")

    col = get_collection(db_path)
    total_chunks = 0

    for path in files:
        text = path.read_text(encoding="utf-8")
        chunks = chunk_text(text, chunk_size=500, overlap=50)
        if not chunks:
            continue

        # Remove old chunks for this file so shrinking a file leaves no orphans
        col.delete(where={"source": path.name})

        ids = [f"{path.name}#{i}" for i in range(1, len(chunks) + 1)]
        metadatas = [{"source": path.name, "chunk": i} for i in range(1, len(chunks) + 1)]

        col.upsert(ids=ids, documents=chunks, metadatas=metadatas)
        total_chunks += len(chunks)

    return len(files), col.count()


def retrieve(question: str, k: int = 4, db_path: str = DB_PATH) -> list[dict]:
    """Fetch top-k chunks and their cosine similarity scores."""
    col = get_collection(db_path)
    if col.count() == 0:
        return []

    res = col.query(
        query_texts=[question],
        n_results=min(k, col.count()),
        include=["documents", "metadatas", "distances"],
    )

    hits = []
    for doc_id, text, meta, dist in zip(
        res["ids"][0], res["documents"][0], res["metadatas"][0], res["distances"][0]
    ):
        hits.append({
            "id": doc_id,
            "source": meta["source"],
            "chunk": meta["chunk"],
            "score": round(1.0 - dist, 4),  
            "text": text,
        })
    return hits