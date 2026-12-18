# Generate a local video

The **starter** is a small, offline-first path through the video pipeline.
It makes an English, landscape review draft using supplied source notes,
a script or both, plus optional footage. It does not research the web, clone
voices, search for footage, train a model, schedule jobs or publish a video.
The offline demo is a **technical verification** of local rendering, not
a production showcase or a speech test. It and the local-only render keep
all inputs on your machine. There is no worker import route: `output/starter/`,
`starter_…` IDs and relative artifact names are for standalone review, not an
n8n/worker handoff. A supplied clip uses `asset_type: provided_clip`. Older
consumers with a closed list of shot types may reject it; do not relabel it
as an official demo to force compatibility.
The [optional animation route](ANIMATION.md) uploads a reviewed image and
action prompt to Magic Hour and downloads the resulting illustration.

## 1. Check the tools

Unzip the download first. Open Terminal or PowerShell **in the folder
containing `requirements-starter.txt`** (`video-pipeline` for the ZIP).
Use the starter requirements, not the larger worker's `requirements.txt`.

| Prerequisite | Where to get it if missing |
| --- | --- |
| Python 3.13 recommended, 3.12 minimum, with pip and venv | [Python downloads](https://www.python.org/downloads/) |
| FFmpeg **and** ffprobe on PATH, including libx264, AAC, loudnorm, scale, fps and the detection filters | [FFmpeg downloads](https://ffmpeg.org/download.html) |
| Four direct Python dependencies, plus dependencies resolved by pip | [Pillow](https://pypi.org/project/pillow/), [pydantic](https://pypi.org/project/pydantic/), [python-dotenv](https://pypi.org/project/python-dotenv/), [requests](https://pypi.org/project/requests/) |

Use a trusted FFmpeg build. Check `ffmpeg -version` and `ffprobe -version`
in a new terminal after installing. No Node, browser, GPU, Docker, n8n or
provider account is required for the offline path.

**Already set up?** Skip installation, activate that environment, and run
`python --version` and the offline checks below. Otherwise the following
one-time setup needs permission to download packages from PyPI. These are
version ranges, not a locked environment. Do not run the install on a
managed computer without approval.

macOS / Linux:

```sh
python3.13 --version
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-starter.txt
```

Windows PowerShell:

```powershell
py -3.13 --version
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-starter.txt
```

If using 3.12, substitute `python3.12` or `py -3.12` in both commands.
After activation use `python` for every command, including pip. If activation
is restricted, use `.venv/bin/python` or `.\.venv\Scripts\python.exe` in
place of `python`. Do not change script policy. Re-activate in new shells.

**Verification scope:** the local offline path was exercised on an existing
Apple silicon Mac environment with Python 3.13, not a clean installation.
Python 3.12, other OSes, fresh package resolution and live accounts need
separate verification.

## 2. Verify without accounts or charges

```sh
python -m pipeline.starter doctor
python -m pipeline.starter demo
python -m pipeline.starter generate examples/starter/brief.json
python -m pipeline.starter generate examples/starter/scripted.json
```

You should see a successful preflight, a local **18.9-second** video path
(three examples with test tones, not speech), and two call estimates: 5 and
3. These commands do not load your keys or contact providers. Open the
printed MP4 in a video player. Repeating `demo` should say **Reused**.
For these two examples the estimates are maximum **requests**, not prices. The starter never installs
missing tools for you.

## 3. Choose your inputs

Copy one of the JSON examples to a private folder such as `local-inputs/`.
Keep examples in the repository free of personal data. Replace the sample
content, not just the topic.

- [Notes only](../examples/starter/brief.json): the writer and a separate
  reviewer use your evidence. Put notes in presentation order. The reviewer
  compares claims to supplied text; it does **not** visit the URLs or establish
  that your notes are true.
- [Scripted](../examples/starter/scripted.json): supply a `script` for every
  note. No model writes or validates your claims. This mode is for scripts
  you have already checked. Never mix scripted and unscripted notes.
- Use `version: 1`, a `topic`, and 1–20 notes. Each requires an HTTPS
  `source_url` without credentials, query, or fragment, and an `evidence`
  string of 20–1,800 characters. Links are citations, not media to fetch.
- Optional: `audience`, `theme` (`slate`, `paper`, `charcoal`) and `format`
  (`explainer`, `tutorial`, `comparison`, `history`, `science`, `case_study`,
  `documentary` or `news`). These choose a writing playbook, not a new model.
- For a scripted beat use a 3–48 character `headline`, `layout` of
  `process`, `comparison` or `checklist`, 2–3 short, distinct `labels`
  (26 characters each at most), and a `narration` line. Use printable
  English text for display. Aim for 16–32 spoken words and at most 45
  words / 420 characters per beat. Split long lines at a complete thought.

### Optional: use your own footage

Add a `clip` object to a note instead of showing its graphic. Use only
material you have the right to use. The original file stays local and muted.
The output shows the attribution and records the filename, SHA-256, in-point
and declared rights. A declaration is not a license check.

```json
{
  "filename": "experiment.mp4",
  "sha256": "replace with the 64 lowercase hex characters for this file",
  "rights": "owned",
  "attribution": "Studio experiment",
  "start_seconds": 0.5
}
```

Put the MP4 **beside the brief**, not at a URL. Use a simple filename and
a normal file, not a link. Check its hash with `shasum -a 256 experiment.mp4`
on macOS, `sha256sum experiment.mp4` on Linux, or
`(Get-FileHash experiment.mp4 -Algorithm SHA256).Hash.ToLower()` in PowerShell.
Allowed declarations: `owned`, `licensed`, `public_domain`. Supply 16:9
square-pixel video at least 1280×720 without rotation. Leave enough material
from the in-point for the **whole** spoken line and pause (20 seconds is safe).
The preflight knows the actual required duration only after audio is available.
Short clips fail rather than looping, stretching or cutting off a word.
Allow temporary space for a copy of each distinct input filename. The render
validates the hash, dimensions and excerpt of a private snapshot and uses that
same snapshot; changing the original file cannot swap in unapproved frames.
A later run checks the original again.

### Optional: animate a reviewed illustration

[Magic Hour image-to-video](ANIMATION.md) is off by default. It needs a
reviewed seed, a per-client key and a **separate** animation credit ceiling.
The guide covers the four-second timing constraint and how to recover a
pending or uncertain request. None of the examples below uses animation.

## 4. Render an original draft

### Option A: local script and voice, no credentials

Record one authorized take per note from one consistent narrator. Use
uncompressed 24 kHz, mono, signed 16-bit PCM WAV files named `01.wav`,
`02.wav`, etc., in order. Allow about 5–15 seconds per line (19.7 seconds
maximum) with no long silence. With the three supplied lines recorded:

```sh
python -m pipeline.starter check examples/starter/scripted.json --voice-dir local-inputs/voice
python -m pipeline.starter generate examples/starter/scripted.json --voice-dir local-inputs/voice
```

For this example neither command loads keys. `check --voice-dir` parses the
actual WAVs and checks duration, silence, truncation, layout timing and any
clip coverage. It does not listen for missing words or judge a performance.
For a brief requesting animation, `check` also validates local animation settings.
Before normalization, each take must clear a −55 dBFS AC RMS floor.
At least 300 ms and 10% of full 20 ms windows must reach −50 dBFS,
including 80 ms together. This rejects DC, near-silence and isolated clicks.
It is not speech recognition: noise or a tone can pass. Substitute your own JSON when ready.
You are responsible for voice consent, matching the takes to the script and
listening to the final mix.

### Option B: bring your own API keys

```sh
python -m pipeline.starter init
```

Use the file named by `init`. A standalone ZIP keeps using `.env`. In a full
checkout (or beside `.env.worker`), use `.env.starter` to avoid masking the
worker’s keys. An existing `.env.starter` is always preferred. No files are
merged or overwritten. If upgrading a shared setup, move only the intended
starter settings manually and review any old blank fields in `.env`.
An exported variable wins even if empty. Never put keys in Git, briefs, CLI
arguments, chat, or logs.

| Variable | When needed | Obtain / configure |
| --- | --- | --- |
| `GEMINI_API_KEY` | Both generated-voice modes | [Google AI Studio](https://aistudio.google.com/apikey); not an OpenRouter key |
| `OPENROUTER_API_KEY` | Only for writing and checking from notes | [OpenRouter](https://openrouter.ai/settings/keys) |
| `MAGIC_HOUR_API_KEY` | Only for [approved image-to-video](ANIMATION.md) | Requires a separate explicit credit ceiling; optional even with generated narration |
| `GEMINI_TTS_MODEL`, `GEMINI_TTS_VOICE` | Optional | Default: `gemini-3.8-flash-tts`, `Achird`. See [Google speech generation](https://ai.google.dev/gemini-api/docs/speech-generation). |
| `STARTER_WRITER_MODEL`, `STARTER_REVIEW_MODEL` | Optional for notes | Distinct [structured-output](https://openrouter.ai/docs/guides/features/structured-outputs) models, initially `openai/gpt-4.1-mini` and `openai/gpt-4.1`. |

After entering your own keys, use one of these **local-only** checks:

```sh
python -m pipeline.starter check examples/starter/scripted.json
python -m pipeline.starter check examples/starter/brief.json
```

For provider modes, `check` reads your local configuration. It
does not print keys, send requests or render. It catches missing or
placeholder keys, schema errors, malformed model names and missing clips.
Use a distinct key for each service and leave unused fields blank. Even an
unused field can stop preflight if it contains a recognizable foreign key.
This catches some paste errors, not every opaque key. It cannot authenticate
credentials, verify model access or determine the price.

Model access, cost and quota depend on your account. **Check your provider
dashboard first.** Preflight does not validate keys online. For notes, the
writer receives topic, audience, playbook and evidence; the reviewer receives
evidence and proposed scenes. Google receives each narration line and voice
direction. Do not include sensitive content. These writing and speech modes
do not upload local media. Only the explicit animation option sends a seed
image (including any embedded metadata) and action to Magic Hour.

Run **one** of the following commands only when you authorize real requests
and their possible charges. Without the flag (or with 0), `generate` plans
only. The flag is a per-invocation **request count, not a spending limit**.
The starter requires the full worst-case allowance even on a restart. A
provider-side budget or prepaid limit is still necessary for a financial cap.

```sh
# Script supplied: maximum 3 Google speech requests, no OpenRouter.
python -m pipeline.starter generate examples/starter/scripted.json --allow-paid-calls 3
```

```sh
# Notes only: maximum 2 OpenRouter requests + 3 Google speech requests.
python -m pipeline.starter generate examples/starter/brief.json --allow-paid-calls 5
```

For N notes, use N calls with a supplied script, or N + 2 for writing
and review. Failure of a writing or evidence gate stops before narration.
There are no automatic provider retries. This guard applies only to the
starter, not to other scripts or worker commands.

## 5. Review the result

Outputs default to `output/starter/{demo,local,draft}-<hash>/`. You can use
`--output "a private directory"` to choose another root. Use one private
root per client and operator. A nonblocking OS lock excludes concurrent writers. Renders
use unique staging and commit the manifest last. After interruption, a group
of files may be incomplete; rerun to verify hashes before use. Script and voice
caches are shared within the root, **not** isolated by API key. Never serve
the folder. For animation charges see `episode.animation_requests` and the
[separate ledger recovery instructions](ANIMATION.md).

- `preview.mp4` — 1920×1080, 30 fps, H.264, AAC, checked by full-file decoding.
- `poster.png` — frame from the opening beat, not a marketing thumbnail.
- `soundtrack.wav` — narration or test tones before final normalization.
- `episode_project.json` — script, source and claim IDs, credited assets,
  timings, hashes, provider usage when reported and technical review. Review
  all flagged intervals. An accurate decode cannot certify content, rights,
  naturalness or quality. No publishing, licensing or listening approval is
  inferred. The technical auditor's `paid_calls` applies to auditing only.
  Look under `episode.provider_requests` for the generation records.

## Troubleshooting

- **No module named pipeline:** open a terminal in the extracted project
  root. Run `python -m pipeline.starter doctor` with the correct interpreter.
- **Missing package, FFmpeg or encoder:** check PATH and the preflight
  messages. No automatic downloads or silent fallback are performed.
- **Invalid input:** start with an unchanged example, then edit one note.
  Every display line and the final audio length must fit the scene.
- **Reviewer rejection:** improve the evidence or correct your own script.
  Never treat the model check as proof the underlying source is reliable.
- **Upgrades and integrity:** V4 binds each speech receipt to its request
  (model, voice, direction and text) and WAV hash. The project digest covers
  all saved JSON except the digest itself. These checks detect accidental
  edits, not malicious rewriting. Old or damaged receipts, missing WAVs or
  unbound manifests stop reuse. Restore a consistent private backup, or
  independently verify old audio and supply it as local takes. Do not delete
  evidence or re-run a paid job to test recovery. Legacy animation history
  needs [explicit inventory](ANIMATION.md#register-local-history-first).
- **Interrupted render or output promotion:** keep the entire output root
  private. Files move individually, with the manifest last. Do not use
  partial files or a draft containing `.promoting/`. Run the same command
  with unchanged inputs and allowances. The starter verifies the remaining
  and already moved files before finishing the move. If verification fails,
  restore a consistent backup instead of deleting the marker. This is not an
  atomic multi-file transaction or a power-loss guarantee. A change of input,
  voice, settings or output root may cause new charges.
- **Unresolved speech or writing call:** check `checkpoints/` under your
  chosen output root. The error names a `speech-…`, `Story-…` or `Verdict-…`
  `.pending` file. This means a request *may* have been sent; even a local
  save failure can follow provider success. The marker blocks replay of that
  same request if no completed checkpoint exists. A valid matching checkpoint
  is reused even if marker cleanup was interrupted. Verify activity and
  billing independently. If uncertain, keep the marker and stop. Only after
  reconciliation and explicit authorization of a new call should the operator
  move that one marker aside. Do not clear the cache. For Magic Hour use the
  [separate receipt procedure](ANIMATION.md#resume-without-buying-a-replacement).
- **Privacy:** the cache, local inputs and drafts contain your content.
  Keep them private with the key file. Avoid using the source folder itself
  as an output directory. Back up the private inputs and checkpoints together.

## For developers

The CLI is just one caller of the same in-process interface:

```python
from pathlib import Path
from pipeline.starter.brief import read_brief
from pipeline.starter.engine import render_local

brief_path = Path("examples/starter/scripted.json")
brief = read_brief(brief_path)
result = render_local(brief, media_dir=brief_path.parent,
                      voice_dir=Path("local-inputs/voice"),
                      output=Path("output/starter"))
print(result.video)
```

For provider mode use `engine.generate(brief, media_dir=..., output=...,
settings=Settings(...), allow_paid_calls=...)`. The default allowance is zero.
Pass credentials from a trusted backend per job; never store them in a brief
or mutate global environment variables on behalf of customers. Accept only
trusted local filesystem paths. A future hosted integration needs separate
tenant storage, authenticated jobs, cost authorization, an isolated media
decoder and approval/retention controls. None are deployed here.

The focused offline suite uses [pytest](https://pypi.org/project/pytest/) (8.3+, separate from the runtime), mocked HTTP, synthetic sound,
and real FFmpeg, with no provider keys or private assets:

```sh
python -m pytest -q tests/test_starter.py tests/test_starter_animation.py tests/test_animation_credits.py tests/test_starter_release.py tests/test_starter_process.py
```

To create a fresh starter ZIP from a reviewed source tree, run
`python scripts/package_starter.py video-pipeline.zip`. It refuses to
overwrite an existing archive. For a trusted build, run
`python scripts/verify_starter.py video-pipeline.zip` to check the independent
inventory and execute the extracted offline path. This runs code; do not use it
on untrusted archives. Inspect the result before sharing; never
archive your whole project, inputs or .env.

Live speech quality, provider accounts, pricing and policy checks are separate.
The suite does not establish that any particular account has model access.
