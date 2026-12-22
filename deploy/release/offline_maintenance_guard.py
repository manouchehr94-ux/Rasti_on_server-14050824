"""Review candidate: persistent gate for normal operations on RastiSi.

The root maintenance controller must create/remove the marker under the SAME
exclusive deploy.lock. This module never writes state or attests a live fence.
"""
from pathlib import Path
import stat
import sys

BASE = Path("/srv/rastisi")
DIRECTORY = Path("/etc/rastisi/offline-fence")
MARKER = "closed.json"


def blocked(base):
    try:
        if Path(base).resolve() != BASE:
            return False
        # Mandatory trusted directory on production, including all ancestors.
        for path in (DIRECTORY, *DIRECTORY.parents):
            st = path.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
                return True
        try:
            (DIRECTORY / MARKER).lstat()
        except FileNotFoundError:
            return False
        return True  # Any entry (including a dangling symlink) blocks.
    except (OSError, RuntimeError):
        return True


if __name__ == "__main__":
    if len(sys.argv) != 2 or blocked(sys.argv[1]):
        print("offline maintenance gate closed or unavailable", file=sys.stderr)
        sys.exit(75)
