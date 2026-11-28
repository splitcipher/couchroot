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
import posixpath
import re
import shlex

Q = shlex.quote
SHEBANG = "#!/usr/bin/awk -f\n"


def digest(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def _validate_sha256(sha256):
    if not isinstance(sha256, str) or len(sha256) != 64 or any(
        c not in "0123456789abcdef" for c in sha256
    ):
        raise ValueError("Expected a SHA-256 digest")
    return sha256


def _validate_abs_path(path):
    text = str(path)
    if (
        not text.startswith("/")
        or text.startswith("//")
        or text == "/"
        or posixpath.normpath(text) != text
        or any(ord(c) < 32 or ord(c) == 127 for c in text)
    ):
        raise ValueError("Expected a normalized absolute path")
    return text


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
    _validate_sha256(sha256)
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


def publish_file(path, content, *, mode="755", exclusive=False):
    """Shell text: write exact bytes beside ``path`` and publish atomically.

    When ``exclusive`` is True, checks absence and links via ``link(2)`` (or
    ``ln -T``) so an existing file, symlink, directory, or symlink-to-directory
    fails with EEXIST instead of being overwritten or linked inside.
    """
    target_path = _validate_abs_path(path)
    if not isinstance(mode, str) or not re.fullmatch(r"[0-7]{3,4}", mode):
        raise ValueError("Invalid file mode: " + repr(mode))
    data = content if isinstance(content, bytes) else content.encode()
    new_path = target_path + ".couchroot-new"
    new_q = Q(new_path)
    target_q = Q(target_path)
    if exclusive:
        publish_cmd = (
            'test ! -e "$target"\n'
            'test ! -L "$target"\n'
            'if command -v link >/dev/null 2>&1; then link "$new" "$target"; '
            'else ln -T "$new" "$target"; fi\n'
            'rm -f "$new"\n'
        )
    else:
        publish_cmd = f"mv -f {new_q} {target_q}\n"
    return (
        "(\n"
        "set -euC\n"
        "umask 077\n"
        f"new={new_q}\n"
        f"target={target_q}\n"
        'test ! -e "$new"\n'
        'test ! -L "$new"\n'
        ': >"$new"\n'
        "trap 'rm -f \"$new\"' EXIT\n"
        "trap 'exit 129' HUP\n"
        "trap 'exit 130' INT\n"
        "trap 'exit 143' TERM\n"
        'base64 -d >|"$new" <<\'COUCHROOT_B64\'\n'
        + base64.encodebytes(data).decode()
        + "COUCHROOT_B64\n"
        + f'chown root:root "$new"\nchmod {mode} "$new"\nchsmack -a _ "$new"\n'
        + expect(new_path, digest(data))
        + "sync\n"
        + publish_cmd
        + "sync\n"
        + "trap - EXIT HUP INT TERM\n"
        + expect(target_path, digest(data))
        + ")\n"
    )


def expect(path, sha256):
    _validate_sha256(sha256)
    target = Q(_validate_abs_path(path))
    return (
        f"test ! -L {target}\n"
        f"test -f {target}\n"
        f"test \"$(sha256sum {target} | cut -d ' ' -f1)\" = {sha256}\n"
    )


def expect_any(path, digests):
    validated = sorted({_validate_sha256(d) for d in digests})
    if not validated:
        raise ValueError("Expected at least one SHA-256 digest")
    target = Q(_validate_abs_path(path))
    cases = "|".join(validated)
    return (
        f"test ! -L {target}\n"
        f"test -f {target}\n"
        f"case \"$(sha256sum {target} | cut -d ' ' -f1)\" in {cases}) ;; *) exit 1;; esac\n"
    )
