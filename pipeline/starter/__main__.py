"""python -m pipeline.starter: local videos, no accounts or upload service."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

from .setup import ROOT, Problem, Settings, check_runtime, init_env, local_settings, starter_env


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        # A partial or misspelled option must never enable provider calls.
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, message):
        # argparse normally echoes unknown arguments, which might include a credential.
        self.print_usage(sys.stderr)
        self.exit(2, "Invalid arguments. Use --help. Keys belong in the private configuration file, not command arguments.\n")


def _admin(actions):
    enroll = actions.add_parser("animation-enroll", help="Register or recover the local credential inventory; no provider access.")
    choice = enroll.add_mutually_exclusive_group(required=True)
    choice.add_argument("--confirm-new-credential", action="store_true", help="I verified no previous starter usage.")
    choice.add_argument("--confirm-complete-inventory", action="store_true", help="I verified and listed every existing output root for this credential.")
    enroll.add_argument("--existing-root", type=Path, action="append", default=[], help="Repeat once per output root, including any pending addition.")
    for name, help_text in (
        ("animation-status", "List local request digests, state and credits. No network."),
        ("animation-collect", "Recover an accepted animation; GET or local cleanup only."),
        ("animation-resolve", "Record an independently verified outcome; no network or retry."),
    ):
        command = actions.add_parser(name, help=help_text)
        command.add_argument("--output", type=Path, default=ROOT / "output" / "starter")
        if name != "animation-status":
            command.add_argument("request", help="Full request digest from animation-status")
        if name == "animation-resolve":
            choice = command.add_mutually_exclusive_group(required=True)
            choice.add_argument("--project-id", help="Provider-confirmed accepted project ID")
            choice.add_argument("--rejected-credits", type=int, help="Verified FINAL charge for a confirmed rejection")
            command.add_argument("--evidence-sha256", required=True, help="Digest of your private billing evidence")


def _manage(args):
    from .animations import Jobs, enroll
    from .engine import locked_output
    settings = Settings.from_mapping(local_settings())
    if args.command == "animation-enroll":
        held = enroll(settings, args.existing_root, new=args.confirm_new_credential)
        print(f"Local credential inventory registered. Historical holds and settlements: {held} credits.")
        return 0
    with locked_output(args.output) as root:
        jobs = Jobs(root, settings)
        if args.command == "animation-collect":
            jobs.collect(args.request)
        elif args.command == "animation-resolve":
            jobs.resolve(args.request, args.evidence_sha256, project_id=args.project_id,
                         rejected_credits=args.rejected_credits)
        print(f"Registered-root exposure for this credential: {jobs.held_credits} credits.")
        for request in jobs.ledger.holds:
            row = jobs.receipt(request)
            print(request, row["state"], "phase:", row["phase"], "reserved:", row["reserved_credits"],
                  "settled:" if row["settled"] else "provisional:", row["credits_charged"],
                  "media checked:", row["media_validated"],
                  "settlement conflict:", row["settlement_conflict"])
        if jobs.ledger.data["frozen"]:
            print("New animation submissions frozen. Check for overruns or settlement conflicts.")
    return 0


def _generate(args, brief):
    from .animations import check_seeds, estimate
    from .engine import generate, render_local
    from .media import check_clips

    limit = args.allow_paid_calls or 0
    cap = args.allow_animation_credits
    if args.voice_dir is not None and not cap:
        return render_local(brief, media_dir=args.brief.parent, output=args.output, voice_dir=args.voice_dir)
    if args.voice_dir is None:
        print(f"Up to {brief.max_calls} calls: {len(brief.notes)} Gemini speech, "
              f"{2 if brief.needs_writer else 0} OpenRouter. This is not a dollar limit.")
    if brief.animations:
        print(f"Optional Magic Hour: {estimate(brief)} credits estimated before reuse. Not a price guarantee.")
    if not limit and args.voice_dir is None:
        check_clips(brief, args.brief.parent)
        check_seeds(brief, args.brief.parent)
        keys = "GEMINI_API_KEY" + (" and OPENROUTER_API_KEY" if brief.needs_writer else "")
        if brief.animations:
            keys += " and MAGIC_HOUR_API_KEY"
        extra = " --allow-animation-credits N" if brief.animations else ""
        print(f"Plan only. Set {keys} in {starter_env().name}. To render, add --allow-paid-calls {brief.max_calls}{extra}.")
        return None
    if args.voice_dir is None and limit < brief.max_calls:
        raise Problem(f"This brief requires authorization for {brief.max_calls} requests; none sent.")
    if brief.animations and not cap:
        raise Problem("Animation disabled. Set a separate --allow-animation-credits ceiling. No requests sent.")
    return generate(brief, media_dir=args.brief.parent, output=args.output,
                    settings=Settings.from_mapping(local_settings()), allow_paid_calls=limit,
                    voice_dir=args.voice_dir, allow_animation_credits=cap)


def main(argv=None) -> int:
    parser = Parser(prog="python -m pipeline.starter", description=__doc__)
    actions = parser.add_subparsers(dest="command", required=True)
    _admin(actions)
    actions.add_parser("doctor", help="Check installed tools without loading keys.")
    actions.add_parser("init", help="Create a private starter file only if absent (.env.starter in shared checkouts).")
    check = actions.add_parser("check", help="Check brief, local media and required settings without contacting providers.")
    check.add_argument("brief", type=Path)
    check.add_argument("--voice-dir", type=Path, help="Check with supplied audio instead of provider speech.")
    for name in ("demo", "generate"):
        part = actions.add_parser(name, help="Offline example" if name == "demo" else "Plan or render a JSON brief.")
        part.add_argument("--output", type=Path, default=ROOT / "output" / "starter")
        if name == "generate":
            part.add_argument("brief", type=Path)
            part.add_argument("--allow-animation-credits", type=int, default=0, metavar="N",
                              help="Independent ceiling across registered roots for this credential; zero disables animation.")
            mode = part.add_mutually_exclusive_group()
            mode.add_argument("--voice-dir", type=Path, metavar="FOLDER",
                              help="Use your own authorized mono 24 kHz PCM16 files, 01.wav onwards.")
            mode.add_argument("--allow-paid-calls", type=int, metavar="N",
                              help="Explicit call allowance (not a dollar cap); omitted means plan only.")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            name = starter_env().name
            print(f"Created {name}. Add only the keys you need." if init_env() else f"Existing {name} left unchanged.")
            return 0
        if args.command in {"animation-enroll", "animation-status", "animation-resolve"}:
            return _manage(args)
        problems = check_runtime(animation=args.command == "animation-collect")
        if problems:
            raise Problem("\n".join(problems))
        if args.command == "doctor":
            print("Ready for offline rendering: Python, starter packages, FFmpeg, ffprobe. No keys checked.")
            return 0
        from pydantic import ValidationError
        from .brief import read_brief
        from .engine import _takes, demo
        from .animations import check_seeds
        from .media import check_clips, timeline
        try:
            if args.command.startswith("animation-"):
                return _manage(args)
            if args.command == "demo":
                result = demo(args.output)
            else:
                brief = read_brief(args.brief)
                if args.command == "check":
                    clips = check_clips(brief, args.brief.parent)
                    check_seeds(brief, args.brief.parent)
                    if brief.animations and (issues := check_runtime(animation=True)):
                        raise Problem(" ".join(issues))
                    if args.voice_dir is None or brief.animations:
                        config = Settings.from_mapping(local_settings())
                        if brief.animations:
                            config.validate_animation()
                        if args.voice_dir is None:
                            config.validate(brief.needs_writer)
                    if args.voice_dir is not None:
                        takes = _takes(brief, args.voice_dir)
                        timeline(brief, [note.script for note in brief.notes], takes, clips)
                    print("Local settings present for this brief. No provider contacted; access and billing not verified.")
                    return 0
                result = _generate(args, brief)
                if result is None:
                    return 0
        except ValidationError as error:
            first = error.errors(include_input=False, include_context=False)[0]
            field = ".".join(str(pos) for pos in first["loc"]) if first["type"] != "extra_forbidden" else "extra field"
            raise Problem(f"Invalid {field or 'brief or generated scene'} ({first['type']}). See the example JSON.") from None
        print(f"{'Reused' if result.reused_video else 'Rendered'}: {result.video}")
        print(f"Writing/voice calls: {result.calls_sent}. Animation submissions: {result.animation_submissions}. "
              "Human review required. Publishing disabled.")
        if args.command == "generate" and brief.animations:
            print(f"Magic Hour credits this invocation: {result.new_animation_credits} new; "
                  f"{result.reused_animation_credits} historical credits reused (not spent again).")
        return 0
    except Problem as error:
        print(f"Cannot continue: {error}", file=sys.stderr)
    except KeyboardInterrupt:
        print("Stopped. Reconcile any pending requests before retrying.", file=sys.stderr)
    except Exception as error:
        print(f"Stopped ({type(error).__name__}). Check the brief, checkpoints, permissions and media.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
