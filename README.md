# Confuse

A terminal coding agent you can drive by voice or keyboard. Phase 1 ships the ear daemon,
the state-aware clap decoder, the terminal launch adapters and a minimal app.

```bash
pip install -e .
confuse listen on       # start the detached clap listener + login autostart
confuse listen status   # daemon state, mic, noise floor, registration
confuse listen test     # foreground mic tuning: live RMS and every clap
confuse listen off      # the only way to stop the daemon
confuse                 # the minimal app; clap twice to open, three times to close
```

Configuration lives in the per-user config dir (`config.json`), created on first run from the
values in `architecture.json`. Microphone audio never touches disk and never leaves the machine:
the daemon keeps only a few seconds of RMS frames in RAM.
