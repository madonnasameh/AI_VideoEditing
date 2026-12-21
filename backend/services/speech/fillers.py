

from __future__ import annotations

import re
from typing import Iterable

from backend.core.artifact_models import FillerCandidate, TimeRange
from backend.services.speech.models import (
    AsrSegmentResult,
    FillerConfig,
    SilenceInterval,
    SpeechInterval,
    WordTiming,
)


_DISCOURSE_MARKERS = {
    "so": "discourse marker; may indicate reasoning or transition",
    "like": "discourse marker; may carry emphasis or approximation",
    "well": "discourse marker; may indicate transition",
    "you know": "discourse marker; may indicate shared context",
    "now": "discourse marker; may indicate step transition",
    "okay": "discourse marker; may indicate confirmation or transition",
    "ok": "discourse marker; may indicate confirmation or transition",
    "right": "discourse marker; may indicate confirmation or transition",
}

_NON_LEXICAL = {"uh", "um", "erm", "hmm", "mm"}


def _normalize_token(text: str) -> str:
    return re.sub(r"[^a-z0-9']+", "", text.lower()).strip("'")


def _inside_speech(ms: int, intervals: list[SpeechInterval]) -> bool:
    for it in intervals:
        if it.start_ms <= ms <= it.end_ms:
            return True
    return False


def detect_fillers(
    *,
    words: list[WordTiming],
    asr_segments: list[AsrSegmentResult],
    vad_speech: list[SpeechInterval],
    vad_silence: list[SilenceInterval] | None = None,
    cfg: FillerConfig | None = None,
) -> tuple[list[FillerCandidate], list[FillerCandidate], list[FillerCandidate]]:
    cfg = cfg or FillerConfig()
    fillers: list[FillerCandidate] = []
    repetitions: list[FillerCandidate] = []
    discourse: list[FillerCandidate] = []

    def _add(out: list[FillerCandidate], *, prefix: str, start_ms: int, end_ms: int, kind: str, text: str, method: str, confidence: float | None, review_status: str, explanation: str, uncertainty: str | None = None) -> None:
        out.append(
            FillerCandidate(
                id=f"{prefix}_{len(out):04d}",
                time=TimeRange(start_ms=start_ms, end_ms=end_ms),
                kind=kind,  # type: ignore[arg-type]
                text=text,
                detection_method=method,
                confidence=confidence,
                uncertainty=uncertainty,
                review_status=review_status,  # type: ignore[arg-type]
                explanation=explanation,
            )
        )

    for w in words:
        norm = _normalize_token(w.text)
        if norm in _NON_LEXICAL:
            _add(fillers, prefix="filler", start_ms=w.start_ms, end_ms=w.end_ms, kind="non_lexical", text=w.text, method="asr_token_match", confidence=w.confidence, review_status="candidate", explanation=f"Recognized token '{w.text}' matches a common non-lexical filler.")


    for i in range(len(words) - 1):
        a = words[i]
        b = words[i + 1]
        gap = max(0, b.start_ms - a.end_ms)
        if gap < int(cfg.min_non_lexical_gap_s * 1000):
            continue
        mid = a.end_ms + gap // 2
        if not _inside_speech(mid, vad_speech):
            continue
        if gap > 1500:
            continue
        _add(
            fillers,
            prefix="filler",
            start_ms=a.end_ms,
            end_ms=b.start_ms,
            kind="non_lexical",
            text="[unrecognized-speech-gap]",
            method="vad_speech_gap_heuristic",
            confidence=None,
            review_status="review_required",
            uncertainty="No acoustic classifier enabled; gap may be noise or missed filler.",
            explanation="Gap inside VAD-confirmed speech has no aligned/ASR word; may be a missed filler or noise. No acoustic classifier is enabled, so this is not a confirmed filler.",
        )

    norm_words = [(_normalize_token(w.text), w) for w in words]
    i = 0
    while i < len(norm_words) - 1:
        n1, w1 = norm_words[i]
        n2, w2 = norm_words[i + 1]
        if n1 and n1 == n2:
            gap = max(0, w2.start_ms - w1.end_ms)
            if gap <= int(cfg.repetition_max_gap_s * 1000):
                _add(
                    repetitions,
                    prefix="rep",
                    start_ms=w1.start_ms,
                    end_ms=w2.end_ms,
                    kind="repetition",
                    text=f"{w1.text} {w2.text}",
                    method="exact_consecutive_word",
                    confidence=min([c for c in [w1.confidence, w2.confidence] if c is not None], default=1.0),
                    review_status="candidate",
                    explanation="Consecutive identical words detected; may be disfluency or intentional emphasis.",
                )
                i += 2
                continue
        if i + 3 < len(norm_words):
            n3, w3 = norm_words[i + 2]
            n4, w4 = norm_words[i + 3]
            if n1 and n2 and n1 == n3 and n2 == n4:
                gap = max(0, w3.start_ms - w2.end_ms)
                if gap <= int(cfg.repetition_max_gap_s * 1000):
                    _add(
                        repetitions,
                        prefix="rep",
                        start_ms=w1.start_ms,
                        end_ms=w4.end_ms,
                        kind="repetition",
                        text=" ".join([w1.text, w2.text, w3.text, w4.text]),
                        method="exact_consecutive_phrase",
                        confidence=min([c for c in [w1.confidence, w2.confidence, w3.confidence, w4.confidence] if c is not None], default=1.0),
                        review_status="candidate",
                        explanation="Consecutive repeated short phrase detected; may be disfluency or deliberate restatement.",
                    )
                    i += 4
                    continue
        i += 1

    for w in words:
        norm = _normalize_token(w.text)
        if norm in _DISCOURSE_MARKERS and norm not in {"you", "know"}:
            _add(
                discourse,
                prefix="dm",
                start_ms=w.start_ms,
                end_ms=w.end_ms,
                kind="discourse_marker",
                text=w.text,
                method="lexical_match",
                confidence=w.confidence,
                review_status="protected",
                explanation=_DISCOURSE_MARKERS[norm] + " Never auto-remove.",
            )
    for i in range(len(norm_words) - 1):
        n1, w1 = norm_words[i]
        n2, w2 = norm_words[i + 1]
        if n1 == "you" and n2 == "know":
            _add(
                discourse,
                prefix="dm",
                start_ms=w1.start_ms,
                end_ms=w2.end_ms,
                kind="discourse_marker",
                text=f"{w1.text} {w2.text}",
                method="lexical_match",
                confidence=min([c for c in [w1.confidence, w2.confidence] if c is not None], default=1.0),
                review_status="protected",
                explanation=_DISCOURSE_MARKERS["you know"] + " Never auto-remove.",
            )

    fillers.sort(key=lambda x: (x.time.start_ms, x.time.end_ms))
    repetitions.sort(key=lambda x: (x.time.start_ms, x.time.end_ms))
    discourse.sort(key=lambda x: (x.time.start_ms, x.time.end_ms))
    return fillers, repetitions, discourse
