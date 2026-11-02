"""Transcribe audio/video files to .txt with Whisper (faster-whisper via CUDA).

Usage:
    python scripts/transcribe_media.py "path/to/course"
    python scripts/transcribe_media.py "path/to/one-video.mp4" --language es
    python scripts/transcribe_media.py "path/to/course" --device cpu --compute-type int8

Writes one "<stem>.txt" per input into "<src>/transcripts/" and skips anything
already transcribed, so it is safe to rerun when new files land in the folder.
The .txt is raw transcript, not a vault page — feed it to an agent (or
scripts/lm.py) to write the actual note.

Needs `whisper-ctranslate2` on PATH and ffmpeg. Install with:

    uv tool install whisper-ctranslate2 --with nvidia-cublas-cu12 --with nvidia-cudnn-cu12

The CUDA runtime comes from those two pip packages rather than a system CUDA
install; this script puts their DLLs on PATH for the subprocess (see
_cuda_dll_dirs). Pass --device cpu if you have no NVIDIA GPU.
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

MEDIA_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v",
              ".mp3", ".m4a", ".wav", ".flac", ".ogg", ".opus"}

DEFAULT_MODEL = "large-v3"  # best accuracy for Spanish; ~3GB VRAM at float16


def _cuda_dll_dirs() -> list[Path]:
    """Locate the pip-installed cuBLAS/cuDNN DLLs shipped in the uv tool venv.

    Returns [] when they aren't there — the caller just runs without them,
    which is correct for CPU and for machines with a system CUDA install.
    """
    if os.name == "nt":
        tools = Path(os.environ.get("UV_TOOL_DIR", Path(os.environ["APPDATA"]) / "uv" / "tools"))
        roots = [tools / "whisper-ctranslate2" / "Lib" / "site-packages" / "nvidia"]
    else:
        tools = Path(os.environ.get("UV_TOOL_DIR", Path.home() / ".local" / "share" / "uv" / "tools"))
        roots = list((tools / "whisper-ctranslate2" / "lib").glob("python*/site-packages/nvidia"))

    subdir = "bin" if os.name == "nt" else "lib"
    return [p for root in roots for p in (root / "cublas" / subdir, root / "cudnn" / subdir) if p.is_dir()]


def find_media(src: Path) -> list[Path]:
    if src.is_file():
        return [src]
    return sorted(p for p in src.iterdir() if p.suffix.lower() in MEDIA_EXTS)


def transcribe(src: Path, out_dir: Path, model: str, language: str | None,
               device: str, compute_type: str, force: bool) -> list[Path]:
    files = find_media(src)
    if not files:
        raise SystemExit(f"No media files found in {src}")

    out_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    dll_dirs = _cuda_dll_dirs()
    if dll_dirs and device == "cuda":
        env["PATH"] = os.pathsep.join(str(d) for d in dll_dirs) + os.pathsep + env["PATH"]

    written = []
    for f in files:
        dest = out_dir / f"{f.stem}.txt"
        if dest.exists() and not force:
            print(f"skip  {f.name}  (already transcribed)")
            written.append(dest)
            continue

        cmd = ["whisper-ctranslate2", str(f), "--model", model, "--device", device,
               "--compute_type", compute_type, "--output_format", "txt",
               "--output_dir", str(out_dir)]
        if language:
            cmd += ["--language", language]

        print(f"--->  {f.name}")
        result = subprocess.run(cmd, env=env)
        if result.returncode != 0:
            print(f"FAILED {f.name} (exit {result.returncode})", file=sys.stderr)
            continue
        written.append(dest)

    print(f"\n{len(written)} transcript(s) in {out_dir}")
    return written


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", type=Path, help="Media file, or a folder of them")
    ap.add_argument("--out-dir", type=Path, default=None, help="Output dir (default: <src>/transcripts)")
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"Whisper model (default {DEFAULT_MODEL})")
    ap.add_argument("--language", default=None, help="ISO code, e.g. es/en (default: auto-detect per file)")
    ap.add_argument("--device", default="cuda", choices=["cuda", "cpu"], help="Default cuda")
    ap.add_argument("--compute-type", default="float16", help="float16 for cuda, int8 for cpu (default float16)")
    ap.add_argument("--force", action="store_true", help="Re-transcribe files that already have a .txt")
    args = ap.parse_args()

    if not args.src.exists():
        raise SystemExit(f"No such path: {args.src}")
    if not shutil.which("whisper-ctranslate2"):
        raise SystemExit("whisper-ctranslate2 not on PATH — see this script's docstring for the install command")

    out_dir = args.out_dir or (args.src.parent if args.src.is_file() else args.src) / "transcripts"
    transcribe(args.src, out_dir, args.model, args.language, args.device, args.compute_type, args.force)


if __name__ == "__main__":
    main()
