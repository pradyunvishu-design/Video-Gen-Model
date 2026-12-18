"""Offline regression checks for optional historical scripts, not starter dependencies."""
import ast
import json
import os
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
VALIDATOR_USERS = ("finish_astra_episode", "finish_qwen21_thumbnails", "verify_fable_mythos_delivery")


def test_no_workstation_literals_in_legacy_sources():
    offenders = []
    for parent in ("scripts", "tools", "pipeline", "configs"):
        for source in (ROOT / parent).iterdir():
            if source.suffix not in {".py", ".cjs", ".json"} or not source.is_file():
                continue
            body = source.read_text(encoding="utf-8-sig")
            if re.search(r"(?i)\b[a-z]:[\\/]+(?:users|youtube automation)[\\/ ]", body):
                offenders.append(source.name)
    assert not offenders, offenders


@pytest.mark.parametrize("name", VALIDATOR_USERS)
def test_required_validator_wired_and_never_optional(name):
    tree = ast.parse((SCRIPTS / f"{name}.py").read_text(encoding="utf8"))
    methods = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call)
               and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
               and n.func.value.id == "portable"}
    assert {"thumbnail_validator", "validate_thumbnail"} <= methods


@pytest.fixture
def local(tmp_path, monkeypatch):
    from pipeline import legacy_paths as paths
    root = tmp_path / "test code with spaces"
    root.mkdir()
    monkeypatch.setattr(paths, "ROOT", root)
    monkeypatch.setattr(os, "environ", {})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(paths.shutil, "which", lambda _: None)
    return paths


def executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    path.chmod(0o700)
    return path


def test_optional_inputs_and_explicit_worker_settings(local, monkeypatch, tmp_path):
    (tmp_path / ".env.worker").write_text("FOR_TEST_ONLY=unrelated")
    assert local.worker_env() == local.ROOT / ".env.worker"
    assert local.asset("VIDEO_FABLE_MUSIC", "track.mp4") == local.ROOT / "local-inputs/track.mp4"
    monkeypatch.setenv("VIDEO_WORKER_ENV", "my files/worker settings.env")
    with pytest.raises(RuntimeError, match="VIDEO_WORKER_ENV"):
        local.worker_env()
    chosen = local.ROOT / "my files/worker settings.env"
    chosen.parent.mkdir()
    chosen.touch()
    assert local.worker_env() == chosen
    monkeypatch.setenv("VIDEO_FABLE_MUSIC", str(tmp_path / "approved clip.mp4"))
    assert local.asset("VIDEO_FABLE_MUSIC", "track.mp4") == tmp_path / "approved clip.mp4"


def test_required_local_tools_and_overrides(local, monkeypatch):
    with pytest.raises(RuntimeError, match="VIDEO_FFMPEG"):
        local.tool("ffmpeg")
    with pytest.raises(RuntimeError, match="Remotion"):
        local.remotion(local.ROOT)
    found = executable(local.ROOT / "tools/ffmpeg/bin/ffmpeg")
    monkeypatch.setattr(local.sys, "platform", "linux")
    assert local.tool("ffmpeg") == found
    explicit = executable(local.ROOT / "other FFMPEG")
    monkeypatch.setenv("VIDEO_FFMPEG", explicit.name)
    assert local.tool("ffmpeg") == explicit
    explicit.unlink()
    with pytest.raises(RuntimeError, match="VIDEO_FFMPEG"):
        local.tool("ffmpeg")
    monkeypatch.setattr(local.sys, "platform", "win32")
    exe = executable(local.ROOT / "node_modules/.bin/remotion.cmd")
    assert local.remotion(local.ROOT) == exe


def test_browser_and_fonts_with_portable_discovery(local, monkeypatch):
    monkeypatch.setattr(local.sys, "platform", "win32")
    monkeypatch.setenv("ProgramFiles", str(local.ROOT / "Program Files"))
    monkeypatch.setenv("WINDIR", str(local.ROOT / "Windows"))
    with pytest.raises(RuntimeError, match="VIDEO_BROWSER"):
        local.browser()
    chrome = executable(local.ROOT / "Program Files/Google/Chrome/Application/chrome.exe")
    assert local.browser() == chrome
    font = executable(local.ROOT / "Windows/Fonts/arialbd.ttf")
    assert local.font_path("arialbd.ttf") == font
    assert local.drawtext_font("arialbd.ttf").endswith("Windows/Fonts/arialbd.ttf")
    monkeypatch.setattr(local.sys, "platform", "darwin")
    monkeypatch.setattr(local, "MAC_APPS", local.ROOT / "Applications")
    mac = executable(local.MAC_APPS / "Google Chrome.app/Contents/MacOS/Google Chrome")
    assert local.browser() == mac
    monkeypatch.setattr(local.sys, "platform", "linux")
    monkeypatch.setattr(local.shutil, "which", lambda exe: str(chrome) if exe == "chromium" else None)
    assert local.browser() == chrome
    monkeypatch.setenv("VIDEO_FONT_BOLD", "path missing")
    monkeypatch.setenv("VIDEO_BROWSER", "path missing")
    with pytest.raises(RuntimeError, match="VIDEO_FONT_BOLD"):
        local.font_path("arialbd.ttf")
    with pytest.raises(RuntimeError, match="VIDEO_BROWSER"):
        local.browser()
    monkeypatch.setenv("VIDEO_FONT_BOLD", str(font))
    assert local.font_path("impact.ttf") == font


def test_absent_or_failed_validator_never_passes(local, monkeypatch):
    with pytest.raises(RuntimeError, match="VIDEO_THUMBNAIL_VALIDATOR"):
        local.thumbnail_validator()
    tool = local.ROOT / "test validators" / "check image.py"
    image = local.ROOT / "test image.jpg"
    image.write_bytes(b"demo")
    manifest = local.ROOT / "test manifest.json"
    manifest.touch()
    monkeypatch.setenv("VIDEO_THUMBNAIL_VALIDATOR", str(tool))
    with pytest.raises(RuntimeError, match="VIDEO_THUMBNAIL_VALIDATOR"):
        local.thumbnail_validator()
    tool.parent.mkdir()
    for value, status in [
        ("{}", 0), ("bad json", 0), ('{"passed":false}', 0),
        ('{"passed":true}', 1), ('{"passed":true}', 0),
        ('{"passed":true,"brand":{"checks":{"logo":false}}}', 0),
    ]:
        tool.write_text(f"print({value!r})\nraise SystemExit({status})")
        with pytest.raises(RuntimeError, match="validation"):
            local.validate_thumbnail(image, manifest)
    good = dict(passed=True, bytes=4, brand={"checks": {"logo": True}})
    tool.write_text("import sys\nassert sys.argv[2:] == " + repr(["--manifest", str(manifest), "--require-brand"])
                    + f"\nprint({json.dumps(good)!r})")
    assert local.validate_thumbnail(image, manifest) == good


def _definition(filename, name, **context):
    """Only execute the named real function; some historical modules run jobs on import."""
    source = ROOT / filename
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name]
    assert len(tree.body) == 1
    exec(compile(tree, str(source), "exec"), context)
    return context[name]


@pytest.mark.parametrize("name", VALIDATOR_USERS)
def test_missing_validator_stops_before_any_recipe_work(name, local):
    entrypoint = "package" if name == "finish_astra_episode" else "main"
    start = _definition(f"scripts/{name}.py", entrypoint, portable=local)
    with pytest.raises(RuntimeError, match="VIDEO_THUMBNAIL_VALIDATOR"):
        start()


@pytest.mark.parametrize("name", ["build_news_weekly_20260822_video", "render_news_weekly_custom_motion",
                                  "render_dreamx_editorial"])
def test_real_font_selection_uses_the_configured_weight(name, local, monkeypatch):
    from PIL import ImageFont

    regular = executable(local.ROOT / "regular face.ttf")
    bold = executable(local.ROOT / "bold face.ttf")
    monkeypatch.setenv("VIDEO_FONT_REGULAR", str(regular))
    monkeypatch.setenv("VIDEO_FONT_BOLD", str(bold))
    monkeypatch.setattr(ImageFont, "truetype", lambda path, size: (Path(path), size))
    font = _definition(f"scripts/{name}.py", "font", portable=local, ImageFont=ImageFont)
    assert font(34, False) == (regular, 34)
    assert font(55, True) == (bold, 55)
    label = _definition("pipeline/render_v2.py", "_source_label_filter", portable=local)
    assert local.drawtext_font("arialbd.ttf") in label("Test")


def test_actual_astra_call_uses_single_path_arguments_without_launching(local, monkeypatch):
    import hashlib
    import shutil

    renderer = executable(local.ROOT / "node bin/remotion")
    browser = executable(local.ROOT / "browser bin/chrome")
    monkeypatch.setenv("VIDEO_BROWSER", str(browser))
    monkeypatch.setenv("VIDEO_REMOTION", str(renderer))
    logo = local.ROOT / "remotion/public/brands/openai.svg"
    logo.parent.mkdir(parents=True)
    logo.write_text("<svg/>")
    commands = []
    render = _definition("scripts/render_astra_jobs_motion.py", "render",
                         __file__=__file__, portable=local, ROOT=local.ROOT, SOURCE=logo, OUT=local.ROOT / "out",
                         shutil=shutil, Path=Path, hashlib=hashlib, json=json, dump=lambda *args: None,
                         run=lambda command, cwd: commands.append((command, cwd)))
    render("demo", stills=True)
    assert len(commands) == 4
    for command, cwd in commands:
        assert command[:2] == [renderer, "still"] and f"--browser-executable={browser}" in command
        assert cwd == local.ROOT / "remotion"
    browser.unlink()
    with pytest.raises(RuntimeError, match="VIDEO_BROWSER"):
        render("demo", stills=True)
    assert len(commands) == 4


ASTRA = "scripts/produce_astra_episode.py"


@pytest.mark.parametrize("override", ["process", "explicit", "both", "default"])
def test_astra_env_obeys_selected_source(local, monkeypatch, override):
    from dotenv import dotenv_values

    (local.ROOT / ".env").write_text("GEMINI_API_KEY=repo\nYOUTUBE_API_KEY=repo\n")
    (local.ROOT / ".env.worker").write_text("GEMINI_API_KEY=worker\nOPENROUTER_API_KEY=worker\n")
    if override in {"explicit", "both"}:
        selected = local.ROOT / "approved settings.env"
        selected.write_text("GEMINI_API_KEY=file\nOPENROUTER_API_KEY=file\n")
        monkeypatch.setenv("VIDEO_WORKER_ENV", selected.name)
    if override in {"process", "both"}:
        monkeypatch.setenv("GEMINI_API_KEY", "process")
    read_env = _definition(ASTRA, "env", ROOT=local.ROOT, portable=local, os=os, dotenv_values=dotenv_values)
    values = read_env()
    assert values["GEMINI_API_KEY"] == {"process": "process", "explicit": "file",
                                         "both": "process", "default": "repo"}[override]
    explicit = override in {"explicit", "both"}
    assert values["OPENROUTER_API_KEY"] == ("file" if explicit else "worker")
    assert values.get("YOUTUBE_API_KEY") == (None if explicit else "repo")


def test_astra_probe_obeys_selected_executable(local, monkeypatch):
    tool = executable(local.ROOT / "custom tools/my ffprobe")
    monkeypatch.setenv("VIDEO_FFPROBE", str(tool.relative_to(local.ROOT)))
    calls = []
    probe = _definition(ASTRA, "probe", portable=local, json=json, run=lambda argv: calls.append(argv) or "{}")
    clip = local.ROOT / "test media.mp4"
    assert probe(clip) == {}
    assert calls == [[str(tool), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(clip)]]
    tool.unlink()
    with pytest.raises(RuntimeError, match="VIDEO_FFPROBE"):
        probe(clip)
    assert len(calls) == 1


@pytest.mark.parametrize("stage", ["discover", "review", "narrate"])
def test_astra_resolves_before_worker_imports(stage, local, monkeypatch):
    """Worker dotenv can populate os.environ on import. Never let it select this stage's key."""
    import builtins
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import nullcontext
    import hashlib
    from types import SimpleNamespace
    from dotenv import dotenv_values

    fields = ("YOUTUBE_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY")
    path = local.ROOT / "selected settings.env"
    path.write_text("".join(f"{field}=selected-{field}\n" for field in fields))
    monkeypatch.setenv("VIDEO_WORKER_ENV", path.name)
    read_env = _definition(ASTRA, "env", ROOT=local.ROOT, portable=local, os=os, dotenv_values=dotenv_values)
    seen = []

    class ReachedStub(Exception):
        pass

    def receive(value):
        seen.append(value)
        raise ReachedStub

    fake = SimpleNamespace(
        _youtube_get=lambda *a, api_key, **kw: receive(api_key), _video_details=None,
        GeminiTTSClient=lambda key, **kw: receive(key), concat_audio=None, make_silence=None, duration=None,
        capture_openrouter_usage=lambda usage: nullcontext(),
        call_openrouter=lambda *a, **kw: receive(fake.OPENROUTER_API_KEY),
    )

    def import_stub(name, globals=None, locals=None, fromlist=(), level=0):
        assert name in {"pipeline.youtube_broll", "pipeline.gemini_tts", "pipeline.render_v2", "pipeline.editorial"}
        for field in fields:
            os.environ.setdefault(field, "implicit-repo")
        return fake if fromlist else SimpleNamespace(editorial=fake)

    data = {"script_review.json": {"passed": True, "script_hash": "fixture"},
            "script.json": {"chapters": [{"id": "intro", "paragraphs": ["Example"]}]}}
    entry = _definition(ASTRA, stage, __builtins__=dict(vars(builtins), __import__=import_stub),
                        EP=local.ROOT, env=read_env, read=lambda p: data[p.name], sha=lambda p: "fixture",
                        json=json, hashlib=hashlib, ThreadPoolExecutor=ThreadPoolExecutor, DIRECTOR="")
    with pytest.raises(ReachedStub):
        entry()
    expected = {"discover": fields[0], "review": fields[2], "narrate": fields[1]}
    assert seen == ["selected-" + expected[stage]]


def test_astra_process_blank_suppresses_file_and_alias(local, monkeypatch):
    from dotenv import dotenv_values

    (local.ROOT / ".env").write_text("YOUTUBE_BACKUP_KEY=alias\nYOUTUBE_API_KEY=repo\n")
    monkeypatch.setenv("YOUTUBE_API_KEY", "")
    read_env = _definition(ASTRA, "env", ROOT=local.ROOT, portable=local, os=os, dotenv_values=dotenv_values)
    records = []
    discover = _definition(ASTRA, "discover", env=read_env, EP=local.ROOT, dump=lambda _, item: records.append(item))
    discover()
    assert records == [{"status": "key_unavailable"}]
