import json
import re
from pathlib import Path

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


INPUT_PATH = Path(
    "artifacts/lecture_001/sentence_quality_report_v2.json"
)

OUTPUT_PATH = Path(
    "artifacts/lecture_001/lexical_transition_analysis_v2.json"
)

WINDOW_SIZE = 8
STRIDE = 2


def normalize_text(text):
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return " ".join(text.split())


data = json.loads(INPUT_PATH.read_text(encoding="utf-8"))

sentences = data["sentences"]

windows = []

for start in range(0, len(sentences) - WINDOW_SIZE + 1, STRIDE):
    selected = sentences[start:start + WINDOW_SIZE]

    text = " ".join(
        normalize_text(sentence["text"])
        for sentence in selected
    )

    windows.append({
        "start_sentence": start,
        "end_sentence": start + WINDOW_SIZE - 1,
        "start_ms": selected[0]["start_ms"],
        "end_ms": selected[-1]["end_ms"],
        "text": text
    })


texts = [window["text"] for window in windows]

vectorizer = TfidfVectorizer(
    stop_words="english",
    ngram_range=(1, 2),
    min_df=1
)

matrix = vectorizer.fit_transform(texts)

similarities = cosine_similarity(matrix)

transitions = []

for i in range(len(windows) - 1):

    similarity = float(similarities[i, i + 1])

    boundary_ms = (
        windows[i]["end_ms"] +
        windows[i + 1]["start_ms"]
    ) // 2

    transitions.append({
        "boundary_ms": boundary_ms,
        "similarity": similarity,
        "change_score": 1.0 - similarity,
        "previous_window": i,
        "current_window": i + 1,
        "previous_text": windows[i]["text"],
        "current_text": windows[i + 1]["text"]
    })


result = {
    "video_id": data.get("video_id"),
    "method": "overlapping_tfidf_windows",
    "window_size": WINDOW_SIZE,
    "stride": STRIDE,
    "window_count": len(windows),
    "transition_count": len(transitions),
    "windows": windows,
    "all_transitions": transitions
}

OUTPUT_PATH.write_text(
    json.dumps(result, indent=2, ensure_ascii=False),
    encoding="utf-8"
)

print("Overlapping lexical analysis completed!")
print(f"Windows: {len(windows)}")
print(f"Transitions: {len(transitions)}")
print(f"Output: {OUTPUT_PATH}")