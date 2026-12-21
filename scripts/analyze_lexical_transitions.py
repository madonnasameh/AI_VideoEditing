import json
import re
from pathlib import Path

from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity


INPUT = Path("artifacts/lecture_001/sentence_quality_report_v2.json")
OUTPUT = Path("artifacts/lecture_001/lexical_transition_analysis.json")

WINDOW_SIZE = 5

data = json.loads(INPUT.read_text(encoding="utf-8"))
sentences = data["sentences"]


def normalize(text):
    text = text.lower()
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return " ".join(text.split())


texts = [normalize(s["text"]) for s in sentences]

windows = []

for i in range(0, len(texts), WINDOW_SIZE):
    chunk = texts[i:i + WINDOW_SIZE]

    if len(chunk) < WINDOW_SIZE:
        continue

    windows.append({
        "window_index": len(windows),
        "start_sentence_index": i,
        "end_sentence_index": i + WINDOW_SIZE - 1,
        "start_ms": sentences[i]["start_ms"],
        "end_ms": sentences[i + WINDOW_SIZE - 1]["end_ms"],
        "text": " ".join(chunk)
    })


vectorizer = TfidfVectorizer(
    stop_words="english",
    ngram_range=(1, 2),
    min_df=1
)

matrix = vectorizer.fit_transform(
    [w["text"] for w in windows]
)

transitions = []

for i in range(1, len(windows)):
    similarity = cosine_similarity(
        matrix[i - 1],
        matrix[i]
    )[0][0]

    transitions.append({
        "previous_window": i - 1,
        "current_window": i,
        "similarity": round(float(similarity), 4),
        "change_score": round(float(1 - similarity), 4),
        "boundary_ms": windows[i]["start_ms"],
        "previous_text": windows[i - 1]["text"],
        "current_text": windows[i]["text"]
    })


transitions.sort(
    key=lambda x: x["change_score"],
    reverse=True
)

result = {
    "video_id": data["video_id"],
    "method": "tfidf_cosine_transition_v1",
    "window_size_sentences": WINDOW_SIZE,
    "total_windows": len(windows),
    "total_transitions": len(transitions),
    "top_transitions": transitions[:30],
    "all_transitions": sorted(
        transitions,
        key=lambda x: x["current_window"]
    )
}

OUTPUT.write_text(
    json.dumps(result, indent=2, ensure_ascii=False),
    encoding="utf-8"
)

print("Lexical transition analysis completed!")
print("Windows:", len(windows))
print("Transitions:", len(transitions))

print("\nTOP 10 CONTENT CHANGES:")

for item in transitions[:10]:
    print(
        f'{item["boundary_ms"] / 1000:.2f}s | '
        f'Change: {item["change_score"]:.4f}'
    )

print("\nOutput:", OUTPUT)