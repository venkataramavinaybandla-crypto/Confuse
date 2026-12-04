# Confuse: Context

## What it is
A terminal coding agent you can drive by voice or by keyboard, in any mix. You say or type what you want; it plans, inspects files, patches code surgically, runs tests, and fixes its own errors, asking approval before anything that changes your machine.

## Two parts, installed from one package
1. **Ear daemon:** a background process that only listens for claps. It survives closed terminals and runs until the off command.
2. **Confuse app:** the terminal framework with sessions, agent loop, tools and voice.

Install with `pip install confuse-in`; the command is `confuse`. The package ships the framework only, not the model.

## How a day with Confuse feels
1. Run the listening switch on once. Close every terminal if you like.
2. Clap twice. A terminal opens and Confuse starts.
3. Open a folder, then start a new session or load a previous one. Voice begins only now.
4. Speak or type commands. Transcripts appear with a short hold so you can fix a mishear.
5. Confuse shows a plan checklist, works through it, shows a colored diff for each change, and waits for a keypress approval.
6. Clap three times. Confuse saves the session and closes.

You can also type `confuse` yourself at any time, with or without the daemon running.

## Interface
Splash header with a yellow rubber-duck logo, the "ConFUSE" wordmark, version, and the tagline "AI-Powered Confusion Lab: Analyze | Explain | Resolve". Menu:
- [1] Start a New Session
- [2] Load Previous Session
- [3] Manage Models
- [4] Settings
- [5] About
- [0] Exit

Prompt: `ConFUSE >`. Palette: yellow and grey on near-black.

## Why hybrid
- **Local:** microphone, clap detection, speech-to-text, file access, patching, test running, approvals.
- **Cloud (Colab GPU):** the model only. It never touches your disk; it sees only what the CLI chooses to send.

## Constraints
- Speed is the priority; credits are not.
- Free-tier Colab: sessions disconnect and the endpoint can change between runs, so the client handles reconnects.
- The Colab cell must be running before Confuse is useful; Confuse checks and shows connection status at startup.
- Model: Freebuff Deepseek-v4.1-flash-low, swappable through Manage Models.

## Non-goals (v1)
- No GUI or web app.
- No always-listening speech recognition; the always-on mic only decodes claps.
- No voice approval for destructive actions.
- No multi-repo or multi-user support.

## Glossary
- **Ear daemon:** the always-on clap listener.
- **Listening switch:** the on/off command pair that starts and stops the daemon.
- **Gate:** the clap detector that decides when Whisper runs.
- **Approval loop:** diff preview, then y / n / e by keypress.
- **Fix loop:** run tests, feed back the failure tail, retry up to a hard cap.
