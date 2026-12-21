
from __future__ import annotations

import re

from backend.core.artifact_models import Sentence, TimeRange
from backend.services.speech.models import AsrSegmentResult, SegmentationConfig, WordTiming

_SENT_END_RE = re.compile(r"[.!?][\"')\]]*$")
_ABBREVIATIONS = {
    "dr.", "mr.", "mrs.", "ms.", "prof.", "sr.", "jr.", "st.", "vs.", "etc.", "e.g.", "i.e.",
}


def _load_spacy(model_name: str):
    try:
        import spacy
    except Exception:
        return None
    try:
        return spacy.load(model_name, disable=["ner", "lemmatizer", "textcat"])
    except Exception:
        try:
            nlp = spacy.blank("en")
            if "sentencizer" not in nlp.pipe_names:
                nlp.add_pipe("sentencizer")
            return nlp
        except Exception:
            return None


def _ends_sentence(text: str) -> bool:
    t = text.strip()
    if not t:
        return False
    lower = t.lower()
    if lower in _ABBREVIATIONS:
        return False
    return bool(_SENT_END_RE.search(t))


def _looks_incomplete(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    if re.search(r"\b(and|or|but|to|of|the|a|an|if|because|so|then|which|that|with|for|by)\s*[.!?]?$", t.lower()):
        if not _SENT_END_RE.search(t):
            return True
    if t.endswith(":") or t.endswith(",") or t.endswith("-"):
        return True
    if not _SENT_END_RE.search(t):
        if len(t.split()) < 4:
            return True
    return False


def _spacy_sentence_spans(text: str, nlp) -> list[tuple[int, int]]:
    if nlp is None or not text.strip():
        return []
    doc = nlp(text)
    spans = []
    for sent in doc.sents:
        s = sent.text.strip()
        if s:
            start = text.find(s)
            spans.append((start if start >= 0 else 0, (start if start >= 0 else 0) + len(s)))
    return spans


class _Word:
    __slots__ = ("text", "start_ms", "end_ms", "timestamp_source", "alignment_status")

    def __init__(self, text: str, start_ms: int, end_ms: int, timestamp_source: str, alignment_status: str):
        self.text = text
        self.start_ms = start_ms
        self.end_ms = end_ms
        self.timestamp_source = timestamp_source
        self.alignment_status = alignment_status


def segment_sentences(
    *,
    words: list[WordTiming],
    asr_segments: list[AsrSegmentResult],
    cfg: SegmentationConfig | None = None,
) -> list[Sentence]:
    cfg = cfg or SegmentationConfig()
    if not words:
        out: list[Sentence] = []
        for i, seg in enumerate(asr_segments):
            text = seg.text.strip()
            if not text:
                continue
            out.append(
                Sentence(
                    id=f"sent_{i:04d}",
                    time=TimeRange(start_ms=seg.start_ms, end_ms=seg.end_ms),
                    text=text,
                    confidence=None,
                    word_start_index=None,
                    word_end_index=None,
                    boundary_reason="asr_segment_fallback",
                    review_required=True,
                )
            )
        return out

    norm: list[_Word] = []
    for w in sorted(words, key=lambda x: (x.start_ms, x.end_ms)):
        t = (w.text or "").strip()
        if not t:
            continue
        norm.append(_Word(t, w.start_ms, max(w.end_ms, w.start_ms), w.timestamp_source, w.alignment_status))
    if not norm:
        return []

    nlp = _load_spacy(cfg.spacy_model)

    asr_punct_end_indexes: set[int] = set()
    for seg in asr_segments:
        if not _ends_sentence(seg.text):
            continue
        best_i = None
        best_d = 10**9
        for i, w in enumerate(norm):
            d = abs(w.end_ms - seg.end_ms)
            if d < best_d:
                best_d = d
                best_i = i
        if best_i is not None and best_d <= 1500:
            asr_punct_end_indexes.add(best_i)

    sentences: list[Sentence] = []
    start_idx = 0

    def flush(end_idx: int, reason: str) -> None:
        nonlocal start_idx
        if end_idx < start_idx:
            return
        chunk_words = norm[start_idx : end_idx + 1]
        text = " ".join(w.text for w in chunk_words).strip()
        if not text:
            start_idx = end_idx + 1
            return
        start_ms = chunk_words[0].start_ms
        end_ms = chunk_words[-1].end_ms
        review_required = any(w.alignment_status in {"missing", "suspicious"} for w in chunk_words)
        sentences.append(
            Sentence(
                id=f"sent_{len(sentences):04d}",
                time=TimeRange(start_ms=start_ms, end_ms=end_ms),
                text=text,
                confidence=None,
                word_start_index=start_idx,
                word_end_index=end_idx,
                boundary_reason=reason,
                review_required=review_required,
            )
        )
        start_idx = end_idx + 1

    min_pause = int(cfg.min_pause_for_boundary_s * 1000)
    max_pause = int(cfg.max_pause_for_boundary_s * 1000)

    i = 0
    while i < len(norm):
        w = norm[i]
        is_last = i == len(norm) - 1
        pause_after = 0
        if not is_last:
            pause_after = max(0, norm[i + 1].start_ms - w.end_ms)

        punct_boundary = i in asr_punct_end_indexes or _ends_sentence(w.text)
        pause_boundary = min_pause <= pause_after <= max_pause
        hard_pause_boundary = pause_after > max_pause

        spacy_boundary = False
        if (pause_boundary or hard_pause_boundary) and not punct_boundary:
            window_words = norm[start_idx : i + 1]
            window_text = " ".join(x.text for x in window_words)
            spans = _spacy_sentence_spans(window_text, nlp)
            if spans:
                last = spans[-1][1]
                if last >= len(window_text) - 2 and len(window_words) >= 4:
                    spacy_boundary = True

        reason = None
        if punct_boundary:
            reason = "asr_punctuation"
        elif hard_pause_boundary and len(norm[start_idx : i + 1]) >= 3:
            reason = "long_pause"
        elif pause_boundary and spacy_boundary:
            reason = "pause_plus_spacy"
        elif pause_boundary and _looks_incomplete(" ".join(x.text for x in norm[start_idx : i + 1])) is False:
            reason = "pause_heuristic"

        current_len = i - start_idx + 1
        if reason and current_len < 3 and reason != "asr_punctuation":
            reason = None
        if reason is None and current_len >= cfg.max_sentence_words:
            reason = "max_length_fallback"

        if is_last:
            flush(i, reason or "end_of_audio")
            break
        if reason:
            flush(i, reason)
        i += 1

    merged: list[Sentence] = []
    idx = 0
    while idx < len(sentences):
        cur = sentences[idx]
        if (
            idx + 1 < len(sentences)
            and _looks_incomplete(cur.text)
            and (cur.time.end_ms - cur.time.start_ms) < 1500
            and len(cur.text.split()) < 5
        ):
            nxt = sentences[idx + 1]
            combined_text = (cur.text + " " + nxt.text).strip()
            merged.append(
                Sentence(
                    id=cur.id,
                    time=TimeRange(start_ms=cur.time.start_ms, end_ms=nxt.time.end_ms),
                    text=combined_text,
                    confidence=None,
                    word_start_index=cur.word_start_index,
                    word_end_index=nxt.word_end_index,
                    boundary_reason=f"merged_incomplete+{nxt.boundary_reason}",
                    review_required=cur.review_required or nxt.review_required,
                )
            )
            idx += 2
            continue
        merged.append(cur)
        idx += 1

    for i, s in enumerate(merged):
        merged[i] = s.model_copy(update={"id": f"sent_{i:04d}"})
    return merged
