"""Shared building blocks for unsigned AWK entry points on Samsung hook paths.

The firmware refuses unsigned shell scripts opened by name and unsigned native
executables on writable storage, but runs an AWK program through its read-only
interpreter. Every owned hook therefore has the same shape: an AWK ``BEGIN``
block whose ``system()`` calls start hash-checked work and the preserved vendor
program. This module is the single place that quoting, the verified-worker
idiom and guarded hook replacement are written. No device I/O.

Users: the ``/opt/etc/parseinfo.sh`` Hub dispatcher (``qn90a_dispatch``), the
pre-systemd ``libavePreload`` entry (``qn90a_early``) and the HitComp SSH
service wrapper.
"""

import base64
import hashlib
import json
import shlex

Q = shlex.quote
SHEBANG = "#!/usr/bin/awk -f\n"


def digest(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def awk_string(text):
    """Quote shell text as one AWK string literal (ASCII, newline and tab only)."""
    if any(ord(c) > 126 or (ord(c) < 32 and c not in "\n\t") for c in text):
        raise ValueError("AWK hook text must be printable ASCII")
    return json.dumps(text, ensure_ascii=True)


def system(command):
    return "system(" + awk_string(command) + ")"


def verified_stdin(path, sha256, *args, delimiter="' '"):
    """Shell text that runs ``path`` only with the reviewed bytes.

    The script is fed on standard input: the firmware's signature check applies
    to scripts opened by name. ``delimiter`` is the quoted ``cut`` separator,
    selectable so the text can sit inside either kind of outer quote.
    """
    if len(sha256) != 64 or any(c not in "0123456789abcdef" for c in sha256):
        raise ValueError("Expected a SHA-256 digest")
    target = Q(str(path))
    mode = "".join(" " + Q(a) for a in ("-s", *args)) if args else ""
    return (
        f'test "$(sha256sum {target} | cut -d {delimiter} -f1)" = {sha256} '
        f"&& exec /bin/sh{mode} < {target}"
    )


def detached(command, output="/dev/null"):
    """Run in the background so a slow task never blocks the vendor caller."""
    return f"({command}) >{Q(output)} 2>&1 &"


def render(statements, original=None):
    """Multi-line entry: each statement in order, then the original's status.

    Without ``original`` the entry always exits 0; use that when the vendor
    program is itself one of the detached statements.
    """
    body = "".join("    " + system(s) + "\n" for s in statements)
    if original is None:
        return SHEBANG + "BEGIN {\n" + body + "    exit 0\n}\n"
    return (
        SHEBANG + "BEGIN {\n" + body
        + "    status = " + system(original) + "\n    exit status\n}\n"
    )


def publish_file(path, content, *, mode="755"):
    """Shell text: write exact bytes beside ``path`` and rename them into place."""
    data = content if isinstance(content, bytes) else content.encode()
    new = Q(str(path) + ".couchroot-new")
    return (
        f"test ! -e {new}\ntest ! -L {new}\n"
        f"base64 -d >{new} <<'COUCHROOT_B64'\n"
        + base64.encodebytes(data).decode()
        + "COUCHROOT_B64\n"
        + f"chown root:root {new}\nchmod {mode} {new}\nchsmack -a _ {new}\n"
        + expect(str(path) + ".couchroot-new", digest(data))
        + f"sync\nmv -f {new} {Q(str(path))}\nsync\n"
        + expect(path, digest(data))
    )


def expect(path, sha256):
    target = Q(str(path))
    return f"test ! -L {target}\ntest \"$(sha256sum {target} | cut -d ' ' -f1)\" = {sha256}\n"


def expect_any(path, digests):
    target = Q(str(path))
    cases = "|".join(sorted(digests))
    return (
        f"test ! -L {target}\n"
        f"case \"$(sha256sum {target} | cut -d ' ' -f1)\" in {cases}) ;; *) exit 1;; esac\n"
    )
