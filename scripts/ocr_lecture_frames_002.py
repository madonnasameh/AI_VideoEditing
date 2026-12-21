import json
import re
from pathlib import Path

import pytesseract
from PIL import Image, ImageOps, ImageEnhance

# Tesseract installation path
pytesseract.pytesseract.tesseract_cmd = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe"
)

ROOT = Path(__file__).resolve().parent.parent

ANNOTATION_PATH = ROOT / "evaluation" / "annotations" / "lecture_002.json"
FRAMES_DIR = ROOT / "artifacts" / "lecture_002" / "review_frames"
OUTPUT_PATH = FRAMES_DIR / "ocr_results.txt"

data = json.loads(ANNOTATION_PATH.read_text(encoding="utf-8"))
slide_intervals = data["slide_intervals"]

results = []

for slide_number, slide in enumerate(slide_intervals, start=1):

    start_ms = slide["start_ms"]
    end_ms = slide["end_ms"]

    timestamps = [
        start_ms + 2000,
        (start_ms + end_ms) // 2,
        end_ms - 2000
    ]

    results.append("=" * 75)
    results.append(f"SLIDE {slide_number:02d}")
    results.append(f"Description: {slide.get('description', 'N/A')}")
    results.append(f"Interval: {start_ms} - {end_ms} ms")
    results.append("=" * 75)

    for frame_number, timestamp in enumerate(timestamps, start=1):

        filename = f"slide_{slide_number:02d}_frame_{frame_number}.jpg"
        image_path = FRAMES_DIR / filename

        results.append("")
        results.append(f"FRAME: {filename}")
        results.append(f"Timestamp: {timestamp} ms ({timestamp / 1000:.2f}s)")

        if not image_path.exists():
            results.append("ERROR: Image file not found.")
            continue

        with Image.open(image_path) as image:
            image = ImageOps.grayscale(image)
            image = ImageEnhance.Contrast(image).enhance(1.8)
            image = image.resize(
                (image.width * 2, image.height * 2)
            )

            extracted_text = pytesseract.image_to_string(
                image,
                lang="eng",
                config="--oem 3 --psm 6"
            )

        extracted_text = extracted_text.strip()

        if extracted_text:
            results.append(extracted_text)
        else:
            results.append("[No readable text detected]")

        print(f"Processed: {filename}")

    results.append("")

OUTPUT_PATH.write_text(
    "\n".join(results),
    encoding="utf-8"
)

print("\nOCR extraction completed!")
print(f"Frames processed: {len(slide_intervals) * 3}")
print(f"Output: {OUTPUT_PATH}")
