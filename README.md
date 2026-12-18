# Make a video from notes or a script

Give the starter your notes, and it turns each one into a scene. Record your own voice or use an AI voice. You get a widescreen **1080p MP4** in English, saved on your computer. Nothing goes on YouTube.

![Your notes become narration, then scenes timed to the voice, then an MP4 video.](docs/video-steps.svg)

[Run the demo](#run-the-demo) · [Make your own video](#make-your-own-video) · [Find your files](#review-the-output) · [How it works](#how-it-works) · [Worker and n8n](docs/WORKER.md)

## Run the demo

**Try this first. No API keys needed.** You'll make a short video comparing two sounds. The demo uses beeps instead of speech so you can check the picture and sound for free.

### 1. Open the project

On GitHub, click the green **Code** button, then **Download ZIP**. Unzip the file. Open Terminal (Mac or Linux) or PowerShell (Windows) in the folder that contains [requirements-starter.txt](requirements-starter.txt).

### 2. Set up your computer

You'll need two tools:

- [Python](https://www.python.org/downloads/) runs the project. Use version 3.13 for the commands below.
- [FFmpeg](https://ffmpeg.org/download.html) puts the video together. It comes with `ffprobe`, which checks the finished file. Run `ffmpeg -version` and `ffprobe -version` to make sure your computer can find both.

Pick your system below. Run each line in order. This creates a folder called `.venv` for the project's tools, then downloads the Python packages it needs. You only need to set this up once.

**macOS / Linux**

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-starter.txt
```

**Windows PowerShell**

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-starter.txt
```

In a new terminal, open the project folder and repeat only the activation line (the second command for your system). Using Python 3.12 or can't activate the environment? See the [setup instructions](docs/QUICKSTART.md#1-check-the-tools).

### 3. Make your first video

`doctor` checks your setup. If it reports a problem, [fix it first](docs/QUICKSTART.md#troubleshooting). Then run `demo`.

```sh
python -m pipeline.starter doctor
python -m pipeline.starter demo
```

Look for **Rendered** in the terminal. It tells you where to find `preview.mp4`. Open it in a video player. The video lasts about 19 seconds. If you run `demo` again, **Reused** means it found your earlier video and didn't need to make it again.

![Real demo frame: a low tone and a high tone appear as two waves under the question “Which sound gets there first?”](docs/demo-frame.png)

*The first scene of the free demo. The higher tone makes twice as many waves in the same amount of time.*

## Make your own video

Start with what you have. An **API key** is a private code that lets this project use a service on your behalf. You can skip keys entirely if you have a script and recordings.

| What you have | Start with | What you need |
| --- | --- | --- |
| A script and your own voice recordings | [scripted.json](examples/starter/scripted.json) | [Local audio](#a-use-your-own-recordings), no keys |
| A script but no recordings | [scripted.json](examples/starter/scripted.json) | [Gemini](#b-generate-narration-with-api-keys) for speech |
| Source notes but no script | [brief.json](examples/starter/brief.json) | [OpenRouter and Gemini](#b-generate-narration-with-api-keys) for writing, review, and speech |

### Fill in your video details

Create a folder called `local-inputs` inside the project. Copy the example you picked into it and rename the copy `video.json`. Open that file in a text editor. Keep the quotes, commas and brackets in place as you change the example.

1. Change `topic` to your subject and `audience` to who you're making the video for.
2. Add **one note per scene**, in the order you want them to play. You can have 1 to 20 scenes.
3. In each note, put a source link in `source_url` and the facts it supports in `evidence`. Use a public `https://` link without `?` or `#`. The starter reads your notes, not the websites.
4. If you chose `scripted.json`, update every scene's `script`. If you chose `brief.json`, leave the scripts out.

Here's how the [first scripted example](examples/starter/scripted.json) matches the picture above:

| In the file | What it controls |
| --- | --- |
| `headline` | The question at the top: “Which sound gets there first?” |
| `layout` | How the scene is arranged. Here, `comparison` shows two choices. |
| `labels` | The words or numbers on screen: “220 Hz” and “440 Hz”. |
| `narration` | What the speaker says while the scene plays. |

Want to use a clip instead of a graphic? Put an MP4 you have permission to use next to `video.json` and [add it to the scene](docs/QUICKSTART.md#optional-use-your-own-footage). The starter uses the picture without the clip's original sound.

### A. Use your own recordings

Record one WAV file per scene. Read the words in `narration`. When you save each recording, choose **WAV, mono (one channel), 24 kHz, 16-bit PCM**. Match the files to the notes in order: `01.wav` for the first scene, `02.wav` for the second, and so on.

```text
local-inputs/
  video.json
  voice/
    01.wav
    02.wav
    03.wav
```

The first command checks your files. The second makes the video. With the scripted example, neither command needs API keys.

```sh
python -m pipeline.starter check local-inputs/video.json --voice-dir local-inputs/voice
python -m pipeline.starter generate local-inputs/video.json --voice-dir local-inputs/voice
```

### B. Generate narration with API keys

The first command tells you how many requests the video may need. The second creates a private file for your keys. Neither command spends money.

```sh
python -m pipeline.starter generate local-inputs/video.json
python -m pipeline.starter init
```

Open `.env.starter` in a text editor. If `init` names a different file, open that one instead. Paste each key after the `=` on its line and save. Only fill in what you need:

- `GEMINI_API_KEY` — [Google AI Studio](https://aistudio.google.com/apikey), for narration.
- `OPENROUTER_API_KEY` — [OpenRouter](https://openrouter.ai/settings/keys), only if starting from notes.

Keep keys out of your JSON, terminal commands, and Git. Check your settings locally:

```sh
python -m pipeline.starter check local-inputs/video.json
```

**Seeing “Plan only”?** Nothing went wrong. You haven't given the starter permission to spend money yet. The check above can't tell you if a key works, how much credit you have, or what a request costs.

<details>
<summary>Make the video with AI services (this can cost money)</summary>

These commands send text to the services you chose. **The number limits requests, not dollars.** Check the prices first. Run only the command that matches your file. If you changed the scene count, use the number from your plan.

**If you wrote the script:** up to three requests for speech.

```sh
python -m pipeline.starter generate local-inputs/video.json --allow-paid-calls 3
```

**If you supplied notes only:** up to two requests to write and check the script, plus three for speech.

```sh
python -m pipeline.starter generate local-inputs/video.json --allow-paid-calls 5
```

</details>

**Optional animation:** [Magic Hour image-to-video](docs/ANIMATION.md) is off by default. To animate a picture, check the image first, add `MAGIC_HOUR_API_KEY`, and follow the linked setup steps. Set a **separate limit** on how many animation credits it can use. The examples above don't enable it.

## Review the output

Open `output/starter/` and look for the folder named in the terminal. Start with **`preview.mp4`**.

| File | What to check |
| --- | --- |
| `preview.mp4` | Watch the 1920×1080, 30 fps draft. Does the picture match the narration? |
| `soundtrack.wav` | Listen to the audio before the volume is adjusted. |
| `poster.png` | Check a still from the first scene. This isn't a custom thumbnail. |
| `episode_project.json` | See the script, sources, scene times, services used, and checks. |

Watch the draft before sharing it. Check the facts, sound, and permission to use each clip. Keep your files private.

> **If a paid request stops halfway:** Keep the saved files. Check the [recovery guide](docs/QUICKSTART.md#troubleshooting) before trying again so you don't risk paying twice.

## How it works

You don't need to train a model. Here's what happens when you make a video:

1. **Read the notes.** The starter [checks your file](pipeline/starter/brief.py) and creates one scene per note.
2. **Get the voice ready.** If you only supplied notes, [OpenRouter helps write and check the script](pipeline/starter/providers.py). Gemini reads it aloud unless you supply recordings.
3. **Match the picture to the voice.** [Each scene lasts as long as its recording](pipeline/starter/media.py). If your clip is too short, the starter asks for a longer one instead of repeating it.
4. **Save the video.** [FFmpeg joins the scenes](pipeline/starter/engine.py). The starter checks the file and saves completed work so it can reuse it next time.

## Going further

- [Starter guide](docs/QUICKSTART.md) — input rules, footage, troubleshooting, Python API, and tests.
- [Worker and n8n](docs/WORKER.md) — a separate tool for researching news, recording websites, and scheduling work. It needs its own setup and doesn't import these drafts.
- [Source package](SOURCE_PACKAGE.md) — what's included, what stays private, and how to build a standalone starter ZIP.
