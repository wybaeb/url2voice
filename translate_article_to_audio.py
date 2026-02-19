#!/usr/bin/env python3
"""
Translate an article to Russian and generate an MP3 narration.

Usage:
    python3 translate_article_to_audio.py "https://example.com/article"
"""

from __future__ import annotations

import argparse
import asyncio
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterable, List

import edge_tts
from bs4 import BeautifulSoup
from deep_translator import GoogleTranslator
from requests.exceptions import SSLError


DEFAULT_TRANSLATION_CHUNK = 4500
DEFAULT_TTS_CHUNK = 3800


def normalize_whitespace(text: str) -> str:
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def sanitize_filename(name: str) -> str:
    name = re.sub(r"[^\w\-. ]+", "_", name, flags=re.UNICODE).strip()
    name = name.strip(". ")
    return name or "article"


def extract_with_trafilatura(url: str) -> str:
    try:
        import trafilatura
    except Exception:  # pragma: no cover - optional dependency path
        return ""

    downloaded = trafilatura.fetch_url(url)
    if not downloaded:
        return ""
    extracted = trafilatura.extract(
        downloaded,
        include_comments=False,
        include_tables=False,
        no_fallback=False,
        favor_recall=True,
    )
    return normalize_whitespace(extracted or "")


def extract_with_bs4(url: str, verify_ssl: bool = True) -> str:
    import requests
    import urllib3

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/121.0.0.0 Safari/537.36"
        )
    }
    if not verify_ssl:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    response = requests.get(url, headers=headers, timeout=30, verify=verify_ssl)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    paragraphs = [p.get_text(" ", strip=True) for p in soup.find_all("p")]
    return normalize_whitespace("\n\n".join(p for p in paragraphs if p))


def extract_article_text(url: str, verify_ssl: bool = True) -> str:
    text = extract_with_trafilatura(url)
    if text:
        return text
    return extract_with_bs4(url, verify_ssl=verify_ssl)


def split_text(text: str, max_chars: int) -> List[str]:
    if len(text) <= max_chars:
        return [text]

    chunks: List[str] = []
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    current: List[str] = []
    current_len = 0

    def flush_current() -> None:
        nonlocal current_len
        if current:
            chunks.append("\n\n".join(current))
            current.clear()
            current_len = 0

    for para in paragraphs:
        if len(para) > max_chars:
            flush_current()
            chunks.extend(split_long_block(para, max_chars))
            continue
        extra = len(para) + (2 if current else 0)
        if current_len + extra > max_chars:
            flush_current()
        current.append(para)
        current_len += extra

    flush_current()
    return chunks


def split_long_block(text: str, max_chars: int) -> List[str]:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    chunks: List[str] = []
    current = ""
    for sentence in sentences:
        if not sentence:
            continue
        if len(sentence) > max_chars:
            if current:
                chunks.append(current.strip())
                current = ""
            for i in range(0, len(sentence), max_chars):
                chunks.append(sentence[i : i + max_chars].strip())
            continue
        candidate = f"{current} {sentence}".strip() if current else sentence
        if len(candidate) > max_chars:
            chunks.append(current.strip())
            current = sentence
        else:
            current = candidate
    if current:
        chunks.append(current.strip())
    return chunks


def retry_translate(translator: GoogleTranslator, chunk: str, retries: int = 3) -> str:
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return translator.translate(chunk)
        except Exception as exc:  # pragma: no cover - external API errors
            last_error = exc
            if attempt < retries:
                time.sleep(1.2 * attempt)
    raise RuntimeError(f"Translation failed after {retries} attempts: {last_error}") from last_error


def translate_text_to_russian(text: str, max_chars: int) -> str:
    translator = GoogleTranslator(source="auto", target="ru")
    source_chunks = split_text(text, max_chars)
    translated_chunks: List[str] = []

    for idx, chunk in enumerate(source_chunks, start=1):
        print(f"[translate] chunk {idx}/{len(source_chunks)}", file=sys.stderr)
        translated = retry_translate(translator, chunk)
        translated_chunks.append(translated.strip())

    return normalize_whitespace("\n\n".join(translated_chunks))


async def tts_to_mp3(
    text: str,
    out_mp3: Path,
    voice: str,
    rate: str,
    volume: str,
    pitch: str,
    max_chars: int,
    concurrency: int,
) -> None:
    chunks = split_text(text, max_chars)
    with tempfile.TemporaryDirectory(prefix="tts_chunks_") as tmpdir:
        tmp_path = Path(tmpdir)
        part_files = [tmp_path / f"part_{idx:04d}.mp3" for idx in range(1, len(chunks) + 1)]
        sem = asyncio.Semaphore(max(1, concurrency))

        async def synthesize_chunk(idx: int, chunk_text: str, part_file: Path) -> None:
            async with sem:
                for attempt in range(1, 4):
                    try:
                        print(f"[tts] chunk {idx}/{len(chunks)}", file=sys.stderr)
                        communicate = edge_tts.Communicate(
                            text=chunk_text,
                            voice=voice,
                            rate=rate,
                            volume=volume,
                            pitch=pitch,
                        )
                        await communicate.save(str(part_file))
                        return
                    except Exception:
                        if attempt == 3:
                            raise
                        await asyncio.sleep(1.2 * attempt)

        tasks = [
            synthesize_chunk(idx, chunk, part_file)
            for idx, (chunk, part_file) in enumerate(zip(chunks, part_files), start=1)
        ]
        await asyncio.gather(*tasks)

        merge_mp3_files(part_files, out_mp3)


def merge_mp3_files(parts: Iterable[Path], output: Path) -> None:
    parts = list(parts)
    if not parts:
        raise ValueError("No MP3 chunks to merge.")

    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as list_file:
            list_path = Path(list_file.name)
            for part in parts:
                list_file.write(f"file '{part.as_posix()}'\n")
        try:
            cmd = [
                ffmpeg,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(list_path),
                "-c",
                "copy",
                str(output),
            ]
            subprocess.run(cmd, check=True, capture_output=True, text=True)
            return
        finally:
            list_path.unlink(missing_ok=True)

    with output.open("wb") as out_f:
        for part in parts:
            out_f.write(part.read_bytes())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Translate article by URL to Russian and generate MP3 voiceover."
    )
    parser.add_argument("url", help="Article URL")
    parser.add_argument(
        "-o",
        "--output-dir",
        default="output",
        help="Directory for output files (default: output)",
    )
    parser.add_argument(
        "--basename",
        default="",
        help="Base filename for outputs. Auto-generated if omitted.",
    )
    parser.add_argument(
        "--voice",
        default="ru-RU-SvetlanaNeural",
        help="Edge TTS voice (default: ru-RU-SvetlanaNeural)",
    )
    parser.add_argument("--rate", default="+0%", help="TTS speaking rate (default: +0%%)")
    parser.add_argument("--volume", default="+0%", help="TTS volume (default: +0%%)")
    parser.add_argument("--pitch", default="+0Hz", help="TTS pitch (default: +0Hz)")
    parser.add_argument(
        "--translation-chunk",
        type=int,
        default=DEFAULT_TRANSLATION_CHUNK,
        help=f"Chunk size for translation API (default: {DEFAULT_TRANSLATION_CHUNK})",
    )
    parser.add_argument(
        "--tts-chunk",
        type=int,
        default=DEFAULT_TTS_CHUNK,
        help=f"Chunk size for TTS requests (default: {DEFAULT_TTS_CHUNK})",
    )
    parser.add_argument(
        "--tts-concurrency",
        type=int,
        default=4,
        help="Parallel TTS chunk requests (default: 4)",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable SSL certificate verification when downloading page fallback.",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    print("[1/4] Extracting article text...", file=sys.stderr)
    try:
        source_text = extract_article_text(args.url, verify_ssl=not args.insecure)
    except SSLError:
        print(
            "SSL verification failed while fetching the page. "
            "Retry with --insecure if your network uses custom certificates.",
            file=sys.stderr,
        )
        return 2
    except Exception as exc:
        print(f"Failed to extract article text: {exc}", file=sys.stderr)
        return 2

    if not source_text:
        print("Could not extract article text from URL.", file=sys.stderr)
        return 2

    print("[2/4] Translating to Russian...", file=sys.stderr)
    try:
        translated = translate_text_to_russian(source_text, max_chars=args.translation_chunk)
    except Exception as exc:
        print(f"Translation failed: {exc}", file=sys.stderr)
        return 3

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    inferred = sanitize_filename(args.url.rstrip("/").split("/")[-1] or "article")
    base = sanitize_filename(args.basename) if args.basename else inferred
    txt_path = out_dir / f"{base}.ru.txt"
    mp3_path = out_dir / f"{base}.ru.mp3"

    print("[3/4] Saving translated text...", file=sys.stderr)
    txt_path.write_text(translated, encoding="utf-8")

    print("[4/4] Generating speech...", file=sys.stderr)
    try:
        asyncio.run(
            tts_to_mp3(
                text=translated,
                out_mp3=mp3_path,
                voice=args.voice,
                rate=args.rate,
                volume=args.volume,
                pitch=args.pitch,
                max_chars=args.tts_chunk,
                concurrency=args.tts_concurrency,
            )
        )
    except Exception as exc:
        print(f"TTS generation failed: {exc}", file=sys.stderr)
        return 4

    print(f"Done.\nText: {txt_path}\nAudio: {mp3_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
