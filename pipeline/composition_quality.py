"""Local full-file technical audits, separate from human editorial acceptance.

No network, models or provider charges. Frame sampling flags review candidates;
it does not claim that a frozen chart is inherently bad or judge factual relevance.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
import tempfile
from pathlib import Path

from .project_store import canonical_hash

VERSION = 'full-length-quality-v2'
_TIMESTAMP = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?')


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _run(args, should_cancel=None):
    # Files avoid PIPE deadlock and unbounded logs during long, noisy decodes.
    import os
    import time
    with tempfile.TemporaryFile(mode='w+b') as output:
        process = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT)
        try:
            start = time.monotonic()
            while process.poll() is None:
                if should_cancel and should_cancel():
                    raise InterruptedError('quality audit canceled')
                if os.fstat(output.fileno()).st_size > 8_000_000:
                    raise ValueError('quality audit log limit exceeded')
                if time.monotonic() - start > 3600:
                    raise ValueError('quality audit exceeded one hour; retry a smaller file')
                time.sleep(.15)
            output.seek(0)
            raw = output.read(8_000_001)
            if len(raw) > 8_000_000:
                raise ValueError('quality audit log limit exceeded')
            return process.returncode, raw.decode('utf-8', errors='replace')
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def _intervals(log, label, duration):
    start = None
    result = []
    for marker, token in re.findall(rf'\b{label}_(start|end):[ \t]*(\S*)', log):
        value = float(token) if _TIMESTAMP.fullmatch(token) else None
        if value is not None and not math.isfinite(value):
            value = None
        if marker == 'start':
            start = max(0.0, value) if value is not None else None
            continue
        end = min(duration, value) if value is not None else None
        if start is not None and end is not None and start < end:
            result.append({'start': start, 'end': end})
        start = None
    if start is not None and start < duration:
        result.append({'start': start, 'end': duration})
    return result


def audit_file(path, *, expected_seconds=None, expected_resolution=(1920, 1080),
               should_cancel=None, silent_target=False):
    path = Path(path).resolve(strict=True)
    if not path.is_file() or path.suffix.lower() not in {'.mp4', '.mov', '.mkv', '.webm'}:
        raise ValueError('a local video file is required')
    if should_cancel and should_cancel():
        raise InterruptedError('quality audit canceled')
    digest = sha(path)
    code, raw = _run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe', '-show_format', '-show_streams', '-of', 'json', str(path)], should_cancel)
    if code:
        raise ValueError('video probe failed; file may be incomplete or corrupt')
    probe = json.loads(raw)
    streams = probe.get('streams', [])
    video = next((s for s in streams if s.get('codec_type') == 'video'), {})
    audio = next((s for s in streams if s.get('codec_type') == 'audio'), {})
    duration = float(probe.get('format', {}).get('duration', 0))
    if not math.isfinite(duration) or not 0 < duration <= 14400:
        raise ValueError('audit duration must be between zero and four hours')
    if expected_seconds is not None and (not math.isfinite(expected_seconds) or expected_seconds <= 0):
        raise ValueError('expected duration must be positive and finite')
    # Decode every frame and audio packet. Analysis is downscaled only AFTER decoding.
    args = ['ffmpeg', '-hide_banner', '-nostdin', '-nostats', '-xerror', '-protocol_whitelist', 'file,pipe', '-i', str(path),
            '-map', '0:v:0', '-map', '0:a:0?', '-vf',
            'scale=320:180,fps=2,blackdetect=d=0.8:pix_th=0.10,freezedetect=n=-45dB:d=12']
    if audio:
        args += ['-af', 'silencedetect=n=-45dB:d=2,volumedetect']
    args += ['-f', 'null', '-']
    code, log = _run(args, should_cancel)
    if sha(path) != digest:
        raise ValueError('video changed during audit; retry current bytes')
    checks = {'complete_decode': code == 0,
              'exact_1080p': (video.get('width'), video.get('height')) == expected_resolution,
              'h264': video.get('codec_name') == 'h264',
              'duration_matches': expected_seconds is None or abs(duration - expected_seconds) <= max(2, expected_seconds * .05)}
    peak = re.search(r'max_volume:\s*(-?[0-9.]+) dB', log)
    average = re.search(r'mean_volume:\s*(-?[0-9.]+) dB', log)
    volume = {'peak_dbfs': float(peak[1]) if peak else None,
              'mean_dbfs': float(average[1]) if average else None}
    if silent_target:
        checks['no_audio'] = not audio
    else:
        checks['aac_audio'] = audio.get('codec_name') == 'aac'
        checks['audible_audio'] = volume['mean_dbfs'] is not None and volume['mean_dbfs'] > -55
    intervals = {'black': _intervals(log, 'black', duration),
                 'freeze': _intervals(log, 'freeze', duration),
                 'silence': _intervals(log, 'silence', duration)}
    report = {'version': VERSION, 'video_sha256': digest, 'duration_seconds': duration,
        'expected_seconds': expected_seconds, 'checks': checks, 'technical_passed': all(checks.values()),
        'audio': volume, 'review_intervals': intervals,
        'editorial_status': 'human_review_required', 'paid_calls': 0, 'publishing_enabled': False,
        'limitations': ['Full-file decode is not a semantic or aesthetic review.',
            'Black, silence and freeze candidates require contextual review, not automatic rejection.',
            'Audio levels cannot establish naturalness, identity or factual accuracy.'],
        'review_dimensions': ['story clarity', 'claim support', 'clip-to-narration relevance',
            'pacing and repetition', 'graphic readability', 'voice intelligibility and consistency']}
    if silent_target:
        report['audio_target'] = 'silent'
    report['report_hash'] = canonical_hash(report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('videos', type=Path, nargs='+')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--silent-target', action='store_true',
                        help='Require every supplied video to have zero audio streams.')
    args = parser.parse_args()
    reports = [{'filename': path.name, 'report': audit_file(path, silent_target=args.silent_target)}
               for path in args.videos]
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({'version': VERSION, 'reports': reports,
        'claim': 'Existing-render technical baseline, not proof of new end-to-end generation.'}, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
