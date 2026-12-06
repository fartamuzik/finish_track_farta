"""Download the free HTDemucs stem-separation model (MIT licence, ~84 MB) from Hugging Face."""
import urllib.request
from pathlib import Path

REPO = "https://huggingface.co/AEmotionStudio/htdemucs-models/resolve/main/"
FILES = ["htdemucs.safetensors", "htdemucs_config.json"]
dest = Path(__file__).resolve().parent / "models" / "htdemucs"
dest.mkdir(parents=True, exist_ok=True)
for f in FILES:
    p = dest / f
    if p.exists() and p.stat().st_size > 0:
        print(f"уже есть: {f}")
        continue
    print(f"качаю {f}…")
    urllib.request.urlretrieve(REPO + f, p)
print("Модель на месте:", dest)
