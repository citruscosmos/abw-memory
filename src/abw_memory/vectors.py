"""Optional vector search and reranking, run with onnxruntime (no torch).

Install with ``uv sync --extra vector``. Without those packages, or with
``AMEM_VECTOR=off``, search uses the full-text index only.

Vectors are kept in ``.index/vectors.db``, keyed by a hash of the text and the
model, so rebuilding the main index does not recompute them.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

EMBED_REPO = os.environ.get("AMEM_EMBED_MODEL", "sirasagi62/ruri-v3-30m-ONNX")
# The default models are pinned to a commit, so that a change at the hub does not change what runs here.
EMBED_REVISION = os.environ.get("AMEM_EMBED_REVISION") or (
    None if "AMEM_EMBED_MODEL" in os.environ else "cdf9391f1ff2198daa8f63f7ccf97d7b3e7415a0")
EMBED_FILE = os.environ.get("AMEM_EMBED_FILE", "onnx/model.onnx")
QUERY_PREFIX, DOC_PREFIX = "検索クエリ: ", "検索文書: "  # ruri-v3
RERANK_REPO = os.environ.get("AMEM_RERANK_MODEL", "hotchpotch/japanese-reranker-xsmall-v2")
RERANK_REVISION = os.environ.get("AMEM_RERANK_REVISION") or (
    None if "AMEM_RERANK_MODEL" in os.environ else "de99fd2f16c7b5df1df1bcc1d9ad2c16d88ce93a")
RERANK_FILE = os.environ.get("AMEM_RERANK_FILE", "onnx/model_qint8_avx2.onnx")
MAX_TOKENS = 512
# The reranker reads the query and one record together. Records go one at a time: in a batch every pair is padded
# to the longest one, which made reranking 20 records about twice as slow (2026-12-10, 4-core CPU).
RERANK_MAX_TOKENS = int(os.environ.get("AMEM_RERANK_MAX_TOKENS", "512"))
RERANK_BATCH = int(os.environ.get("AMEM_RERANK_BATCH", "1"))


def available() -> bool:
    if os.environ.get("AMEM_VECTOR", "").lower() in ("off", "0", "no"):
        return False
    try:
        import huggingface_hub  # noqa: F401
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
        import tokenizers  # noqa: F401
    except ImportError:
        return False
    return True


def _load(repo: str, revision: str | None, file: str, max_tokens: int = MAX_TOKENS):
    import onnxruntime as ort
    from huggingface_hub import hf_hub_download
    from tokenizers import Tokenizer

    def get(name: str) -> str:
        try:  # the local copy first: no request to the hub when the model is already here
            return hf_hub_download(repo, name, revision=revision, local_files_only=True)
        except Exception:
            return hf_hub_download(repo, name, revision=revision)

    tok = Tokenizer.from_file(get("tokenizer.json"))
    tok.enable_truncation(max_tokens)
    sess = ort.InferenceSession(get(file), providers=["CPUExecutionProvider"])
    return tok, sess, {i.name for i in sess.get_inputs()}


def _batch(tok, names, items):
    import numpy as np

    enc = tok.encode_batch(items)
    n = max(len(e.ids) for e in enc)
    ids = np.zeros((len(enc), n), dtype=np.int64)
    mask = np.zeros_like(ids)
    for i, e in enumerate(enc):
        ids[i, : len(e.ids)] = e.ids
        mask[i, : len(e.ids)] = 1
    feed = {"input_ids": ids, "attention_mask": mask}
    if "token_type_ids" in names:
        feed["token_type_ids"] = np.zeros_like(ids)
    return feed, mask


class Embedder:
    """Mean-pooled, normalized sentence vectors."""

    def __init__(self, repo: str = EMBED_REPO, file: str = EMBED_FILE):
        self.name = f"{repo}:{file}"
        self.tok, self.sess, self.names = _load(repo, EMBED_REVISION if repo == EMBED_REPO else None, file)

    def embed(self, texts: list[str], batch: int = 16):
        import numpy as np

        out = []
        for i in range(0, len(texts), batch):
            feed, mask = _batch(self.tok, self.names, texts[i : i + batch])
            h = self.sess.run(None, feed)[0]
            m = mask[..., None].astype(h.dtype)
            v = (h * m).sum(1) / np.maximum(m.sum(1), 1)
            out.append(v / np.linalg.norm(v, axis=1, keepdims=True))
        return np.vstack(out).astype("float32") if out else np.zeros((0, 1), dtype="float32")


class Reranker:
    def __init__(self, repo: str = RERANK_REPO, file: str = RERANK_FILE):
        self.tok, self.sess, self.names = _load(repo, RERANK_REVISION if repo == RERANK_REPO else None, file, RERANK_MAX_TOKENS)

    def scores(self, query: str, docs: list[str], batch: int = RERANK_BATCH) -> list[float]:
        out: list[float] = []
        for i in range(0, len(docs), batch):
            feed, _ = _batch(self.tok, self.names, [(query, d) for d in docs[i : i + batch]])
            out += self.sess.run(None, feed)[0].reshape(-1).tolist()
        return out


class VectorStore:
    """record id -> vector of its text, cached by (model, text hash)."""

    def __init__(self, index_dir: Path, embedder):
        self.embedder = embedder
        self.conn = sqlite3.connect(index_dir / "vectors.db")
        self.conn.execute("CREATE TABLE IF NOT EXISTS vec(record_id TEXT, model TEXT, hash TEXT, v BLOB, "
                          "PRIMARY KEY(record_id, model))")

    @staticmethod
    def _hash(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    def matrix(self, texts: dict[str, str]):
        """Vectors for the given records (embedding the ones that are new or changed)."""
        import numpy as np

        model = self.embedder.name
        have = {r[0]: (r[1], r[2]) for r in self.conn.execute("SELECT record_id, hash, v FROM vec WHERE model=?", (model,))}
        todo = [rid for rid, t in texts.items() if rid not in have or have[rid][0] != self._hash(t)]
        if todo:
            vs = self.embedder.embed([DOC_PREFIX + texts[r] for r in todo])
            self.conn.executemany("INSERT OR REPLACE INTO vec VALUES(?,?,?,?)",
                                  [(r, model, self._hash(texts[r]), v.tobytes()) for r, v in zip(todo, vs)])
            self.conn.commit()
            for r, v in zip(todo, vs):
                have[r] = (self._hash(texts[r]), v.tobytes())
        ids = list(texts)
        return ids, np.vstack([np.frombuffer(have[r][1], dtype="float32") for r in ids]) if ids else None

    def query(self, text: str):
        return self.embedder.embed([QUERY_PREFIX + text])[0]


def rrf(*rankings: list[str], k: int = 60) -> list[str]:
    score: dict[str, float] = {}
    for rk in rankings:
        for i, d in enumerate(rk):
            score[d] = score.get(d, 0.0) + 1 / (k + i + 1)
    return sorted(score, key=lambda d: -score[d])
