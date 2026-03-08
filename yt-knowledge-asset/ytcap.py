#!/usr/bin/env python3
"""ytcap.py — YouTube → Knowledge Asset (Markdown / Obsidian-ready)

macOS-first MVP.

What it does
- Fetches YouTube metadata and chapters (via yt-dlp)
- Downloads English subtitles (srv3 preferred)
- Produces a Markdown file containing:
  - YAML frontmatter
  - High-level framework (Chinese, keep English terms)
  - MECE structured outline (ordered list)
  - Chapter-by-chapter: timestamp link + Chinese summary + EN/ZH line-by-line

Requirements (macOS)
- python3
- yt-dlp
- Chrome (for cookies import: --cookies-from-browser chrome)

Environment
- DEEPSEEK_API_KEY must be set

Usage
  python3 ytcap.py <YouTube URL> [--output-dir <dir>] [--mode full|fast] [--no-cookies]

Notes
- Default mode is `full` (M2): bilingual + full retention.
- `fast` mode skips the bilingual transcript and generates only framework + structured notes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

from openai import OpenAI


DEFAULT_MODEL = "deepseek-chat"
DEFAULT_BASE_URL = "https://api.deepseek.com"


SYSTEM_PROMPT_FRAMEWORK = """你是一位知识提炼专家。我会给你一个播客/视频的完整文字记录，请你提炼顶层框架。

要求：
- 用中文输出
- 保留英文专业术语（括号注明中文）
- 不要翻译原文，只做提炼

输出格式严格如下（不要输出任何其他内容）：

**核心主张**：（一句话，说明说话者最核心、最可辩护的观点）

**主要观点**：
1. **[关键词]**：（2-3句，说明论点 + 支撑逻辑）
2. **[关键词]**：（2-3句）
3. **[关键词]**：（2-3句）
（共3-6条，每条必须是独立可辩护的主张，不是事实罗列）

**关键概念**：
- **Term（术语）**：（定义 + 为什么重要）
（只列说话者重新定义或特别强调的概念，不超过8个）

**最反直觉的点**：（一句话，说明最颠覆常识的论断）"""


SYSTEM_PROMPT_STRUCTURED = """你是一位结构化笔记专家。基于以下视频完整文字记录，生成一份结构化清单笔记。

要求：
- 有序列表，2-3层层级，通过缩进控制层级
- 关键词前置，每行一个完整信息点
- MECE原则：分类互斥且完全穷尽
- 保留所有数据、案例、人名、专有名词
- 保留英文专业术语（括号注明中文）
- 禁用一级标题(#)，全部用有序列表
- 每行信息密度高，相关信息合并同行
- 用**粗体**标注关键词

直接输出列表内容，不要有任何前言或说明。"""


SYSTEM_PROMPT_CHAPTER = """你是一位双语阅读辅助助手。请处理以下视频章节，完成以下任务：

1. 生成2-3句中文摘要
2. 将原文逐句翻译，英文一句、中文一句交替排列

摘要要求：
- 第一句：核心话题
- 第二句：最重要的论点或结论
- 第三句（可选）：反直觉内容或具体数据
- 保留英文专业术语，括号注中文
- 不要以"本章"开头

翻译要求：
- 保留口语感，不要书面腔
- 每个英文句子单独一行
- 紧接着是对应的中文翻译，单独一行
- 句子之间空一行
- >> 符号表示说话人切换，替换为空行分隔，不要保留>>符号
- 删除所有 > < & 等HTML实体（如果出现，直接用对应符号或删除）

严格按以下格式输出，不要输出任何其他内容：

## [{timestamp}](https://www.youtube.com/watch?v={video_id}&t={seconds}s) {chapter_title}

> 📝 **章节摘要**：（你生成的中文摘要）

（逐句双语内容，英文一行，中文一行，句间空行）

---"""


@dataclass(frozen=True)
class Chapter:
    title: str
    start_time: float


def die(message: str, exit_code: int = 1) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(exit_code)


def require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        die(
            f"❌ Missing env var {name}.\n"
            f"\n"
            f"Set it like:\n"
            f"  export {name}=\"...\"\n"
        )
    return value


def require_command(cmd: str) -> None:
    if shutil.which(cmd) is None:
        die(f"❌ Required command not found: {cmd}\nInstall it first and re-run.")


def seconds_to_hms(seconds: float) -> str:
    seconds_int = int(seconds)
    hours = seconds_int // 3600
    minutes = (seconds_int % 3600) // 60
    secs = seconds_int % 60
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def clean_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    text = text.replace("&#39;", "'").replace("&quot;", '"')
    text = re.sub(r"\s*>>\s*", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def run_yt_dlp(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["yt-dlp", *args],
        capture_output=True,
        text=True,
    )


def get_video_info(url: str, use_cookies: bool) -> dict:
    print("📥 Fetching video metadata...")
    args = ["--dump-json", "--no-playlist"]
    if use_cookies:
        args += ["--cookies-from-browser", "chrome"]
    args.append(url)

    result = run_yt_dlp(args)
    if result.returncode != 0:
        die(f"❌ Failed to fetch video info:\n{result.stderr}")

    return json.loads(result.stdout)


def download_subtitles(url: str, tmpdir: str, use_cookies: bool) -> tuple[str, str]:
    print("📥 Downloading subtitles...")
    for fmt in ["srv3", "srv2", "srv1", "vtt"]:
        args = [
            "--write-sub",
            "--write-auto-sub",
            "--sub-lang",
            "en",
            "--sub-format",
            fmt,
            "--skip-download",
            "--no-playlist",
        ]
        if use_cookies:
            args += ["--cookies-from-browser", "chrome"]
        args += ["-o", f"{tmpdir}/%(id)s", url]

        _ = run_yt_dlp(args)
        for filename in os.listdir(tmpdir):
            if filename.endswith(f".{fmt}") or (fmt == "vtt" and filename.endswith(".vtt")):
                print(f"   ✅ Subtitle format: {fmt}")
                return os.path.join(tmpdir, filename), fmt

    die("❌ No subtitles found (en).")


def parse_srv3(filepath: str) -> list[tuple[float, str]]:
    import xml.etree.ElementTree as ET

    tree = ET.parse(filepath)
    root = tree.getroot()
    results: list[tuple[float, str]] = []
    for p in root.iter("p"):
        t_ms = int(p.get("t", 0))
        start_s = t_ms / 1000.0
        text = clean_text("".join(p.itertext()).strip())
        if text:
            results.append((start_s, text))
    return results


def parse_vtt_clean(filepath: str) -> list[tuple[float, str]]:
    content = Path(filepath).read_text(encoding="utf-8")
    lines = content.split("\n")
    end_to_best: dict[float, tuple[float, str]] = {}

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if "-->" in line:
            match = re.match(
                r"(\d{2}):(\d{2}):(\d{2})\.(\d{3})\s-->\s(\d{2}):(\d{2}):(\d{2})\.(\d{3})",
                line,
            )
            if match:
                h1, m1, s1, ms1, h2, m2, s2, ms2 = map(int, match.groups())
                start_s = h1 * 3600 + m1 * 60 + s1 + ms1 / 1000
                end_s = h2 * 3600 + m2 * 60 + s2 + ms2 / 1000

                i += 1
                parts: list[str] = []
                while i < len(lines) and lines[i].strip():
                    parts.append(lines[i].strip())
                    i += 1

                text = clean_text(" ".join(parts))
                if text:
                    key = round(end_s, 1)
                    current = end_to_best.get(key)
                    if current is None or len(text) > len(current[1]):
                        end_to_best[key] = (start_s, text)
                continue
        i += 1

    return sorted(end_to_best.values(), key=lambda x: x[0])


def align_chapters(chapters: list[Chapter], subtitle_path: str, fmt: str) -> dict[int, str]:
    if fmt in ("srv3", "srv2", "srv1"):
        try:
            timed_texts = parse_srv3(subtitle_path)
        except Exception:
            timed_texts = parse_vtt_clean(subtitle_path)
    else:
        timed_texts = parse_vtt_clean(subtitle_path)

    chapter_texts: dict[int, str] = {}
    for idx, chapter in enumerate(chapters):
        start = chapter.start_time
        end = chapters[idx + 1].start_time if idx + 1 < len(chapters) else float("inf")
        texts = [t for ts, t in timed_texts if start <= ts < end]
        chapter_texts[idx] = " ".join(texts)
    return chapter_texts


def call_deepseek(
    client: OpenAI,
    system_prompt: str,
    user_content: str,
    *,
    max_tokens: int,
) -> str:
    response = client.chat.completions.create(
        model=DEFAULT_MODEL,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        temperature=0.3,
        max_tokens=max_tokens,
    )
    return response.choices[0].message.content or ""


def safe_filename(title: str, max_len: int = 80) -> str:
    cleaned = re.sub(r"[^\w\s\u4e00-\u9fff-]", "", title).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:max_len].strip() or "Untitled"


def build_chapters(info: dict) -> list[Chapter]:
    raw = info.get("chapters") or []
    if raw:
        return [Chapter(title=c.get("title", ""), start_time=float(c.get("start_time", 0))) for c in raw]

    duration = int(info.get("duration", 0))
    if duration <= 0:
        return [Chapter(title="Part 1", start_time=0.0)]

    chunk = 600
    chapters: list[Chapter] = []
    t = 0
    idx = 1
    while t < duration:
        chapters.append(Chapter(title=f"Part {idx}", start_time=float(t)))
        t += chunk
        idx += 1

    print(f"   ⚠️ No chapters found; auto-split into {len(chapters)} parts")
    return chapters


def write_header(
    *,
    output_path: Path,
    title: str,
    channel: str,
    upload_date: str,
    url: str,
    framework: str,
    structured: str,
) -> None:
    yaml_date = upload_date
    content = f"""---
title: "{title}"
channel: "{channel}"
date: "{yaml_date}"
url: "{url}"
status: inbox
tags:
  - youtube-source
---

# {title}

> 📺 {channel} · {yaml_date} · [Watch on YouTube]({url})

---

## 🧭 Framework

{framework}

---

## 📋 Structured Notes (MECE)

{structured}

---

"""
    output_path.write_text(content, encoding="utf-8")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    parser.add_argument("--output-dir", default=str(Path.cwd() / "output"))
    parser.add_argument("--mode", choices=["full", "fast"], default="full")
    parser.add_argument("--no-cookies", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)

    require_command("yt-dlp")

    api_key = require_env("DEEPSEEK_API_KEY")
    client = OpenAI(api_key=api_key, base_url=DEFAULT_BASE_URL)

    url = args.url
    use_cookies = not args.no_cookies

    info = get_video_info(url, use_cookies)
    video_id = info.get("id", "")
    title = info.get("title", "Untitled")
    channel = info.get("uploader", "Unknown")
    upload_date_raw = info.get("upload_date", "")
    upload_date = upload_date_raw
    if upload_date_raw and len(upload_date_raw) == 8:
        upload_date = f"{upload_date_raw[:4]}-{upload_date_raw[4:6]}-{upload_date_raw[6:]}"

    today = datetime.now().strftime("%Y-%m-%d")
    output_dir = Path(args.output_dir).expanduser()
    output_dir.mkdir(parents=True, exist_ok=True)

    output_filename = f"{today} - {safe_filename(title)}.md"
    output_path = output_dir / output_filename

    checkpoint_path = Path(tempfile.gettempdir()) / f"ytcap_checkpoint_{video_id}.json"
    checkpoint: dict = {}
    if checkpoint_path.exists():
        try:
            checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            print(f"🔄 Resuming from chapter {checkpoint.get('last_chapter', -1) + 2}")
        except Exception:
            checkpoint = {}

    chapters = build_chapters(info)
    print(f"✅ Video: {title}")
    print(f"   Channel: {channel}")
    print(f"   Chapters: {len(chapters)}")

    with tempfile.TemporaryDirectory() as tmpdir:
        subtitle_path, fmt = download_subtitles(url, tmpdir, use_cookies)
        chapter_texts = align_chapters(chapters, subtitle_path, fmt)

    full_text = "\n\n".join(
        [f"[{chapters[i].title}]\n{chapter_texts.get(i, '')}" for i in range(len(chapters))]
    )

    start_chapter = int(checkpoint.get("last_chapter", -1)) + 1

    if start_chapter == 0:
        print("\n🤖 Generating framework...")
        framework = call_deepseek(
            client,
            SYSTEM_PROMPT_FRAMEWORK,
            full_text[:80000],
            max_tokens=2000,
        )

        print("🤖 Generating structured notes...")
        structured = call_deepseek(
            client,
            SYSTEM_PROMPT_STRUCTURED,
            full_text[:60000],
            max_tokens=6000,
        )

        write_header(
            output_path=output_path,
            title=title,
            channel=channel,
            upload_date=upload_date,
            url=url,
            framework=framework,
            structured=structured,
        )
        print(f"✅ Header written: {output_path}")

    if args.mode == "fast":
        print("⚡ fast mode: skipping bilingual transcript")
        if checkpoint_path.exists():
            checkpoint_path.unlink(missing_ok=True)
        print(f"🎉 Done: {output_path}")
        return 0

    for idx in range(start_chapter, len(chapters)):
        chapter = chapters[idx]
        chapter_seconds = int(chapter.start_time)
        timestamp = seconds_to_hms(chapter_seconds)
        chapter_text = chapter_texts.get(idx, "")

        if not chapter_text.strip():
            print(f"⏭️  [{idx+1}/{len(chapters)}] {chapter.title} (empty, skipped)")
            continue

        print(f"🤖 [{idx+1}/{len(chapters)}] {chapter.title}...")
        user_content = f"章节标题：{chapter.title}\n时间戳：{timestamp}\n\n英文原文：\n{chapter_text}"

        system = (
            SYSTEM_PROMPT_CHAPTER.replace("{timestamp}", timestamp)
            .replace("{chapter_title}", chapter.title)
            .replace("{video_id}", video_id)
            .replace("{seconds}", str(chapter_seconds))
        )

        try:
            result = call_deepseek(client, system, user_content, max_tokens=4000)
        except Exception as e:
            die(f"❌ Chapter {idx+1} failed: {e}")

        with output_path.open("a", encoding="utf-8") as f:
            f.write(result + "\n\n")

        checkpoint["last_chapter"] = idx
        checkpoint["video_id"] = video_id
        checkpoint_path.write_text(json.dumps(checkpoint), encoding="utf-8")

    checkpoint_path.unlink(missing_ok=True)
    print(f"\n🎉 Done: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
