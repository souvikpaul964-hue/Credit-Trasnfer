"""Semantic comparison: lazy Sentence-BERT with labelled lexical fallback.

Never fabricate model output. The active method is always disclosed.
"""
from __future__ import annotations

import re
import threading
from difflib import SequenceMatcher
from typing import Any, Optional, Sequence

_model = None
_model_lock = threading.Lock()
_load_error: Optional[str] = None
_model_name = "all-MiniLM-L6-v2"


def _try_load_model():
    global _model, _load_error
    with _model_lock:
        if _load_error == "forced lexical mode":
            # Tests/configuration explicitly disabled embeddings: never load
            # weights behind their back (mirrors the _embed_many guard).
            return None
        if _model is not None:
            return _model
        try:
            from sentence_transformers import SentenceTransformer

            _model = SentenceTransformer(_model_name)
            _load_error = None
        except Exception as exc:  # pragma: no cover - environment dependent
            _model = None
            _load_error = f"{type(exc).__name__}: {exc}"
        return _model


def _spec_available() -> bool:
    """True when sentence_transformers is importable (no weights loaded)."""
    try:
        import importlib.util

        return importlib.util.find_spec("sentence_transformers") is not None
    except Exception:
        return False


def peek_model_status() -> dict[str, Any]:
    """Report the semantic method WITHOUT loading any model (Phase 3 §7).

    Dashboard/metadata paths must never pay SBERT weight-loading (~15s) just
    to label a method. ``semantic_method`` here is the method the next real
    comparison WOULD use: loaded model if present, else predicted from
    import availability / recorded load failure / forced-lexical mode.
    ``model_loaded`` distinguishes predicted from actually-loaded.
    """
    if _model is not None:
        return {
            "semantic_method": "sentence-transformers",
            "model_name": _model_name,
            "model_available": True,
            "model_loaded": True,
            "sbert_import_error": _load_error,
        }
    if _load_error and _load_error != "forced lexical mode":
        return {
            "semantic_method": "lexical_baseline",
            "model_name": None,
            "model_available": False,
            "model_loaded": False,
            "sbert_import_error": _load_error,
        }
    if _load_error == "forced lexical mode":
        return {
            "semantic_method": "lexical_baseline",
            "model_name": None,
            "model_available": False,
            "model_loaded": False,
            "sbert_import_error": _load_error,
        }
    if _spec_available():
        return {
            "semantic_method": "sentence-transformers",
            "model_name": _model_name,
            "model_available": False,
            "model_loaded": False,
            "sbert_import_error": None,
        }
    return {
        "semantic_method": "lexical_baseline",
        "model_name": None,
        "model_available": False,
        "model_loaded": False,
        "sbert_import_error": None,
    }


def model_status(probe: bool = False) -> dict[str, Any]:
    """Semantic status. Default: peek only (never loads weights).

    Pass ``probe=True`` only from paths that genuinely need the model
    loaded before reporting (real comparisons load lazily themselves).
    """
    if probe and _model is None and _load_error is None:
        _try_load_model()
    return peek_model_status()


def force_lexical_mode() -> None:  # used by tests
    global _model, _load_error
    _model = None
    _load_error = "forced lexical mode"


# Embedding cache (Phase 3 final): identical texts under the same model are
# encoded once per process. Bounded; cleared wholesale when full (same
# policy as _COMPARE_CACHE). Keyed by (model_name, text) — model identity is
# part of cache identity, and curriculum texts carry no case/student data,
# so cross-case reuse cannot leak personal academic information.
_EMBED_CACHE: dict[tuple[str, str], list[float]] = {}
_EMBED_CACHE_MAX = 8192


def _embed_many(items: list[str]) -> dict[str, Any]:
    """Encode uncached texts in ONE batched model call; populate the cache."""
    if _load_error == "forced lexical mode":
        return {
            "status": "insufficient_evidence",
            "method": "lexical_baseline",
            "model_name": None,
            "vectors": None,
            "explanation": "Forced lexical mode: embeddings disabled by configuration.",
        }
    model = _try_load_model()
    if model is None:
        return {
            "status": "insufficient_evidence",
            "method": "lexical_baseline",
            "model_name": None,
            "vectors": None,
            "explanation": (
                "Sentence-BERT is unavailable, so no embedding vectors exist. "
                "The lexical baseline is not a cosine and is never substituted for one."
            ),
        }
    try:
        embeddings = model.encode(items)
    except Exception as exc:
        return {
            "status": "insufficient_evidence",
            "method": "sentence-transformers",
            "model_name": _model_name,
            "vectors": None,
            "explanation": f"Embedding failed: {type(exc).__name__}: {exc}",
        }
    vectors = [[float(c) for c in row] for row in embeddings]
    for text, vec in zip(items, vectors):
        if len(_EMBED_CACHE) >= _EMBED_CACHE_MAX:
            _EMBED_CACHE.clear()
        _EMBED_CACHE[(_model_name, text)] = vec
    return {
        "status": "ok",
        "method": "sentence-transformers",
        "model_name": _model_name,
        "vectors": vectors,
    }


def embed_texts(texts: Sequence[str]) -> dict[str, Any]:
    """Public accessor for the embedding vectors behind Equation 2.

    Contains NO formula logic: the cosine is computed by
    ``app.engines.equations.cosine_similarity``. This only exposes the raw
    vectors (and the disclosed method) so an independent verifier can
    re-compute the Equation 2 arithmetic from the same inputs.
    """
    items = [(t or "").strip() for t in texts]
    if not items or any(not t for t in items):
        return {
            "status": "insufficient_evidence",
            "method": None,
            "model_name": None,
            "vectors": None,
            "explanation": "Empty text cannot be embedded; no vector is fabricated.",
        }
    missing = [t for t in dict.fromkeys(items) if (_model_name, t) not in _EMBED_CACHE]
    if missing:
        encoded = _embed_many(missing)
        if encoded["status"] != "ok":
            return {
                "status": "insufficient_evidence",
                "method": encoded.get("method"),
                "model_name": encoded.get("model_name"),
                "vectors": None,
                "explanation": encoded.get("explanation"),
            }
    vectors = [_EMBED_CACHE[(_model_name, t)] for t in items]
    return {
        "status": "ok",
        "method": "sentence-transformers",
        "model_name": _model_name,
        "vectors": vectors,
        "dimensions": [len(v) for v in vectors],
        "explanation": (
            f"Raw {_model_name} embeddings. The cosine of these vectors is "
            "Equation 2; no similarity value is produced here."
        ),
    }


def compare_texts_batch(pairs: Sequence[tuple[Optional[str], Optional[str]]]) -> list[dict[str, Any]]:
    """Batched compare_texts (Phase 3 final): encode every unique text once,
    then compute Eq.2 cosines per pair. Results mirror ``compare_texts``
    (status/method/raw_cosine/bounded_score/explanation/steps) so callers
    cannot tell which path produced them. Empty pairs stay
    insufficient_evidence — no similarity is fabricated."""
    unique_texts: list[str] = []
    seen: set[str] = set()
    for a, b in pairs:
        for t in ((a or "").strip(), (b or "").strip()):
            if t and t not in seen:
                seen.add(t)
                unique_texts.append(t)
    vectors: dict[str, list[float]] = {}
    method = None
    if unique_texts:
        missing = [t for t in unique_texts if (_model_name, t) not in _EMBED_CACHE]
        if missing:
            encoded = _embed_many(missing)
            method = encoded.get("method")
            if encoded["status"] != "ok":
                # Honest lexical fallback per pair (labelled, never SBERT).
                return [compare_texts(a, b, force_method="lexical") for a, b in pairs]
        vectors = {t: _EMBED_CACHE[(_model_name, t)] for t in unique_texts}
        method = "sentence-transformers"
    out: list[dict[str, Any]] = []
    for a, b in pairs:
        sa, sb = (a or "").strip(), (b or "").strip()
        if not sa or not sb:
            out.append({
                "status": "insufficient_evidence", "method": None,
                "raw_cosine": None, "bounded_score": None,
                "explanation": "Source or target text is empty; no similarity is fabricated.",
                "steps": [],
            })
            continue
        if method != "sentence-transformers":
            out.append(compare_texts(sa, sb, force_method="lexical"))
            continue
        from app.engines.equations import cosine_similarity, normalize_cosine

        cos_r = cosine_similarity(vectors[sa], vectors[sb])
        if cos_r.status.value != "ok":
            out.append({
                "status": "insufficient_evidence", "method": "sentence-transformers",
                "model_name": _model_name, "raw_cosine": None, "bounded_score": None,
                "explanation": cos_r.explanation, "steps": cos_r.steps,
            })
            continue
        bound = normalize_cosine(float(cos_r.value))
        out.append({
            "status": "ok", "method": "sentence-transformers",
            "model_name": _model_name, "raw_cosine": float(cos_r.value),
            "bounded_score": float(bound.value),
            "explanation": (
                "Cosine similarity of Sentence-BERT embeddings. "
                "Bounded score = clip((cosine+1)/2,0,1) — not a probability."
            ),
            "steps": cos_r.steps + bound.steps,
        })
    return out


def _clean(text: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower())


from functools import lru_cache


@lru_cache(maxsize=8192)
def _lexical_similarity_cached(ca: str, cb: str) -> float:
    if not ca and not cb:
        return 0.0
    return SequenceMatcher(None, ca, cb).ratio()


def lexical_similarity(a: Optional[str], b: Optional[str]) -> float:
    """Documented lexical baseline in [0,1] (memoised pure function)."""
    return _lexical_similarity_cached(_clean(a), _clean(b))


_COMPARE_CACHE: dict[tuple, dict[str, Any]] = {}
_COMPARE_CACHE_MAX = 4096


def compare_texts(
    source_text: Optional[str],
    target_text: Optional[str],
    force_method: Optional[str] = None,
) -> dict[str, Any]:
    """Memoised compare (Phase 3 §7): identical text pairs under the same
    mode token (model loaded / load error) never recompute embeddings."""
    src_key = (source_text or "").strip()
    tgt_key = (target_text or "").strip()
    token = (_model is not None, _load_error)
    key = (src_key, tgt_key, force_method, token)
    hit = _COMPARE_CACHE.get(key)
    if hit is not None:
        copied = dict(hit)
        copied["steps"] = list(hit.get("steps") or [])
        return copied
    result = _compare_texts_uncached(source_text, target_text, force_method)
    # Only cache when the mode token is still accurate post-computation
    # (a first-time load may have flipped _model/_load_error mid-call).
    if (_model is not None, _load_error) == token or result.get("method") == "lexical_baseline":
        if len(_COMPARE_CACHE) >= _COMPARE_CACHE_MAX:
            _COMPARE_CACHE.clear()
        stored = dict(result)
        stored["steps"] = list(result.get("steps") or [])
        _COMPARE_CACHE[key] = stored
    return result


def _compare_texts_uncached(
    source_text: Optional[str],
    target_text: Optional[str],
    force_method: Optional[str] = None,
) -> dict[str, Any]:
    """Return raw cosine (if SBERT), bounded score, method label, and steps."""
    src = (source_text or "").strip()
    tgt = (target_text or "").strip()
    if not src or not tgt:
        return {
            "status": "insufficient_evidence",
            "method": None,
            "raw_cosine": None,
            "bounded_score": None,
            "explanation": "Source or target text is empty; no similarity is fabricated.",
            "steps": [],
        }

    use_sbert = force_method != "lexical"
    model = _try_load_model() if use_sbert else None

    if model is not None:
        try:
            import numpy as np

            from app.engines.equations import cosine_similarity, normalize_cosine

            emb = model.encode([src, tgt])
            cos_r = cosine_similarity(emb[0].tolist(), emb[1].tolist())
            if cos_r.status.value != "ok":
                return {
                    "status": "insufficient_evidence",
                    "method": "sentence-transformers",
                    "raw_cosine": None,
                    "bounded_score": None,
                    "explanation": cos_r.explanation,
                    "steps": cos_r.steps,
                }
            raw = float(cos_r.value)
            bound = normalize_cosine(raw)
            return {
                "status": "ok",
                "method": "sentence-transformers",
                "model_name": _model_name,
                "raw_cosine": raw,
                "bounded_score": float(bound.value),
                "explanation": (
                    "Cosine similarity of Sentence-BERT embeddings. "
                    "Bounded score = clip((cosine+1)/2,0,1) — not a probability."
                ),
                "steps": cos_r.steps + bound.steps,
            }
        except Exception as exc:
            _load_error = f"{type(exc).__name__}: {exc}"

    score = lexical_similarity(src, tgt)
    return {
        "status": "ok",
        "method": "lexical_baseline",
        "model_name": None,
        "raw_cosine": None,
        "bounded_score": round(score, 6),
        "explanation": (
            "Lexical baseline (difflib sequence ratio on normalised text). "
            "NOT Sentence-BERT output. Coarse signal only."
        ),
        "steps": [
            "method = lexical_baseline (Sentence-BERT unavailable or disabled)",
            f"SequenceMatcher.ratio = {score}",
        ],
    }
