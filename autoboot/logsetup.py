"""Logging: syslog-priority prefixes under systemd (so `journalctl -p err` works)."""

import logging
import os
import sys

_PRIORITY = {logging.DEBUG: 7, logging.INFO: 6, logging.WARNING: 4,
             logging.ERROR: 3, logging.CRITICAL: 2}


class JournalFormatter(logging.Formatter):
    """Prefix every line with <N> so journald records the right priority.

    journald strips the prefix (SyslogLevelPrefix=yes is the default); the
    journal already adds timestamps, so we don't.
    """

    def format(self, record):
        prio = _PRIORITY.get(record.levelno, 6)
        return "\n".join(f"<{prio}>{line}" for line in super().format(record).splitlines())


def _stderr_is_journal() -> bool:
    """systemd sets JOURNAL_STREAM=dev:inode of the journal socket; compare with stderr.

    (Just checking the variable exists isn't enough: child processes inherit it.)
    """
    try:
        dev, ino = map(int, os.environ["JOURNAL_STREAM"].split(":"))
        st = os.fstat(sys.stderr.fileno())
        return (st.st_dev, st.st_ino) == (dev, ino)
    except (KeyError, ValueError, OSError):
        return False


def setup(verbose: bool = False) -> None:
    handler = logging.StreamHandler(sys.stderr)
    if _stderr_is_journal():
        handler.setFormatter(JournalFormatter("%(name)s: %(message)s"))
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                                               "%H:%M:%S"))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
