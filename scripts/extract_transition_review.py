import subprocess
from pathlib import Path

root = Path.cwd()

video = root / "evaluation" / "datasets" / "Lec01" / "video.mp4"
output_dir = root / "artifacts" / "lecture_001" / "transition_review_45_30_46_40"
output_dir.mkdir(parents=True, exist_ok=True)

timestamps = range(2730000, 2800001, 5000)

for timestamp in timestamps:
    output_path = output_dir / f"frame_{timestamp}.jpg"

    subprocess.run([
        "ffmpeg", "-y",
        "-ss", str(timestamp / 1000),
        "-i", str(video),
        "-frames:v", "1",
        "-q:v", "2",
        str(output_path)
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

print("Frame extraction completed!")
print("Frames extracted:", len(list(output_dir.glob("*.jpg"))))
print("Output folder:", output_dir)
