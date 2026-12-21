

from __future__ import annotations

import re
from dataclasses import dataclass

from backend.core.artifact_models import ProtectedInterval, Sentence, SilenceCandidate, TimeRange
from backend.services.speech.models import SilenceAnalysisConfig, SilenceInterval, WordTiming


def _find_sentence_at_or_before(sentences: list[Sentence], ms: int) -> Sentence | None:
    best = None
    for s in sentences:
        if s.time.end_ms <= ms:
            best = s
        elif s.time.start_ms <= ms <= s.time.end_ms:
            return s
        else:
            break
    return best


def _find_sentence_at_or_after(sentences: list[Sentence], ms: int) -> Sentence | None:
    for s in sentences:
        if s.time.start_ms >= ms:
            return s
        if s.time.start_ms <= ms <= s.time.end_ms:
            return s
    return None


def _contains_lexical_cue(text: str, cues: list[str]) -> list[str]:
    found: list[str] = []
    lower = text.lower()
    for cue in cues:
        c = cue.lower().strip()
        if not c:
            continue
        if re.fullmatch(r"[a-z0-9\s']+", c):
            pattern = r"\b" + re.escape(c).replace(r"\ ", r"\s+") + r"\b"
            if re.search(pattern, lower):
                found.append(cue)
        else:
            if c in lower:
                found.append(cue)
    return found


def _adjacent_word(words: list[WordTiming], ms: int, *, before: bool) -> WordTiming | None:
    if not words:
        return None
    if before:
        best = None
        for w in words:
            if w.end_ms <= ms:
                best = w
            else:
                break
        return best
    for w in words:
        if w.start_ms >= ms:
            return w
    return None


def _alignment_quality_for_window(words: list[WordTiming], *, start_ms: int, end_ms: int) -> str:
    window = [w for w in words if w.end_ms >= start_ms and w.start_ms <= end_ms]
    if not window:
        return "no_words"
    statuses = {w.alignment_status for w in window}
    if statuses & {"missing", "suspicious"}:
        return "uncertain"
    if statuses == {"aligned"}:
        return "aligned"
    return "mixed"


@dataclass(slots=True)
class B0Result:
    candidates: list[SilenceCandidate]
    protected_intervals: list[ProtectedInterval]
    total_candidate_ms: int


def analyze_silences_b0(
    *,
    vad_silences: list[SilenceInterval],
    sentences: list[Sentence],
    words: list[WordTiming],
    audio_duration_ms: int,
    cfg: SilenceAnalysisConfig | None = None,
) -> B0Result:
    cfg = cfg or SilenceAnalysisConfig()
    min_ms = int(cfg.min_candidate_s * 1000)
    pad_ms = int(cfg.safety_padding_ms)
    long_pause_ms = int(cfg.long_pause_review_s * 1000)
    start_protect_ms = int(cfg.protected_start_s * 1000)
    end_protect_ms = int(cfg.protected_end_s * 1000)
    cap_ms = int(max(0.0, cfg.global_candidate_cap_ratio) * audio_duration_ms)

    silences = sorted(vad_silences, key=lambda x: (x.start_ms, x.end_ms))
    sentences_sorted = sorted(sentences, key=lambda x: (x.time.start_ms, x.time.end_ms))
    words_sorted = sorted(words, key=lambda x: (x.start_ms, x.end_ms))

    candidates: list[SilenceCandidate] = []
    protected: list[ProtectedInterval] = []

    for idx, sil in enumerate(silences):
        start_ms = sil.start_ms
        end_ms = sil.end_ms
        duration_ms = max(0, end_ms - start_ms)
        prev_sentence = _find_sentence_at_or_before(sentences_sorted, start_ms)
        next_sentence = _find_sentence_at_or_after(sentences_sorted, end_ms)
        prev_word = _adjacent_word(words_sorted, start_ms, before=True)
        next_word = _adjacent_word(words_sorted, end_ms, before=False)

        neighborhood_start = max(0, start_ms - 2000)
        neighborhood_end = min(audio_duration_ms, end_ms + 2000)
        alignment_quality = _alignment_quality_for_window(words_sorted, start_ms=neighborhood_start, end_ms=neighborhood_end)

        protection_rules: list[str] = []
        keep_reasons: list[str] = []
        review_reasons: list[str] = []

        if duration_ms < min_ms:
            keep_reasons.append("below_min_duration")
        if start_ms < start_protect_ms:
            protection_rules.append("protected_start_window")
        if end_ms > max(0, audio_duration_ms - end_protect_ms):
            protection_rules.append("protected_end_window")

        if prev_sentence and next_sentence and prev_sentence.id == next_sentence.id:
            if start_ms >= prev_sentence.time.start_ms and end_ms <= prev_sentence.time.end_ms:
                protection_rules.append("mid_sentence_pause")

        if prev_sentence and _looks_incomplete(prev_sentence.text):
            protection_rules.append("previous_sentence_incomplete")
        if prev_sentence and prev_sentence.time.end_ms > start_ms - 250 and _looks_incomplete(prev_sentence.text):
            protection_rules.append("incomplete_sentence_boundary")

        context_texts: list[tuple[str, str]] = []
        if prev_sentence:
            context_texts.append(("previous_sentence", prev_sentence.text))
        if next_sentence and (not prev_sentence or next_sentence.id != prev_sentence.id):
            context_texts.append(("next_sentence", next_sentence.text))
        for label, text in context_texts:
            cues = _contains_lexical_cue(text, cfg.lexical_protection_cues)
            if cues:
                protection_rules.append(f"lexical_cue:{label}:{'|'.join(cues[:3])}")

        if alignment_quality == "uncertain":
            review_reasons.append("uncertain_alignment_near_pause")
        if prev_word and prev_word.alignment_status in {"missing", "suspicious"}:
            review_reasons.append("previous_word_alignment_uncertain")
        if next_word and next_word.alignment_status in {"missing", "suspicious"}:
            review_reasons.append("next_word_alignment_uncertain")
        if prev_word is None or next_word is None:
            review_reasons.append("missing_adjacent_word_context")
        if duration_ms > long_pause_ms:
            review_reasons.append("pause_exceeds_30s_review_only")

        proposed_start = start_ms + pad_ms
        proposed_end = end_ms - pad_ms
        if proposed_end <= proposed_start:
            keep_reasons.append("padding_consumes_interval")
        proposed_duration = max(0, proposed_end - proposed_start)
        if proposed_duration < min_ms and "below_min_duration" not in keep_reasons:
            keep_reasons.append("padded_duration_below_min")

        status = "keep"
        reason_parts: list[str] = []

        protected_hit = bool(protection_rules)
        uncertain = bool(review_reasons)

        if "below_min_duration" in keep_reasons:
            status = "keep"
            reason_parts.append("Pause is shorter than minimum candidate threshold.")
        elif protected_hit:
            status = "protected"
            reason_parts.append("Pause matched conservative protection rules.")
        elif uncertain:
            status = "review_required"
            reason_parts.append("Pause is long enough but evidence is uncertain; human review required.")
        elif proposed_duration < min_ms:
            status = "keep"
            reason_parts.append("Pause is not safely removable after padding.")
        else:
            status = "candidate"
            reason_parts.append("Pause is a conservative removable-silence candidate after protections and padding.")

        if duration_ms > long_pause_ms:
            status = "review_required"
            reason_parts.append("Pauses over 30s are never auto-classified as removable.")

        if status == "candidate":
            confidence = 0.7
        elif status == "review_required":
            confidence = 0.4
        elif status == "protected":
            confidence = 0.9
        else:
            confidence = 0.95

        if protection_rules:
            protected.append(
                ProtectedInterval(
                    id=f"prot_pause_{idx:04d}",
                    time=TimeRange(start_ms=start_ms, end_ms=end_ms),
                    reason="; ".join(protection_rules),
                    source="b0_silence_analysis",
                )
            )

        candidates.append(
            SilenceCandidate(
                id=f"sil_{idx:04d}",
                original_time=TimeRange(start_ms=start_ms, end_ms=end_ms),
                proposed_time=TimeRange(start_ms=max(start_ms, proposed_start), end_ms=min(end_ms, proposed_end)),
                duration_ms=duration_ms,
                vad_evidence=f"vad_silence:{start_ms}-{end_ms}ms confidence={sil.confidence}",
                previous_sentence_id=prev_sentence.id if prev_sentence else None,
                next_sentence_id=next_sentence.id if next_sentence else None,
                adjacent_word_before=prev_word.text if prev_word else None,
                adjacent_word_after=next_word.text if next_word else None,
                alignment_quality=alignment_quality,
                protection_rules_triggered=protection_rules,
                reason=" ".join(reason_parts + keep_reasons + review_reasons),
                confidence=confidence,
                uncertainty="heuristic_confidence_not_calibrated",
                review_status=status,
            )
        )

    removable = [c for c in candidates if c.review_status == "candidate"]
    removable_sorted = sorted(
        removable,
        key=lambda c: (-max(0, c.proposed_time.end_ms - c.proposed_time.start_ms), -(c.confidence or 0.0)),
    )
    running = 0
    for c in removable_sorted:
        proposed_dur = max(0, c.proposed_time.end_ms - c.proposed_time.start_ms)
        if running + proposed_dur <= cap_ms:
            running += proposed_dur
            continue
        c.review_status = "review_required"
        c.reason = c.reason + f" Global candidate cap exceeded ({cap_ms} ms, {cfg.global_candidate_cap_ratio:.0%} of lecture); downgraded to review_required."
        c.confidence = min(c.confidence or 0.4, 0.4)

    total_candidate_ms = sum(
        max(0, c.proposed_time.end_ms - c.proposed_time.start_ms)
        for c in candidates
        if c.review_status == "candidate"
    )

    if audio_duration_ms > 0:
        protected.append(
            ProtectedInterval(
                id="prot_recording_start",
                time=TimeRange(start_ms=0, end_ms=min(audio_duration_ms, start_protect_ms)),
                reason="first_10_seconds_protected",
                source="b0_silence_analysis",
            )
        )
        protected.append(
            ProtectedInterval(
                id="prot_recording_end",
                time=TimeRange(start_ms=max(0, audio_duration_ms - end_protect_ms), end_ms=audio_duration_ms),
                reason="last_10_seconds_protected",
                source="b0_silence_analysis",
            )
        )

    dedup: list[ProtectedInterval] = []
    seen = set()
    for p in protected:
        key = (p.time.start_ms, p.time.end_ms, p.reason, p.source)
        if key in seen:
            continue
        seen.add(key)
        dedup.append(p)
    dedup.sort(key=lambda p: (p.time.start_ms, p.time.end_ms, p.id))

    return B0Result(candidates=candidates, protected_intervals=dedup, total_candidate_ms=total_candidate_ms)


def _looks_incomplete(text: str) -> bool:
    t = text.strip()
    if not t:
        return True
    if re.search(r"\b(and|or|but|to|of|the|a|an|if|because|so|then|which|that|with|for|by)\s*[.!?]?$", t.lower()):
        if not re.search(r"[.!?][\"')\]]*$", t):
            return True
    if t.endswith(":") or t.endswith(",") or t.endswith("-"):
        return True
    if not re.search(r"[.!?][\"')\]]*$", t):
        if len(t.split()) < 4:
            return True
    return False
