import hashlib
import json
import math
import re
from collections import Counter
from typing import Dict, List, Optional, Tuple
from sqlalchemy.orm import Session

from app.models import RagChunk, RagDocument, User

INDUSTRY_KEYWORDS = {
    "化工": ["反应釜", "化工", "压力", "酸碱", "液位"],
    "温控工艺": ["温度", "恒温", "加热", "NTC", "PID", "散热", "风扇", "滞环"],
    "运动控制": ["电机", "PWM", "步进", "伺服", "转速"],
    "安全联锁": ["急停", "报警", "保护", "切断", "继电器", "超温"],
    "硬件规范": ["GPIO", "ESP32", "ADC", "MicroPython", "引脚", "固件", "BLE", "板卡"],
    "能源电力": ["电压", "电流", "光伏", "电池", "储能"],
}

SHORT_DOC_HIDE_THRESHOLD = 90
MAX_RESTRICTED_PREFIX_LEN = 80
LOCAL_VECTOR_DIM = 256


def extract_industry_tags(text: str, extra_tags: Optional[List[str]] = None) -> List[str]:
    tags = set(t.strip() for t in (extra_tags or []) if t and t.strip())
    low = text.lower()
    for tag, keywords in INDUSTRY_KEYWORDS.items():
        if any(k.lower() in low for k in keywords):
            tags.add(tag)
    if not tags:
        tags.add("通用工业控制")
    return sorted(tags)


def make_restricted_snippet(content: str, _query: str = "", max_len: int = MAX_RESTRICTED_PREFIX_LEN) -> str:
    """Anti-stitching restricted snippet for Contributor (A).

    Always returns a deterministic fixed prefix (<= min(80, len // 3)), never sliding
    around query terms, and completely hides short documents (< 90 chars).
    """
    clean = " ".join((content or "").split())
    if not clean:
        return ""
    if len(clean) < SHORT_DOC_HIDE_THRESHOLD:
        return "[短文档已受限隐藏，仅展示标题与元数据，完整原文仅管理员可访问]"
    cap = min(max_len, len(clean) // 3)
    return clean[:cap] + "...[受限固定前缀，完整原文仅管理员可访问]"


def tokenize_mixed(text: str) -> List[str]:
    """Tokenize mixed Chinese/English technical text into English words + CJK unigrams & bigrams."""
    low = (text or "").lower()
    tokens: List[str] = []
    # English / numeric identifiers (e.g. gpio12, esp32, pwm, 1000ms)
    for w in re.findall(r"[a-z0-9_]+", low):
        if len(w) >= 2:
            tokens.append(w)
    # Chinese character runs -> unigrams + bigrams for strong semantic/partial recall
    for run in re.findall(r"[\u4e00-\u9fff]+", low):
        if len(run) == 1:
            tokens.append(run)
        else:
            for ch in run:
                tokens.append(ch)
            for i in range(len(run) - 1):
                tokens.append(run[i : i + 2])
    return tokens


def compute_local_dense_vector(text: str, dim: int = LOCAL_VECTOR_DIM) -> List[float]:
    """Deterministic zero-dependency L2-normalized signed feature-hashing vector (256-dim)."""
    tokens = tokenize_mixed(text)
    if not tokens:
        return [0.0] * dim
    vec = [0.0] * dim
    tf = Counter(tokens)
    for tok, cnt in tf.items():
        digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest, "little")
        idx = val % dim
        sign = 1.0 if ((val >> 16) & 1) == 0 else -1.0
        # Sublinear TF weighting, higher weight on bigrams & technical identifiers
        weight = (1.0 + math.log(cnt)) * (1.4 if len(tok) >= 2 else 0.7)
        vec[idx] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [round(v / norm, 5) for v in vec]
    return vec


def cosine_similarity(v1: List[float], v2: List[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    return sum(a * b for a, b in zip(v1, v2))


def split_text_chunks(text: str, chunk_size: int = 400, overlap: int = 60) -> List[str]:
    raw = (text or "").strip()
    if not raw:
        return []
    sections = [s.strip() for s in re.split(r"\n{2,}", raw) if s.strip()]
    chunks: List[str] = []
    buf = ""
    for sec in sections:
        if len(buf) + len(sec) + 2 <= chunk_size:
            buf = f"{buf}\n\n{sec}".strip() if buf else sec
        else:
            if buf:
                chunks.append(buf)
            if len(sec) <= chunk_size:
                buf = sec
            else:
                step = max(1, chunk_size - overlap)
                for start in range(0, len(sec), step):
                    piece = sec[start : start + chunk_size].strip()
                    if piece:
                        chunks.append(piece)
                buf = ""
    if buf:
        chunks.append(buf)
    return chunks or [raw[:chunk_size]]


def index_document_chunks(db: Session, doc: RagDocument):
    """Chunk a document and populate real BM25 term frequencies + L2-normalized dense vectors."""
    db.query(RagChunk).filter(RagChunk.doc_id == doc.id).delete(synchronize_session=False)
    pieces = split_text_chunks(doc.content_text)
    header_ctx = f"{doc.title} {doc.board} {doc.firmware} {doc.industry_tags_json}"
    for idx, piece in enumerate(pieces):
        combined = f"{header_ctx}\n{piece}"
        tokens = tokenize_mixed(combined)
        tf_map = dict(Counter(tokens))
        vec = compute_local_dense_vector(combined)
        db.add(
            RagChunk(
                doc_id=doc.id,
                project_id=doc.project_id,
                scope=doc.scope,
                owner_id=doc.owner_id,
                board=doc.board,
                firmware=doc.firmware,
                chunk_index=idx,
                content=piece,
                char_len=len(piece),
                vector_json=json.dumps(vec),
                terms_json=json.dumps(tf_map, ensure_ascii=False),
                embedding_model="local-char-vec-v1",
            )
        )
    db.flush()


def _bm25_scores(query_tokens: List[str], chunk_term_maps: List[Dict[str, int]], k1: float = 1.5, b: float = 0.75) -> List[float]:
    n_docs = len(chunk_term_maps)
    if n_docs == 0 or not query_tokens:
        return [0.0] * n_docs

    doc_lens = [sum(m.values()) or 1 for m in chunk_term_maps]
    avgdl = sum(doc_lens) / n_docs

    q_unique = list(dict.fromkeys(query_tokens))
    df: Dict[str, int] = {}
    for qt in q_unique:
        df[qt] = sum(1 for m in chunk_term_maps if qt in m)

    scores: List[float] = []
    for idx, m in enumerate(chunk_term_maps):
        dl = doc_lens[idx]
        s = 0.0
        for qt in q_unique:
            tf = m.get(qt, 0)
            if tf <= 0:
                continue
            idf = math.log(1.0 + (n_docs - df[qt] + 0.5) / (df[qt] + 0.5))
            denom = tf + k1 * (1.0 - b + b * (dl / avgdl))
            s += idf * (tf * (k1 + 1.0)) / denom
        scores.append(s)
    return scores


def _relevance_tier(rrf_score: float) -> str:
    if rrf_score >= 0.028:
        return "high"
    if rrf_score >= 0.015:
        return "medium"
    return "low"


def search_rag_docs(
    db: Session,
    user: User,
    query: str = "",
    scope: Optional[str] = None,
    board: Optional[str] = None,
    firmware: Optional[str] = None,
    version: Optional[str] = None,
    project_id: Optional[int] = None,
    limit: int = 10,
) -> List[dict]:
    """Permission-first Hybrid RAG (BM25 + 256-dim Dense Vector + RRF Fusion).

    Security guarantees:
    1. SQL-level permission & project/board/firmware/version filter runs STRICTLY BEFORE scoring.
    2. Contributor (A) receives only deterministic fixed-prefix snippets (never query-centered)
       and coarse relevance tiers (never exact term-count score oracle).
    """
    doc_q = db.query(RagDocument)
    if project_id is not None:
        doc_q = doc_q.filter(RagDocument.project_id == project_id)
    if scope in ("public", "private"):
        doc_q = doc_q.filter(RagDocument.scope == scope)
    if user.role != "B":
        doc_q = doc_q.filter((RagDocument.scope == "public") | (RagDocument.owner_id == user.id))
    if board:
        doc_q = doc_q.filter(RagDocument.board == board)
    if firmware:
        doc_q = doc_q.filter(RagDocument.firmware == firmware)
    if version:
        doc_q = doc_q.filter(RagDocument.current_version == version)

    allowed_docs = doc_q.order_by(RagDocument.updated_at.desc()).all()
    if not allowed_docs:
        return []

    doc_map = {d.id: d for d in allowed_docs}
    allowed_ids = list(doc_map.keys())

    # Empty query: return most recent permitted docs cleanly
    if not (query or "").strip():
        results = []
        for doc in allowed_docs[:limit]:
            results.append(_format_search_hit(doc, user, 1.0, 0.0, 0.0, 0, "default"))
        return results

    chunks = (
        db.query(RagChunk)
        .filter(RagChunk.doc_id.in_(allowed_ids))
        .order_by(RagChunk.doc_id.asc(), RagChunk.chunk_index.asc())
        .all()
    )
    # Auto-heal if any document lacks chunk rows
    chunked_doc_ids = {c.doc_id for c in chunks}
    missing_docs = [d for d in allowed_docs if d.id not in chunked_doc_ids]
    if missing_docs:
        for d in missing_docs:
            index_document_chunks(db, d)
        db.commit()
        chunks = db.query(RagChunk).filter(RagChunk.doc_id.in_(allowed_ids)).all()

    q_tokens = tokenize_mixed(query)
    q_vec = compute_local_dense_vector(query)

    term_maps = [json.loads(c.terms_json or "{}") for c in chunks]
    bm25_list = _bm25_scores(q_tokens, term_maps)
    vec_list = [cosine_similarity(q_vec, json.loads(c.vector_json or "[]")) for c in chunks]

    # Rank indices for Reciprocal Rank Fusion (RRF, k=60)
    bm25_order = sorted(range(len(chunks)), key=lambda i: bm25_list[i], reverse=True)
    vec_order = sorted(range(len(chunks)), key=lambda i: vec_list[i], reverse=True)
    bm25_rank = {idx: rank for rank, idx in enumerate(bm25_order, 1)}
    vec_rank = {idx: rank for rank, idx in enumerate(vec_order, 1)}

    best_by_doc: Dict[int, Tuple[float, float, float, int]] = {}
    for i, ch in enumerate(chunks):
        b_score = bm25_list[i]
        v_score = vec_list[i]
        # Require at least weak lexical OR semantic signal
        if b_score <= 0.0 and v_score < 0.08:
            continue
        rrf = 0.0
        if b_score > 0.0:
            rrf += 1.0 / (60.0 + bm25_rank[i])
        if v_score >= 0.08:
            rrf += 1.0 / (60.0 + vec_rank[i])
        prev = best_by_doc.get(ch.doc_id)
        if prev is None or rrf > prev[0]:
            best_by_doc[ch.doc_id] = (rrf, b_score, v_score, ch.chunk_index)

    ranked_docs = sorted(best_by_doc.items(), key=lambda x: x[1][0], reverse=True)
    results = []
    for doc_id, (rrf, b_score, v_score, chunk_idx) in ranked_docs[:limit]:
        doc = doc_map[doc_id]
        results.append(_format_search_hit(doc, user, rrf, b_score, v_score, chunk_idx, "hybrid_rrf"))
    return results


def _format_search_hit(
    doc: RagDocument,
    user: User,
    rrf: float,
    bm25_score: float,
    vec_score: float,
    chunk_index: int,
    retrieval_mode: str,
) -> dict:
    tags = json.loads(doc.industry_tags_json or "[]")
    item = {
        "id": doc.id,
        "project_id": doc.project_id,
        "scope": doc.scope,
        "owner_id": doc.owner_id,
        "title": doc.title,
        "version": doc.current_version,
        "board": doc.board,
        "firmware": doc.firmware,
        "industry_tags": tags,
        "checksum": doc.checksum,
        "retrieval_mode": retrieval_mode,
        "relevance": _relevance_tier(rrf),
        "snippet": make_restricted_snippet(doc.content_text),
        "restricted": user.role != "B",
    }
    # Role A does NOT receive exact term-count / score oracle or full_content
    if user.role == "B":
        item["score"] = round(rrf, 5)
        item["bm25_score"] = round(bm25_score, 4)
        item["vector_score"] = round(vec_score, 4)
        item["matched_chunk_index"] = chunk_index
        item["full_content"] = doc.content_text
    return item
