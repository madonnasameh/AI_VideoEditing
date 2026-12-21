import json
import subprocess
from pathlib import Path
from PIL import Image, ImageDraw

# Project root
root = Path.cwd()

# Input files
video = root / "evaluation" / "datasets" / "Lec01" / "video.mp4"

annotation = (
    root / "evaluation" / "annotations"
    / "lecture_001_visual_review_v2.json"
)

# Use a NEW output folder to preserve previous review frames
output_dir = (
    root / "artifacts" / "lecture_001" / "review_frames_v2"
)
output_dir.mkdir(parents=True, exist_ok=True)

# Check input files
if not video.exists():
    raise FileNotFoundError(f"Video not found: {video}")

if not annotation.exists():
    raise FileNotFoundError(f"Annotation not found: {annotation}")

# Load annotation
data = json.loads(annotation.read_text(encoding="utf-8"))

frames = []

# Extract 5 frames from every interval
for i, interval in enumerate(data["slide_intervals"], 1):

    start = interval["start_ms"]
    end = interval["end_ms"]

    duration = end - start

    if duration <= 0:
        print(f"Skipping invalid interval {i}")
        continue

    timestamps = [
        start + int(duration * 0.05),
        start + int(duration * 0.25),
        start + int(duration * 0.50),
        start + int(duration * 0.75),
        start + int(duration * 0.95)
    ]

    # Avoid duplicate timestamps
    timestamps = sorted(set(timestamps))

    for j, timestamp in enumerate(timestamps, 1):

        image_path = (
            output_dir / f"slide_{i:02d}_frame_{j}.jpg"
        )

        command = [
            "ffmpeg",
            "-y",
            "-ss", str(timestamp / 1000),
            "-i", str(video),
            "-frames:v", "1",
            "-q:v", "2",
            str(image_path)
        ]

        subprocess.run(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True
        )

        frames.append((image_path, i, j, timestamp))

    print(f"Interval {i}: {len(timestamps)} frames extracted")

# Create contact sheet
thumb_width = 480
thumb_height = 270
label_height = 35
columns = 3

rows = (len(frames) + columns - 1) // columns

sheet = Image.new(
    "RGB",
    (
        columns * thumb_width,
        rows * (thumb_height + label_height)
    ),
    "white"
)

draw = ImageDraw.Draw(sheet)

for index, (path, interval_no, frame_no, timestamp) in enumerate(frames):

    with Image.open(path) as img:
        image = img.convert("RGB")
        image = image.resize((thumb_width, thumb_height))

    x = (index % columns) * thumb_width
    y = (index // columns) * (thumb_height + label_height)

    sheet.paste(image, (x, y))

    label = (
        f"Interval {interval_no} | "
        f"Frame {frame_no} | "
        f"{timestamp / 1000:.1f}s"
    )

    draw.text(
        (x + 5, y + thumb_height + 8),
        label,
        fill="black"
    )

# Save new contact sheet
sheet_path = output_dir / "lecture_001_contact_sheet_v2.jpg"

sheet.save(sheet_path, quality=95)

print("\nFrame extraction completed!")
print("Intervals:", len(data["slide_intervals"]))
print("Frames extracted:", len(frames))
print("Contact sheet:", sheet_path)