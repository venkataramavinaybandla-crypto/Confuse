# Role: Platform facade for terminal launch, autostart and self-window closing.
# Inputs: None (delegates to the per-OS adapter modules).
# Output: launch_confuse(), close_own_window(), autostart enable/disable/status.
# Threats: A wrong adapter silently doing nothing leaves clap-launch broken with no error line.
# Stack: confuse_in.platform.terminal, confuse_in.platform.autostart
from confuse_in.platform.autostart import disable as autostart_disable
from confuse_in.platform.autostart import enable as autostart_enable
from confuse_in.platform.autostart import installed as autostart_installed
from confuse_in.platform.terminal import close_own_window, launch_confuse, spawned_by_daemon

__all__ = [
    "launch_confuse",
    "close_own_window",
    "spawned_by_daemon",
    "autostart_enable",
    "autostart_disable",
    "autostart_installed",
]
