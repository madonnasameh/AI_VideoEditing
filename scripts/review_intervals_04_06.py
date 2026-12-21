import json
import subprocess
import math
from pathlib import Path
from PIL import Image, ImageDraw

root = Path.cwd()

video = root / "evaluation" / "datasets" / "Lec01" / "video.mp4"

annotation = (
    root / "evaluation" / "annotations"
    / "lecture_001_visual_review_v2.json"
)

output_dir = (
    root / "artifacts" / "lecture_001"
    / "detailed_review_04_06"
)

output_dir.mkdir(parents=True, exist_ok=True)

# Load annotation
data = json.loads(annotation.read_text(encoding="utf-8"))

frames = []

# Review intervals 4, 5, and 6
for interval_no in [4, 5, 6]:

    interval = data["slide_intervals"][interval_no - 1]

    start = interval["start_ms"]
    end = interval["end_ms"]

    # Extract one frame every 30 seconds
    timestamps = list(range(start + 1000, end, 30000))

    # Include a frame near the end
    last_timestamp = end - 1000

    if last_timestamp > start and last_timestamp not in timestamps:
        timestamps.append(last_timestamp)

    timestamps.sort()

    print(f"\nInterval {interval_no}")

    for frame_no, timestamp in enumerate(timestamps, 1):

        image_path = output_dir / (
            f"interval_{interval_no:02d}_"
            f"frame_{frame_no:02d}.jpg"
        )

        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-ss", str(timestamp / 1000),
                "-i", str(video),
                "-frames:v", "1",
                "-q:v", "2",
                str(image_path)
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True
        )

        frames.append(
            (image_path, interval_no, timestamp)
        )

        print(f"Frame {frame_no}: {timestamp / 1000:.1f}s")

# Create contact sheet
thumb_width = 480
thumb_height = 270
label_height = 35
columns = 3

rows = math.ceil(len(frames) / columns)

sheet = Image.new(
    "RGB",
    (
        columns * thumb_width,
        rows * (thumb_height + label_height)
    ),
    "white"
)

draw = ImageDraw.Draw(sheet)

for index, (path, interval_no, timestamp) in enumerate(frames):

    with Image.open(path) as img:
        image = img.convert("RGB")
        image = image.resize((thumb_width, thumb_height))

    x = (index % columns) * thumb_width
    y = (index // columns) * (thumb_height + label_height)

    sheet.paste(image, (x, y))

    label = (
        f"Interval {interval_no} | "
        f"Time: {timestamp / 1000:.1f}s"
    )

    draw.text(
        (x + 5, y + thumb_height + 8),
        label,
        fill="black"
    )

sheet_path = output_dir / "intervals_04_06_detailed.jpg"

sheet.save(sheet_path, quality=95)

print("\nDetailed review completed!")
print("Total frames:", len(frames))
print("Contact sheet:", sheet_path)