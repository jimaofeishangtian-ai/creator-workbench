"""Build a Douyin publishing draft from the selected local video."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from pydantic import BaseModel, Field, field_validator, model_validator

from .providers import DeepSeek, TaskError
from .task_context import check_cancelled


class Copy(BaseModel):
    title: str = Field(min_length=1, max_length=30)
    description: str = Field(min_length=1, max_length=850)
    tags: list[str] = Field(min_length=1, max_length=6)

    @field_validator("title", "description", mode="before")
    @classmethod
    def trim(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, values):
        tags = [tag.strip().lstrip("#") for tag in values]
        if any(not re.fullmatch(r"[\w\-·]{1,24}", tag) for tag in tags):
            raise ValueError("话题只能使用中文、字母、数字、下划线或连字符")
        return list(dict.fromkeys(tags))

    @model_validator(mode="after")
    def respect_caption_limit(self):
        if len(self.description) + sum(len(tag) + 2 for tag in self.tags) > 1000:
            raise ValueError("作品简介和话题合计不能超过 1000 字")
        return self


def local_transcript(store, path):
    from faster_whisper import WhisperModel

    settings = store.settings()
    options = dict(device="cpu", compute_type="int8", cpu_threads=8)
    try:
        name = settings["whisper_model"]
        model = WhisperModel(name, **options, local_files_only=True, download_root=str(store.root / "models"))
    except (OSError, RuntimeError, ValueError):
        try:
            model = WhisperModel(name, **options, local_files_only=True)
        except (OSError, RuntimeError, ValueError) as error:
            if not settings["transcription_download_approved"]:
                raise TaskError("model_download_required", "请在「我的」允许下载本机转写模型，或提供已有逐字稿") from error
            model = WhisperModel(name, **options, download_root=str(store.root / "models"))
    try:
        segments, _ = model.transcribe(path, vad_filter=True)
        lines = []
        for segment in segments:
            check_cancelled()
            lines.append(segment.text.strip())
            if sum(map(len, lines)) >= 16000:
                break
    except Exception as error:
        if isinstance(error, TaskError):
            raise
        raise TaskError("asr_failed", "本机转写失败，可粘贴已有逐字稿再生成") from error
    transcript = "\n".join(lines).strip()
    if not transcript:
        raise TaskError("no_speech", "未检测到清晰口播，请填写作品内容概要")
    return transcript[:16000]


def generate_copy(store, video, account, transcript):
    if not transcript:
        transcript = local_transcript(store, video["path"])
    result = DeepSeek(store).json(
        "douyin_publish_copy",
        {"文件名": video["name"], "目标账号": account["name"], "口播或内容概要": transcript},
        "为抖音生成简体中文作品主题、简介、话题与封面文案。仅返回 title（最多30字）、"
        "description（不含话题，建议50至120字）、tags（3至5条不带井号的相关话题）和"
        "cover_text（两行短文案，用换行隔开，总共最多18字）。尊重逐字稿的事实，结合文件名修正常见转写误识，勿编造数据。",
        900,
    )
    try:
        copy = Copy.model_validate(result)
        cover_text = str(result.get("cover_text") or copy.title).strip()[:18]
    except ValueError as error:
        raise TaskError("invalid_response", "模型生成的标题、简介或话题超出抖音字段要求，请重新生成") from error
    return copy, cover_text


def make_covers(path, folder, title, second):
    """Use one composited still in each of Creator Center's two cover ratios."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise TaskError("dependency_required", "生成封面需要本机安装 FFmpeg")
    font = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyhbd.ttc"
    if os.name != "nt":
        font = Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")
    if not font.is_file():
        raise TaskError("dependency_required", "缺少封面所需的中文字体")
    font_filter = font.as_posix().replace(":", r"\:")
    manual_lines = [line.strip() for line in title.splitlines() if line.strip()]
    title = " ".join(title.split())[:18]
    split = (len(title) + 1) // 2
    lines = [title[:split].strip(), title[split:].strip()] if len(title) > 10 else [title]
    if len(manual_lines) == 2 and all(len(line) <= 10 for line in manual_lines):
        lines = manual_lines
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="cover-", dir=folder) as stage:
        for index, line in enumerate(lines):
            Path(stage, f"line{index}.txt").write_text(line, encoding="utf-8")
        for kind, width, height in (("landscape", 960, 720), ("portrait", 720, 960)):
            target = Path(stage, f"{kind}.jpg")
            filters = [
                f"scale={width}:{height}:force_original_aspect_ratio=increase",
                f"crop={width}:{height}", "setsar=1",
                "drawbox=x=0:y=ih*0.70:w=iw:h=ih*0.30:color=0x111827:t=fill",
            ]
            points = [0.85] if len(lines) == 1 else [0.793, 0.902]
            for index, point in enumerate(points):
                filters.append(
                    f"drawtext=fontfile='{font_filter}':textfile=line{index}.txt:expansion=none:"
                    f"fontcolor=white:fontsize=64:x=(w-tw)/2:y=h*{point}-th/2"
                )
            vf = ",".join(filters)
            command = [
                ffmpeg, "-nostdin", "-v", "error", "-ss", str(second), "-i", str(path),
                "-vf", vf, "-frames:v", "1", "-q:v", "3", "-threads", "1", str(target),
            ]
            try:
                run = subprocess.run(command, cwd=stage, capture_output=True, timeout=35,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if run.returncode or not target.is_file():
                    raise OSError()
            except (OSError, subprocess.TimeoutExpired) as error:
                raise TaskError("cover_failed", "无法从成片生成封面，请确认视频可播放及 FFmpeg 支持文字绘制") from error
        for target in Path(stage).glob("*.jpg"):
            target.replace(folder / target.name)
