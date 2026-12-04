# Role: The `confuse` command: starts the minimal app, controls the ear daemon with listen on/off/status/test, or runs `voice test`.
# Inputs: sys.argv, per-user config/state paths, the daemon's local IPC, microphone/daemon frames for `listen test` and `voice test`.
# Output: Human-readable status/event lines and process side effects (spawn/stop the daemon, register/remove autostart); exit codes 0/1/2.
# Threats: Starting a second daemon, orphaning the daemon on stop, launching a terminal during `test`, leaking the hidden inject command into help, PID reuse killing an unrelated process.
# Stack: argparse, os, sys, time, subprocess, threading, psutil, confuse_in.{app,config,ipc,lock,paths,platform,voice}, confuse_in.ear.{audio,detector}
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from confuse_in import __version__, app, config, ipc, lock, paths
from confuse_in.platform import autostart_disable, autostart_enable, autostart_installed

START_TIMEOUT = 15.0
STOP_TIMEOUT = 8.0


def _spawn_daemon() -> None:
    env = dict(os.environ)
    module_root = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = module_root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    log = open(paths.daemon_log_path(), "ab", buffering=0)
    args = [sys.executable or "python", "-m", "confuse_in.ear.daemon"]
    if os.name == "nt":
        flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
        subprocess.Popen(
            args,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            creationflags=flags,
            close_fds=True,
        )
    else:
        subprocess.Popen(
            args,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
            close_fds=True,
        )


def _wait_for_status(timeout: float) -> dict | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = ipc.status(timeout=0.6)
        if state is not None:
            return state
        time.sleep(0.2)
    return None


def cmd_on() -> int:
    state = ipc.status(timeout=0.8)
    if state is not None:
        print(f"Ear daemon already running (pid {state.get('pid')}); nothing to do.")
        return 0
    stale_pid = paths.pid_path()
    if stale_pid.exists() and lock.is_locked(paths.lock_path()):
        print("Ear daemon is starting up; nothing to do.")
        return 0
    _spawn_daemon()
    state = _wait_for_status(START_TIMEOUT)
    if state is None:
        print(f"Ear daemon did not come up; see {paths.daemon_log_path()}")
        return 1
    device = state.get("device") or "no microphone found (retrying in background)"
    print(f"Ear daemon started (pid {state.get('pid')}, mic: {device}).")
    ok, detail = autostart_enable()
    if ok:
        print("Autostart at login: registered.")
    else:
        print(f"Autostart at login: failed ({detail}).")
    return 0


def cmd_off() -> int:
    state = ipc.status(timeout=0.8)
    if state is None:
        for path in (paths.pid_path(),):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        autostart_disable()
        print("Ear daemon is not running.")
        return 0
    pid = int(state.get("pid") or 0)
    try:
        ipc.request({"type": "shutdown"}, timeout=2.0)
    except Exception:
        pass
    deadline = time.monotonic() + STOP_TIMEOUT
    while time.monotonic() < deadline:
        if not _pid_alive(pid) or ipc.status(timeout=0.3) is None:
            break
        time.sleep(0.2)
    if _pid_alive(pid):
        try:
            import psutil

            psutil.Process(pid).terminate()
        except Exception:
            pass
    try:
        paths.pid_path().unlink()
    except OSError:
        pass
    ok, detail = autostart_disable()
    if ok:
        print("Ear daemon stopped. Autostart removed.")
    else:
        print(f"Ear daemon stopped. Autostart removal failed ({detail}).")
    return 0


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        import psutil
    except ImportError:  # pragma: no cover
        return False
    return psutil.pid_exists(pid)


def cmd_status() -> int:
    state = ipc.status(timeout=0.8)
    if state is None:
        print("Ear daemon: not running")
        print(f"Autostart at login: {'registered' if autostart_installed() else 'not registered'}")
        return 0
    uptime = float(state.get("uptime_seconds") or 0.0)
    minutes, seconds = divmod(int(uptime), 60)
    hours, minutes = divmod(minutes, 60)
    floor = state.get("noise_floor")
    floor_text = f"{floor:.5f}" if isinstance(floor, (int, float)) else "calibrating"
    device = state.get("device") or (state.get("audio_error") or "no microphone")
    registered = state.get("confuse_registered")
    print("Ear daemon: running")
    print(f"PID: {state.get('pid')}")
    print(f"Uptime: {hours:d}h {minutes:02d}m {seconds:02d}s")
    print(f"Mic device: {device}")
    print(f"Noise floor: {floor_text}{'' if state.get('calibrated') else ' (calibrating)'}")
    if registered:
        pids = ", ".join(str(pid) for pid in state.get("confuse_pids") or [])
        print(f"Confuse registered: yes (pid {pids})")
    else:
        print("Confuse registered: no")
    print(f"Autostart at login: {'registered' if autostart_installed() else 'not registered'}")
    return 0


def cmd_test() -> int:
    from confuse_in.ear.detector import ClapDetector

    cfg = config.load()
    detector = ClapDetector.from_config(cfg)
    try:
        from confuse_in.ear.audio import AudioUnavailable, open_input

        handle = open_input(cfg)
    except AudioUnavailable as exc:
        print(f"Cannot open microphone: {exc}")
        return 1
    print(f"Ear test: {handle.device} @ {handle.samplerate} Hz. Clap now. Ctrl+C to stop.")
    claps = 0
    interactive = sys.stdout.isatty()
    try:
        while True:
            rms = handle.read_rms()
            t = time.monotonic()
            clap = detector.process(rms, t)
            if clap is not None:
                claps += 1
                stamp = time.strftime("%H:%M:%S") + f".{int(t % 1 * 1000):03d}"
                print(f"\rClap #{claps} at {stamp} (rms {rms:.4f})            ", flush=True)
            else:
                floor = f"{detector.noise_floor:.5f}" if detector.calibrated else "calibrating"
                bar = "#" * min(40, int(rms * 100))
                line = f"rms {rms:.4f} | floor {floor} | {bar}"
                if interactive:
                    print(f"\r{line:<70}", end="", flush=True)
                elif int(t * 1000) % 1000 < 20:
                    print(line, flush=True)
    except KeyboardInterrupt:
        print(f"\nEar test stopped. Claps detected: {claps}")
        return 0
    finally:
        handle.close()


def cmd_inject(kind: str) -> int:
    try:
        reply = ipc.request({"type": "inject", "kind": kind}, timeout=3.0)
    except Exception as exc:
        print(f"Inject failed: {exc}")
        return 1
    actions = (reply or {}).get("actions") or []
    print(f"Injected {kind}: actions={actions or ['none']}")
    return 0


def cmd_voice_test() -> int:
    import threading

    from confuse_in.audio import select_audio_source
    from confuse_in.voice import SessionHandle, VoiceInput

    cfg = config.load()
    reg_conn = None
    stop_beat = threading.Event()
    try:
        reg_conn = ipc.connect(timeout=0.5)
        reg_conn.send({"type": "register", "pid": os.getpid(), "spawned": False})
        if reg_conn.poll(1.0):
            reg_conn.recv()
    except Exception:
        if reg_conn is not None:
            try:
                reg_conn.close()
            except OSError:
                pass
            reg_conn = None

    if reg_conn is not None:
        def _beat() -> None:
            while not stop_beat.is_set():
                if stop_beat.wait(1.0):
                    break
                try:
                    reg_conn.send({"type": "heartbeat"})
                    if reg_conn.poll(0.5):
                        reg_conn.recv()
                except (OSError, EOFError):
                    break

        threading.Thread(target=_beat, daemon=True, name="voice-test-beat").start()

    source = select_audio_source(cfg)
    t_start = time.monotonic()

    def _stamp() -> str:
        elapsed = time.monotonic() - t_start
        return f"+{elapsed:6.2f}s"

    def _on_event(name: str, payload: dict) -> None:
        parts = [f"[{_stamp()}] {name}"]
        if "speech_ms" in payload:
            parts.append(f"speech_ms={payload['speech_ms']}")
        if payload.get("discarded"):
            parts.append("discarded=True")
        if "text" in payload:
            parts.append(f"text={payload['text']!r}")
        if "latency_ms" in payload:
            parts.append(f"latency={payload['latency_ms']:.1f}ms")
        if "avg_logprob" in payload:
            parts.append(f"logprob={payload['avg_logprob']:.2f}")
        if "no_speech_prob" in payload:
            parts.append(f"no_speech={payload['no_speech_prob']:.2f}")
        if "reason" in payload:
            parts.append(f"reason={payload['reason']}")
        print(" | ".join(parts), flush=True)

    voice = VoiceInput(cfg=cfg, audio_source=source, on_event=_on_event)
    print(f"Voice test: source={type(source).__name__}, model={cfg['stt']['model']}. Speak now. Ctrl+C to stop.", flush=True)
    try:
        voice.start(SessionHandle(session_id="voice-test", active=True), on_status=lambda msg: print(f"[{_stamp()}] {msg}", flush=True))
    except Exception as exc:
        print(f"Voice test failed to start: {exc}", flush=True)
        stop_beat.set()
        if reg_conn is not None:
            try:
                reg_conn.send({"type": "unregister", "pid": os.getpid()})
                reg_conn.close()
            except OSError:
                pass
        return 1

    try:
        while voice.is_active:
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\nVoice test stopped.", flush=True)
    finally:
        voice.stop()
        stop_beat.set()
        if reg_conn is not None:
            try:
                reg_conn.send({"type": "unregister", "pid": os.getpid()})
                reg_conn.close()
            except OSError:
                pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="confuse",
        description="Confuse: clap twice to open, clap three times to close.",
    )
    parser.add_argument("--version", action="version", version=f"confuse {__version__}")
    sub = parser.add_subparsers(dest="command")
    listen = sub.add_parser("listen", help="control the ear daemon")
    actions = listen.add_subparsers(dest="action", metavar="{on,off,status,test}")
    actions.add_parser("on", help="start the daemon and register autostart at login")
    actions.add_parser("off", help="stop the daemon and remove autostart")
    actions.add_parser("status", help="show daemon state, mic, noise floor and registration")
    actions.add_parser("test", help="foreground mic test: live RMS and every detected clap")
    voice = sub.add_parser("voice", help="voice input diagnostics")
    v_actions = voice.add_subparsers(dest="action", metavar="{test}")
    v_actions.add_parser("test", help="run live voice pipeline and print events with timings")
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Hidden test hook: handled before argparse so it never appears in --help.
    if len(argv) >= 3 and argv[0] == "listen" and argv[1] == "_inject":
        if argv[2] not in ("double", "triple"):
            print("inject expects 'double' or 'triple'")
            return 2
        return cmd_inject(argv[2])
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        return app.main()
    if args.command == "listen":
        action = getattr(args, "action", None)
        if action == "on":
            return cmd_on()
        if action == "off":
            return cmd_off()
        if action == "status":
            return cmd_status()
        if action == "test":
            return cmd_test()
        parser.parse_args(["listen", "--help"])
        return 2
    if args.command == "voice":
        action = getattr(args, "action", None)
        if action == "test":
            return cmd_voice_test()
        parser.parse_args(["voice", "--help"])
        return 2
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
