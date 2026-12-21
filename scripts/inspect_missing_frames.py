from pathlib import Path
from PIL import Image, ImageOps, ImageEnhance, ImageFilter
import pytesseract

pytesseract.pytesseract.tesseract_cmd = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe"
)

folder = Path("artifacts/lecture_001/review_frames")

for path in sorted(folder.glob("missing_*.jpg")):
    with Image.open(path) as img:
        print("\n" + "=" * 60)
        print(path.name)
        print("Dimensions:", img.size)
        print("File size:", path.stat().st_size, "bytes")

        img = ImageOps.grayscale(img)
        img = ImageEnhance.Contrast(img).enhance(2.5)
        img = img.resize((1280, 720))
        img = img.filter(ImageFilter.SHARPEN)

        text = pytesseract.image_to_string(
            img,
            lang="eng",
            config="--oem 3 --psm 11"
        )

        print("\nExtracted text:")
        print(text.strip() or "[No readable text]")
