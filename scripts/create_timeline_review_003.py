import subprocess
from pathlib import Path
from PIL import Image, ImageDraw

root = Path.cwd()

video = root / "evaluation" / "datasets" / "Lec03" / "video.mp4"
output_dir = root / "artifacts" / "lecture_003" / "timeline_review_frames"
output_dir.mkdir(parents=True, exist_ok=True)

duration_ms = 4_887_243
interval_ms = 30_000

frames = []

for timestamp in range(0, duration_ms, interval_ms):
    image_path = output_dir / f"frame_{timestamp // 1000:04d}s.jpg"

    subprocess.run([
        "ffmpeg", "-y",
        "-ss", str(timestamp / 1000),
        "-i", str(video),
        "-frames:v", "1",
        "-q:v", "2",
        str(image_path)
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

    frames.append((image_path, timestamp))

# Create contact sheets: 20 frames per sheet
frames_per_sheet = 20
thumb_width = 480
thumb_height = 270
label_height = 30
columns = 4

for batch_no, start in enumerate(range(0, len(frames), frames_per_sheet), 1):
    batch = frames[start:start + frames_per_sheet]
    rows = (len(batch) + columns - 1) // columns

    sheet = Image.new(
        "RGB",
        (columns * thumb_width, rows * (thumb_height + label_height)),
        "white"
    )

    draw = ImageDraw.Draw(sheet)

    for index, (path, timestamp) in enumerate(batch):
        image = Image.open(path).convert("RGB")
        image = image.resize((thumb_width, thumb_height))

        x = (index % columns) * thumb_width
        y = (index // columns) * (thumb_height + label_height)

        sheet.paste(image, (x, y))
        draw.text(
            (x + 5, y + thumb_height + 5),
            f"Time: {timestamp / 1000:.0f}s",
            fill="black"
        )

    sheet_path = output_dir / f"timeline_sheet_{batch_no:02d}.jpg"
    sheet.save(sheet_path, quality=95)

print("Timeline review completed!")
print(f"Frames extracted: {len(frames)}")
print(f"Contact sheets created: {(len(frames) + frames_per_sheet - 1) // frames_per_sheet}")
print(f"Output folder: {output_dir}")