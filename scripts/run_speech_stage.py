
from __future__ import annotations

import argparse
import json
from pathlib import Path

from backend.services.speech.models import AlignmentConfig, ASRConfig, SpeechPipelineConfig, VADConfig
from backend.services.speech.pipeline import run_speech_pipeline


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", help="Source video/audio path")
    parser.add_argument("--out", default="transcript.json", help="Output JSON path")
    parser.add_argument("--language", default="en")
    parser.add_argument("--asr-model", default="large-v3-turbo")
    parser.add_argument("--asr-device", default="cuda")
    parser.add_argument("--asr-compute-type", default="int8_float16")
    parser.add_argument("--alignment", choices=["on", "off"], default="on")
    parser.add_argument("--aligner-python", default=None, help="Optional isolated Python for WhisperX alignment")
    parser.add_argument("--vad-model", default=".models/silero_vad_v6.onnx")
    parser.add_argument("--keep-temp", action="store_true")
    args = parser.parse_args()

    cfg = SpeechPipelineConfig(
        language=args.language,
        keep_temp=args.keep_temp,
        vad=VADConfig(model_path=Path(args.vad_model)),
        asr=ASRConfig(model_name=args.asr_model, device=args.asr_device, compute_type=args.asr_compute_type, language=args.language),
        alignment=AlignmentConfig(enabled=args.alignment == "on", aligner_python=Path(args.aligner_python) if args.aligner_python else None),
    )
    transcript = run_speech_pipeline(source_path=args.source, source_id=Path(args.source).name, config=cfg)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(transcript.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
