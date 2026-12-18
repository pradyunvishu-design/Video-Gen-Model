# Optional Magic Hour illustration

**Off by default.** This is one local adapter to an existing provider API. You
do not need to install, train or host a model. No Magic Hour account is needed
for the [offline starter](QUICKSTART.md). This does not configure the separate
worker, upload a finished video or deploy a service.

The only starter profile is `ltx_480p_test_v1`: image-to-video, `ltx-2.5`,
480p, four seconds, audio disabled. A historical project test on 2026-10-11
reported 96 credits (24 per second). The local reservation uses that **estimate**,
not a live quote. Do not infer licensing, a free tier, current prices, model
availability or rights to the output. Confirm those with the provider before
authorizing anything. There is no switch to a more expensive model, text-to-video
or paid upscaler on failure.

## Prepare locally

1. Copy `examples/starter/scripted.json` into a private `local-inputs/` folder.
   Put an approved seed image beside the JSON. Do not use a private photograph,
   an unlicensed screenshot, or a file containing sensitive metadata. The exact
   image bytes (including metadata) and action prompt go to the provider.
2. For the sound example, use an original drawing of two wavefronts side by
   side. On the **first** note, keep the citation, evidence, headline and
   labels. Replace `script.narration` with “Which of these two tones reaches
   the listener first?” Record a matching `01.wav` lasting **2.50–3.72 s**;
   keep `02.wav` and `03.wav` matched to the other lines. With generated
   speech, length is checked only after synthesis. Attach this object as
   `notes[0].animation` (next to `script`, not inside it). Do not add `clip`
   to the same note. Replace the example rights, attribution and hash. Set
   approval to true only after verifying upload and adaptation rights.

```json
{
  "profile": "ltx_480p_test_v1",
  "seconds": 4,
  "filename": "waves.png",
  "sha256": "REPLACE_WITH_64_LOWERCASE_HEX_DIGITS",
  "rights": "owned",
  "attribution": "Original wave illustration",
  "approved_for_upload": true,
  "action": "Move both wavefronts right together at equal speed. Keep their different spacings and the camera fixed.",
  "purpose": "Compare the arrival times of two tones in the same air."
}
```

Supported inputs: one unrotated 16:9 PNG, JPG/JPEG or WebP still, 1280×720 or
larger, up to 24 megapixels and 20 MiB. Use a simple lowercase extension and
an ASCII basename; no directories or links. Rights: `owned`, `licensed` or
`public_domain`. Calculate the hash locally:

```sh
python -c "from pathlib import Path; import hashlib; print(hashlib.sha256(Path('local-inputs/waves.png').read_bytes()).hexdigest())"
```

3. Run `python -m pipeline.starter generate local-inputs/scripted.json` for
   a plan without keys. `python -m pipeline.starter init` creates a private
   `.env` (or `.env.starter` in a shared checkout) only when absent. Set `MAGIC_HOUR_API_KEY` there (add the line
   manually to older files). Never put a key on the command line. With your own
   01.wav, 02.wav, … files, run this no-network check:

```sh
python -m pipeline.starter check local-inputs/scripted.json --voice-dir local-inputs/voice
```

## Register local history first

This is **per credential**, not per provider account. Use one private OS user,
a stable home directory and local files with working OS locks. Securely back
up the entire `~/.video-pipeline/animation-credentials-v1/` and every output
root together, including hidden files. Keep other versions stopped. The local
store contains private absolute paths and credential-derived fingerprints,
not a copy of the API key. Protect it as sensitive. Do not share it.

Choose **one** registration path once. No provider is contacted. `check` only
checks local inputs/settings; it is not enrollment or authorization.

- Only for a credential confirmed to have **no prior starter purchases or
  unresolved submissions**, run:

```sh
python -m pipeline.starter animation-enroll --confirm-new-credential
```

- **Moving from V3:** first back up everything and reconcile project IDs,
  charges and ambiguous receipts against your private records. Supply **all**
  prior animation output roots for this key together, not the episode folders.
  Use one `--existing-root` per root; the example shows two:

```sh
python -m pipeline.starter animation-enroll --confirm-complete-inventory --existing-root "output/first draft" --existing-root "output/second draft"
```

  Enrollment adds local bindings to the working ledgers. It does not upgrade
  old project manifests or voice receipts. A matching, settled project ID
  with consistent request and billing data counts once across copies.
  Two billed IDs count twice even when their prompts and seeds agree.
  Unidentified attempts retain separate holds. Conflicts, missing witnesses
  or missing roots require investigation; do not register a partial list.
  A V3 failure/cancellation can no longer release a hold by itself.
  Older incomplete histories need manual reconciliation outside this tool.

The operator attests the inventory is complete. The tool cannot discover
omitted roots or verify project ownership with the provider. New empty
roots join on first authorized use; existing unregistered history, missing
enrollment or changed bindings stop use. Restore the original key, store and
all enrolled paths together if damaged. Do not initialize a replacement
identity, edit a ledger or move an enrolled root to bypass a stop.

### V5 upgrade and interrupted registration

- **Coming from V4:** the old signed identity did not pin the current list of
  roots. Automatic use is blocked. Independently verify all prior purchases
  and paths, stop older clients, back up the complete state, then use the
  complete-inventory command above. It requires a **nonempty** list matching
  the signed index, anchors and exact ledger revisions. Empty, stale or
  partly enrolled V4 stores cannot safely be upgraded this way. Stop and
  reconcile them manually; never declare a used key new.
- **V5 reports an interrupted registration or checkpoint:** first stop all
  clients and back up the interrupted state. Re-run the complete-inventory
  command with **all** output roots for that key, including a newly joining
  root, in any order. Only an interrupted, genuinely unused zero-root setup
  can use `--confirm-new-credential`. A signed intent records the planned
  change before any binding is written. Recovery checks the full set and
  every ledger before completing pending writes. It does not undo holds,
  resubmit, or imply that an outstanding charge is final. Check
  `animation-status` on the original root before continuing.
- **Mismatch, missing files, or no verifiable intent:** stop. Restore the
  latest *consistent* state after verifying it against private records, not
  a convenient older snapshot. A crash before a new root is bound can leave
  local setup files that require manual investigation. Do not delete them.

V5 binds `inventory.json` to the generation and digest in a separately
signed `identity.json`. Replacing either active file alone with an older
version stops generation, even if its signature is valid. Migration writes
multiple files, so a crash can leave partially written bindings; they are
not usable for spending until recovery succeeds. The two files are local:
they cannot detect coordinated rollback of all corresponding evidence, a
missing entire store and undisclosed roots, or a hostile key holder. There
is no account-wide, cross-machine or external-purchase protection.

## Explicit opt-in (can spend credits)

With supplied WAVs, a single illustration and a new, private output folder:

```sh
python -m pipeline.starter generate local-inputs/scripted.json --voice-dir local-inputs/voice --allow-animation-credits 96 --output "output/sound draft"
```

For generated speech, **replace** `--voice-dir local-inputs/voice` with
`--allow-paid-calls 3` for a three-note script (five if writing and reviewing
three unscripted notes). The allowances are independent. A writing/voice call
allowance never authorizes animation, and an animation allowance without
either a voice directory or a writing/voice allowance just plans. For Python,
call `engine.generate` with `Settings(magic_hour_key=...)`, `voice_dir=...`
or the usual speech settings, and `allow_animation_credits=N`. The separate
`engine.render_local` entry point **never** uses this provider.

- Measured narration for an animated note must be **2.50–3.72 seconds** (the
  four-second slot includes at least 0.28 seconds of tail). A bad take stops
  before the next speech request. Speech already generated can still cost
  money. All timing and media checks run before animation submission. The
  adapter will not loop, slow or silently replace a short shot.
- The ceiling checks **cumulative local exposure for the enrolled key**:
  settled attempts, outstanding holds and estimated new work. New and
  concurrent jobs share a nonblocking OS lock. If busy, wait for the
  existing operation. An OS lock ending does not expire a hold. Repeated
  requests in one root reuse work. A match in another root blocks a new
  purchase: resume the original root; media is not shared between clients.
- An overrun or contradictory settlement freezes new submissions. This is
  not an account-wide lock or guaranteed maximum bill. It cannot coordinate
  different or rotated keys, user profiles, machines, older code, purchases
  elsewhere, full store loss, coordinated rollback or malicious edits.
  Use private per-client output directories. The writing and speech cache
  remains root-specific, not keyed by API credential.
- A [balance and account ID](https://docs.magichour.ai/api-reference/account/get-account-details)
  and a [non-spending estimate](https://docs.magichour.ai/api-reference/video-projects/estimate-video-credits)
  are not atomic reservations. This adapter checks available credits, not
  account identity, and uses the historical estimate above, not the estimate
  endpoint. Check [Auto Reload](https://docs.magichour.ai/billing/overview)
  separately; it can buy more credits. This tool never changes billing settings.
- Review the entire animation before use. The receipt records technical
  validation, not editorial approval. A silent 480p source is requested;
  any returned audio is discarded. FFmpeg checks duration, approximate
  geometry and sampled motion, then applies light cleanup and Lanczos scaling
  to 1080p. This is **not native 1080p** or learned super-resolution. Camera
  shake can pass the motion check; subtle action can fail. The final MP4
  remains a draft. Only trusted inputs and a trusted local machine are in scope.

## Read the costs

- In `episode_project.json`, `costs.magic_hour_credits` is the combined
  **historical** final charge for distinct illustrations used in this draft.
  `magic_hour_new_credits` and `magic_hour_reused_credits` split that total
  by whether the successful build submitted each request. Repeating a shot
  does not multiply the purchase. Do not sum historical totals across drafts.
- A cache hit does not rewrite the original build's history. The CLI and
  `Result.new_animation_credits` / `Result.reused_animation_credits` describe
  just the current invocation. A recovered project from an earlier submission
  counts as reuse even if its first successful download happens now.
- The private ledger also retains charges and holds for failed or unfinished
  attempts that are not part of any draft. Use `animation-status` for that
  history. Never infer a refund from a failed render or changed response.

## Resume without buying a replacement

Keep the whole output root, including hidden files and `animation-receipts/`,
private and together. Do not share signed URLs, project IDs or evidence.
The root lock is released by the OS; do not delete `submission.lock`.
The durable ledger is authoritative even if a per-request JSON copy is lost.
The separate `.animation-history.json` and existing manifests help detect a
missing or partial ledger. Restore the original private root if they disagree.
They cannot detect loss of **all** evidence, a consistent old backup or
malicious editing. Never use a new root to work around a stop.

Use the same key and `--output` for every command. Replace `DIGEST` with
the full local request digest printed by `animation-status`.

```sh
python -m pipeline.starter animation-status --output "output/sound draft"
python -m pipeline.starter animation-collect DIGEST --output "output/sound draft"
```

- **Accepted:** the ID is saved before interpreting the charge. Collection
  polls once and uses only GETs or local files. Run it again later if pending,
  accounting is unresolved, or a download expired. It needs neither the
  original seed nor a fresh credit allowance. A successful settlement needs
  a matching project ID, complete status and an integer charge.
- **Complete:** billing is settled; check `media checked` separately. A failed
  normalization keeps the raw source. Repair the tool or inspect the raw asset,
  then collect the same request. Resume the exact generation command with the
  original inputs and allowances to finish the edit. If there are several
  actions, resuming can submit the next **new** authorized one.
- **Settlement conflict:** a later status lookup cannot overwrite a settled
  amount. Identical confirmations are safe. A conflicting amount freezes
  new submissions for the enrolled credential, keeps the original amount and holds the
  larger exposure. Verify billing with the provider. There is no automatic
  refund, unfreeze or manual reassignment of a settled request.
- **Rejected:** [video details](https://docs.magichour.ai/api-reference/video-projects/get-video-details)
  describes non-complete charges as estimates and failed renders as refunded.
  Do not assume an immediate refund or the same outcome for every cancellation.
  Even a zero response retains the hold and accepted ID. Only after verifying
  final billing, attest the amount via `--rejected-credits` below. A failure
  cannot automatically authorize a fresh purchase.
- **Unknown:** stop. An interrupted upload, HTTP error (even 4xx), unexpected
  response or lost acknowledgment does **not** establish non-billing.
  The reservation blocks new jobs. Independently verify the outcome and
  final billing with the provider. Only if confirmed, use **one** of the
  commands below. The evidence digest is an operator attestation, not
  independent verification by this program. If uncertain, do neither.

```sh
python -m pipeline.starter animation-resolve DIGEST --project-id VERIFIED_ID --evidence-sha256 EVIDENCE_HASH --output "output/sound draft"
python -m pipeline.starter animation-resolve DIGEST --rejected-credits FINAL_INTEGER --evidence-sha256 EVIDENCE_HASH --output "output/sound draft"
```

The evidence hash is syntax-checked, not authenticated: it records the
operator’s assertion, not independent billing proof. Keep the evidence private.
[Image-to-video](https://docs.magichour.ai/api-reference/video-projects/image-to-video)
documents an optional `Idempotency-Key` (e.g. UUID) shared across an account’s
image, video and audio endpoints. It describes returning the original project
without a second charge within 24 hours. Do not assume guarantees for races,
changed inputs, window boundaries/extensions or later retries. This adapter
does not rely on that header, automatically replay a POST or guarantee exactly-once execution.

Resolution is local only. A confirmed ID enables collection; a confirmed
rejection settles the recorded amount without reopening the same request.
No recovery command retries a generation POST. The adapter has only been
exercised against mocked provider contracts; verify current service access,
payloads, terms and billing separately before opting in.
