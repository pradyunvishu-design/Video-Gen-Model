"""Local-only FFmpeg assembly. The voice clock defines every cut."""
from __future__ import annotations

from array import array
from contextlib import closing, contextmanager, suppress
import os
import shutil
import stat
import tempfile
import threading
import time
import json
from math import ceil, pi, sin, isfinite
from pathlib import Path
import subprocess
import sys
import wave

from PIL import Image, ImageDraw

from ..composition_quality import audit_file, sha
from ..gemini_tts import write_pcm_wav
from .brief import Brief
from .setup import Problem
from .visuals import FPS, SIZE, _fit, frame

RATE = 24_000
SAMPLES = RATE // FPS
LOCAL = ["-protocol_whitelist", "file,pipe", "-f", "mov"]
FFMPEG = ["ffmpeg", "-nostdin", "-loglevel", "error", "-xerror", "-y"]


def demo_audio() -> bytes:
    """Two measured pitches, first in isolation then together, with soft edges."""
    samples = array("h")
    for frequencies in ((220,), (440,), (220, 440)):
        for index in range(RATE * 2):
            t = index / RATE
            gain = max(0, min(1, t * 16, (1.8 - t) * 3))
            samples.append(round(2300 * gain * sum(sin(2 * pi * f * t) for f in frequencies)))
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


@contextmanager
def _process(args, *, timeout, reading=False, label="encode"):
    """The watchdog covers blocking reads and writes, not just the final wait."""
    expired = threading.Event()
    reason = f"FFmpeg {label} failed. Check local media, encoders and free space."
    try:
        child = subprocess.Popen(args, stdin=subprocess.DEVNULL if reading else subprocess.PIPE,
                                 stdout=subprocess.PIPE if reading else subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise Problem(reason) from None

    def stop():
        expired.set()
        try:
            child.kill()
        except OSError:
            pass

    watchdog = threading.Timer(timeout, stop)
    watchdog.daemon = True
    watchdog.start()
    try:
        try:
            yield child
            if child.stdin:
                child.stdin.close()
            if child.wait(timeout=timeout) or expired.is_set():
                raise Problem(reason)
        except (Problem, OSError, subprocess.SubprocessError, ValueError) as exc:
            if expired.is_set():
                raise Problem(f"FFmpeg {label} timed out. Check the input or shorten the draft.") from None
            if isinstance(exc, Problem):
                raise
            raise Problem(reason) from None
    finally:
        watchdog.cancel()
        if child.poll() is None:
            try:
                child.kill()
            except OSError:
                pass
        for pipe in (child.stdin, child.stdout):
            if pipe:
                with suppress(OSError, ValueError):
                    pipe.close()
        with suppress(OSError, subprocess.TimeoutExpired):
            child.wait(timeout=5)


def _capture(args, *, timeout=30, limit=512_000):
    # Use a temporary file so a noisy/corrupt input cannot fill a pipe or RAM.
    try:
        with tempfile.TemporaryFile() as output:
            child = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + timeout
            try:
                while child.poll() is None:
                    if time.monotonic() >= deadline or os.fstat(output.fileno()).st_size > limit:
                        raise ValueError
                    time.sleep(.025)
                output.seek(0)
                data = output.read(limit + 1)
                if child.returncode or len(data) > limit:
                    raise ValueError
                return data
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
    except (ValueError, OSError, subprocess.SubprocessError):
        raise Problem("Media check failed or timed out. Verify the MP4 and installed FFmpeg tools.") from None


def _probe(path):
    raw = _capture(["ffprobe", "-v", "error", *LOCAL, "-show_entries",
                    "stream=codec_type,width,height,sample_aspect_ratio,duration,nb_frames:stream_side_data=rotation",
                    "-of", "json", str(path)])
    try:
        streams = json.loads(raw)["streams"]
        video, = (s for s in streams if s["codec_type"] == "video")
        if not isfinite(float(video["duration"])):
            raise ValueError
        return video, next((s for s in streams if s["codec_type"] == "audio"), {})
    except (KeyError, TypeError, ValueError):
        raise Problem("Use an MP4 with one video stream and a measurable duration.") from None


def _excerpt(path, start):
    return [*FFMPEG, "-ss", str(start), *LOCAL, "-i", str(path), "-map", "0:v:0", "-an", "-sn", "-dn"]


def _check_excerpt(index, path, start, count):
    if float(_probe(path)[0]["duration"]) < start + count / FPS:
        raise Problem(f"Clip {index} needs {count/FPS:.2f}s from its start. Supply a longer clip.")
    # Metadata can overstate the number of decodable frames. Verify before
    # advancing the lazy narration iterator, not after all speech requests.
    try:
        data = _capture([*_excerpt(path, start), "-vf", f"fps={FPS}", "-frames:v", str(count),
                         "-progress", "pipe:1", "-nostats", "-f", "null", "-"], timeout=60)
        if f"frame={count}".encode() not in data.splitlines():
            raise ValueError
    except (ValueError, Problem):
        raise Problem(f"Clip {index} cannot decode {count} frames from that start. Replace the excerpt.") from None


def _snapshot(path, destination):
    # The output root is private. Do not hard-link: in-place writes to the
    # original must not be able to change approved bytes under the decoder.
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with open(path, "rb", opener=lambda name, mode: os.open(name, mode | flags)) as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ValueError
            with destination.open("xb") as copy:
                shutil.copyfileobj(source, copy, length=1024 * 1024)
    except (ValueError, OSError):
        raise Problem("Unable to stage approved footage. Check file access and free space.") from None
    return destination


def check_clips(brief: Brief, folder: Path, *, snapshots: Path | None = None) -> dict[int, Path]:
    clips = {}
    for i, note in enumerate(brief.notes, 1):
        if not note.clip:
            continue
        clip = note.clip
        path = folder.resolve() / clip.filename
        if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
            raise Problem(f"Clip {i}: expected a matching, non-linked local MP4 next to the brief.")
        if snapshots is not None:
            copy = snapshots / clip.filename
            path = copy if copy.exists() else _snapshot(path, copy)
        if sha(path) != clip.sha256:
            raise Problem(f"Clip {i}: expected a matching, non-linked local MP4 next to the brief.")
        video, _ = _probe(path)
        if (video.get("width", 0) < 1280 or video.get("height", 0) < 720
                or video.get("width", 0) * 9 != video.get("height", 0) * 16
                or video.get("sample_aspect_ratio", "1:1") not in ("1:1", "N/A")
                or any(d.get("rotation") for d in video.get("side_data_list", []))
                or float(video.get("duration", 0)) - clip.start_seconds < 4):
            raise Problem(f"Clip {i}: use unrotated 16:9 MP4, 720p or higher, with enough remaining footage.")
        _fit(clip.attribution, 1460, 32, 24)
        clips[i] = path
    return clips


def _audible_take(pcm: bytes, index: int) -> None:
    """Pre-normalization signal floor, not proof of intelligible speech.

    Work on complete 20 ms windows, subtracting each window's DC component.
    A peak alone (a click) or a sustained sample offset is not a voice.
    """
    samples = array("h", pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    width = RATE // 50
    count = len(samples) // width
    active_floor = (32768 * 10 ** (-50 / 20)) ** 2
    take_floor = (32768 * 10 ** (-55 / 20)) ** 2
    active = run = longest = 0
    power = 0.0
    for start in range(0, count * width, width):
        block = samples[start:start + width]
        variance = sum(x * x for x in block) / width - (sum(block) / width) ** 2
        power += variance
        if variance >= active_floor:
            active += 1
            run += 1
            longest = max(longest, run)
        else:
            run = 0
    if power < count * take_floor or active < max(15, ceil(count / 10)) or longest < 4:
        raise Problem(f"Voice {index} effectively silent or too little sustained audio. "
                      "Check the recording level and use a complete spoken take.")


def timeline(brief, scenes, voices, clips):
    audio = bytearray()
    rows = []
    for i, (note, scene, take) in enumerate(zip(brief.notes, scenes, voices, strict=True), 1):
        spec = scene.motion(i, brief.theme, note.source_url.host.removeprefix("www."))
        if take is None:
            pcm = demo_audio()
        else:
            try:
                with wave.open(str(take), "rb") as wav:
                    if (wav.getsampwidth(), wav.getnchannels(), wav.getframerate()) != (2, 1, RATE):
                        raise Problem(f"Voice {i} must be 24 kHz mono PCM16.")
                    pcm = wav.readframes(wav.getnframes())
                    if len(pcm) != 2 * wav.getnframes() or not any(pcm):
                        raise Problem(f"Voice {i} is silent or truncated. Check this take.")
            except (EOFError, wave.Error):
                raise Problem(f"Voice {i} is not a readable WAV file.") from None
        duration = len(pcm) / (2 * RATE)
        if not 0.75 <= duration <= 19.7:
            raise Problem(f"Voice {i} outside 0.75–19.7 s. Adjust that line and retry.")
        if take is not None:
            _audible_take(pcm, i)
        seconds = max(4 if note.clip or note.animation else spec.minimum_seconds(), duration + 0.28)
        if take and seconds - duration > 1.5:
            raise Problem(f"Voice {i} too short for the graphic. Reduce the on-screen words or check the take.")
        count = ceil(seconds * FPS)
        if note.clip:
            _check_excerpt(i, clips[i], note.clip.start_seconds, count)
        if note.animation and count != note.animation.seconds * FPS:
            raise Problem(f"Animation {i}: the voice plus pause must fit four seconds. Shorten the take.")
        rows.append((spec.model_copy(update={"duration_seconds": count / FPS}), count))
        audio.extend(pcm)
        audio.extend(bytes(count * SAMPLES * 2 - len(pcm)))
    return rows, bytes(audio)


def _clip_frames(path, clip, count):
    args = [*_excerpt(path, getattr(clip, "start_seconds", 0)), "-vf", f"fps={FPS},scale=1920:1080",
            "-frames:v", str(count), "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
    with _process(args, timeout=120, reading=True, label="excerpt decode") as process:
        for _ in range(count):
            raw = process.stdout.read(SIZE[0] * SIZE[1] * 3)
            if len(raw) != SIZE[0] * SIZE[1] * 3:
                raise Problem("The selected excerpt ended early or could not be decoded.")
            pic = Image.frombytes("RGB", SIZE, raw)
            draw = ImageDraw.Draw(pic)
            font = _fit(clip.attribution, 1460, 32, 24)
            draw.rectangle((140, 910, 194 + font.getlength(clip.attribution), 972), fill="#111312")
            draw.line((141, 910, 141, 972), fill="#83938c", width=3)
            draw.text((168, 941), clip.attribution, fill="white", font=font, anchor="lm")
            yield pic


def normalize_animation(source, target):
    """A four-second 480p illustration, never native 1080p or proof of relevance."""
    stream, audio = _probe(source)
    w, h = stream["width"], stream["height"]
    if (not (448 <= h <= 512 and 784 <= w <= 928 and abs(w / h - 16 / 9) <= .03)
            or any(d.get("rotation") for d in stream.get("side_data_list", []))
            or stream.get("sample_aspect_ratio", "1:1") not in ("1:1", "N/A")
            or not 4 <= float(stream["duration"]) <= 4.2):
        raise Problem("Invalid animation geometry or duration.")
    raw = _capture([*_excerpt(source, 0), "-vf", "fps=2,scale=160:90,format=gray",
                    "-frames:v", "8", "-f", "rawvideo", "pipe:1"])
    pixels = 160 * 90
    if len(raw) != 8 * pixels:
        raise Problem("Animation too short.")
    active = 0
    for offset in range(pixels, len(raw), pixels):
        deltas = [abs(a - b) for a, b in zip(raw[offset-pixels:offset], raw[offset:offset+pixels])]
        active += sum(deltas) >= pixels * .08 and sum(d >= 4 for d in deltas) >= pixels * .002
    if active < 2:
        raise Problem("Animation appears static.")
    filters = ("hqdn3d=0.6:0.4:0:0,scale=1920:1080:flags=lanczos:force_original_aspect_ratio=increase,"
               "crop=1920:1080,setsar=1,unsharp=5:5:0.3:3:3:0,fps=30,format=yuv420p")
    _capture([*_excerpt(source, 0), "-vf", filters, "-frames:v", "120", "-map_metadata", "-1",
              "-c:v", "libx264", "-threads", "4", "-preset", "fast", "-crf", "18", str(target)], timeout=90)
    video, sound = _probe(target)
    if (sound or int(video["nb_frames"]) != 120 or float(video["duration"]) != 4
            or not audit_file(target, expected_seconds=4, silent_target=True)["technical_passed"]):
        raise Problem("Normalized animation failed decoding.")
    return {"source_dimensions": [w, h], "source_audio_removed": bool(audio),
            "active_frame_pairs": active, "upscaled_from_low_resolution": True}


def assemble(brief, clips, rows, pcm, output, *, demo=False):
    """Encode once, using an exact integral number of samples per video frame."""
    audio = output / "soundtrack.wav"
    write_pcm_wav(audio, pcm, sample_rate=RATE)
    target = output / "preview.mp4"
    poster = output / "poster.png"
    command = [*FFMPEG, "-f", "rawvideo", "-pix_fmt", "rgb24", "-video_size", "1920x1080",
               "-framerate", str(FPS), "-i", "pipe:0", "-i", str(audio),
               "-map", "0:v:0", "-map", "1:a:0", "-c:v", "libx264", "-preset", "veryfast",
               "-threads", "4", "-crf", "17", "-pix_fmt", "yuv420p",
               "-af", "loudnorm=I=-18:TP=-2:LRA=8", "-ar", "48000",
               "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(target)]
    with _process(command, timeout=min(1800, 90 + len(rows) * 80)) as process:
        for i, (spec, count) in enumerate(rows, 1):
            if i in clips:
                note = brief.notes[i-1]
                frames = _clip_frames(clips[i], note.clip or note.animation, count)
            else:
                tones = (220, 440) if demo and i == 1 else ()
                frames = (frame(spec, j / (count - 1), tones=tones) for j in range(count))
            with closing(frames):
                for j, image in enumerate(frames):
                    if i == 1 and j == round(count * 0.9):
                        image.save(poster)
                    process.stdin.write(image.tobytes())
    expected = len(pcm) / (2 * RATE)
    try:
        report = audit_file(target, expected_seconds=expected)
        video, audio_track = _probe(target)
        if (not report["technical_passed"] or int(video.get("nb_frames", 0)) != round(expected * FPS)
                or abs(float(audio_track["duration"]) - expected) > 0.08):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise Problem("Output failed full-file decoding, duration or audio checks. Check the source files.") from None
    return report
