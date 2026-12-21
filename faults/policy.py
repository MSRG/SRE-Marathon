"""Injection policy defaults shared by adapters and the Director spike."""

# Wall-clock auto-recover for every injected fault unless a schedule overrides duration_s.
DEFAULT_AUTO_RECOVER_S = 30 * 60
DEFAULT_AUTO_RECOVER = f"{DEFAULT_AUTO_RECOVER_S // 60}m"
