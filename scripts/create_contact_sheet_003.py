import json
import subprocess
from pathlib import Path
from PIL import Image, ImageDraw

root = Path.cwd()

video = root / "evaluation" / "datasets" / "Lec03" / "video.mp4"
annotation = root / "evaluation" / "annotations" / "lecture_003_restructured.json"

output_dir = root / "artifacts" / "lecture_003" / "review_frames"
output_dir.mkdir(parents=True, exist_ok=True)

data = json.loads(annotation.read_text(encoding="utf-8"))

frames = []

for i, interval in enumerate(data["slide_intervals"], 1):
    start = interval["start_ms"]
    end = interval["end_ms"]

    timestamps = [
        start + 2000,
        (start + end) // 2,
        max(start, end - 2000)
    ]

    for j, timestamp in enumerate(timestamps, 1):
        image_path = output_dir / f"slide_{i:02d}_frame_{j}.jpg"

        subprocess.run([
            "ffmpeg", "-y",
            "-ss", str(timestamp / 1000),
            "-i", str(video),
            "-frames:v", "1",
            "-q:v", "2",
            str(image_path)
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

        frames.append((image_path, i, j, timestamp))

# Create contact sheet
thumb_width = 480
thumb_height = 270
label_height = 35
columns = 3
rows = (len(frames) + columns - 1) // columns

sheet = Image.new(
    "RGB",
    (columns * thumb_width, rows * (thumb_height + label_height)),
    "white"
)

draw = ImageDraw.Draw(sheet)

for index, (path, interval_no, frame_no, timestamp) in enumerate(frames):
    image = Image.open(path).convert("RGB")
    image = image.resize((thumb_width, thumb_height))

    x = (index % columns) * thumb_width
    y = (index // columns) * (thumb_height + label_height)

    sheet.paste(image, (x, y))
    label = f"Interval {interval_no} | Frame {frame_no} | {timestamp / 1000:.1f}s"
    draw.text((x + 5, y + thumb_height + 8), label, fill="black")

sheet_path = output_dir / "lecture_003_contact_sheet.jpg"
sheet.save(sheet_path, quality=95)

print("Frame extraction completed!")
print(f"Frames extracted: {len(frames)}")
print(f"Contact sheet: {sheet_path}")
