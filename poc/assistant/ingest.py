"""Offline ingestion path: policy markdown -> heading-aware chunks -> index.

Only documents whose content hash changed are re-chunked, and documents that
disappeared from the source are removed (tombstoned). If the pinned embedder
or chunker version changes, the whole index is rebuilt.
"""
import hashlib
import json
import re

from . import config


def parse_policy(path):
    raw = path.read_text(encoding="utf-8")
    _, front, body = raw.split("---", 2)
    meta = dict(line.split(": ", 1) for line in front.strip().splitlines())
    return meta, body.strip()


def chunk_document(meta, body, max_words=90):
    """Split on ## headings; long sections are cut into overlapping windows."""
    chunks, title = [], meta["title"]
    for section in re.split(r"\n(?=## )", body):
        lines = section.strip().splitlines()
        heading = lines[0].lstrip("# ").strip()
        text = " ".join(l.strip() for l in lines[1:] if l.strip())
        if not text:
            continue
        words = text.split()
        step = max_words - 15          # ~15-word overlap between windows
        for start in range(0, len(words), step):
            piece = " ".join(words[start:start + max_words])
            chunks.append({
                "id": f"{meta['doc_id']}#{len(chunks) + 1}",
                "doc_id": meta["doc_id"], "title": title, "section": heading,
                "text": piece, "lang": meta["lang"], "country": meta["country"],
                "category": meta["category"], "version": int(meta["version"]),
                "effective_from": meta["effective_from"],
            })
            if start + max_words >= len(words):
                break
    return chunks


def build_index(verbose=True):
    config.STATE_DIR.mkdir(exist_ok=True)
    old = json.loads(config.INDEX_FILE.read_text("utf-8")) if config.INDEX_FILE.exists() else {}
    pins = {"embedder": config.EMBEDDER, "chunker": config.CHUNKER}
    full_rebuild = old.get("pins") != pins
    old_docs = {} if full_rebuild else old.get("docs", {})

    docs, stats = {}, {"unchanged": 0, "updated": 0, "added": 0, "removed": 0}
    for path in sorted(config.POLICY_DIR.glob("*.md")):
        meta, body = parse_policy(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        prev = old_docs.get(meta["doc_id"])
        if prev and prev["hash"] == digest:
            docs[meta["doc_id"]] = prev
            stats["unchanged"] += 1
            continue
        docs[meta["doc_id"]] = {"hash": digest, "version": meta["version"],
                                "chunks": chunk_document(meta, body)}
        stats["updated" if prev else "added"] += 1
    stats["removed"] = len(set(old_docs) - set(docs))

    config.INDEX_FILE.write_text(json.dumps({"pins": pins, "docs": docs}, ensure_ascii=False, indent=1), "utf-8")
    if verbose:
        n = sum(len(d["chunks"]) for d in docs.values())
        mode = "full rebuild (pins changed)" if full_rebuild else "incremental sync"
        print(f"Index: {len(docs)} docs, {n} chunks, {mode}. {stats}. Pins: {pins}")
    return docs


def load_chunks():
    if not config.INDEX_FILE.exists():
        build_index(verbose=False)
    docs = json.loads(config.INDEX_FILE.read_text("utf-8"))["docs"]
    return [c for d in docs.values() for c in d["chunks"]]


if __name__ == "__main__":
    build_index()
