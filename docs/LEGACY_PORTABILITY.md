# Full checkout: compatibility notes

The standalone starter is not a worker client. It uses local source notes,
optional supplied clips and a review-only output directory. There is no
tested adapter from `output/starter/` or `starter_…` IDs to the worker.
Legacy consumers that validate shot types may need updating for `provided_clip`.
Do not describe these files as automatically importable.

## Worker configuration

- Runtime precedence remains process environment → `.env` → `.env.worker`,
  including blank values. Masked nonempty provider settings trigger a warning
  naming only the field. Check old blank fields before restarting. Never
  remove a blank blindly: it may deliberately disable a fallback credential.
  Full-checkout starter `init` now writes `.env.starter`. The worker never
  loads that file. The standalone ZIP retains `.env` compatibility.
- Templates are examples, not changes to runtime defaults. The worker
  defaults to `NARRATION_PROVIDER=magic_hour` and `YOUTUBE_BROLL_ENABLED=true`
  if unset. Both current templates select Magic Hour but disable YouTube
  B-roll. Existing settings are not rewritten. The starter uses supplied WAVs
  or optional Gemini speech, not the worker narration selector.
- `GET /health` reports process liveness, not authorization. The worker
  rejects missing, placeholder and shorter-than-16-character tokens, including
  for signed artifacts. Configure a unique random token of 32+ characters
  privately, restart the worker and update each client’s Bearer credential
  (including n8n). Test `GET /ready/auth` with that header: 200 means bearer
  accepted, 401 mismatch, 503 unconfigured. This does not test providers.
  Regenerate preview links after rotation; links signed by old tokens fail.
- Absolute, episode-relative and repository-relative artifact paths must
  resolve to one file inside the episode. Ambiguous and escaping paths fail.

## Historical scripts, not ZIP prerequisites

Run from the repository root with the legacy dependencies. Path helpers use
the script checkout, not the shell directory, for relative overrides.
`VIDEO_WORKER_ENV` explicitly selects a local file for legacy scripts that
formerly referenced an external worker file. Default: this checkout’s
`.env.worker`. Existing CLI file choices and script-specific project settings
still apply; check each recipe before use. No other workspace is searched.

For `scripts/produce_astra_episode.py` specifically, run each stage in a
fresh process. It resolves `YOUTUBE_API_KEY`, `OPENROUTER_API_KEY` and
`GEMINI_API_KEY` before imports that initialize the worker. An existing
process value wins, including an intentional blank. `VIDEO_WORKER_ENV`
selects the **only** file for this recipe’s credential lookup; missing
entries do not fall through to the repository `.env`. Without an explicit
selector, the recipe retains its historical nonempty `.env` over
`.env.worker` fallback. Its `probe()` respects `VIDEO_FFPROBE` and fails if
that override is invalid. This is not a new worker precedence rule. In an
interpreter that already loaded dotenv values they are indistinguishable
from process settings. Do not assume all legacy tools honor these overrides:
the recipe's other bare `ffmpeg` commands still require it on PATH.

| Optional recipe dependency | Explicit setting |
| --- | --- |
| Authorized delivery samples | `VIDEO_REFERENCE_AUDIO_1` and `VIDEO_REFERENCE_AUDIO_2` |
| Fable inputs | `VIDEO_FABLE_VOICE`, `VIDEO_FABLE_MUSIC`, `VIDEO_FABLE_REFERENCE` |
| Astra background / chips archive | `VIDEO_ASTRA_PLATE` / `VIDEO_ARCHIVE_ROOT` |
| Local tools | `VIDEO_FFMPEG`, `VIDEO_FFPROBE`, `VIDEO_REMOTION`, `VIDEO_BROWSER` |
| Local fonts | `VIDEO_FONT_REGULAR`, `VIDEO_FONT_BOLD` or `VIDEO_FONT_DIR` with the requested faces |

The three historical Astra/Qwen/Fable validation steps require a trusted
Python validator at `VIDEO_THUMBNAIL_VALIDATOR` (not bundled). It must accept
an image and, where applicable, `--manifest PATH --require-brand`, exit zero
and return JSON with `passed: true` and nonempty all-true `brand.checks`
when required. A missing or failed validator stops delivery. Astra’s two
Node thumbnail scripts require a locally resolvable `sharp` package.

These changes address specific hardwired paths. Existing guarded platform
fallbacks and user inputs remain. They do not supply fonts, browsers, tools,
private source files, brand rights, validators or model access. They do not
certify the old recipes end to end or make their provider calls free.
