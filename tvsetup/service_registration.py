"""Registration evidence and post-install startup finalization for the agent.

This is registration evidence, not process health or unattended boot acceptance.
The generic two-column application inventory intentionally remains unchanged.
"""

import shlex
from .transport import PKG_DB

PACKAGE = "MiniRoot01"
SERVICE = PACKAGE + ".Service"
COLUMNS = (
    "app_id",
    "package",
    "app_component",
    "app_disable",
    "app_onboot",
    "app_autorestart",
)
FIELDS = (*COLUMNS, "package_disable")


def row_sql():
    columns = ["a." + c for c in COLUMNS] + ["p.package_disable"]
    # Preserve SQLite types as well as NULL; never coerce an unfamiliar flag.
    expressions = [
        f"typeof({c}),CASE WHEN {c} IS NULL THEN '-' ELSE hex({c}) END" for c in columns
    ]
    return (
        "SELECT "
        + ",".join(expressions)
        + " FROM package_app_info a JOIN package_info p ON p.package=a.package"
        + f" WHERE a.app_id='{SERVICE}' AND a.package='{PACKAGE}' LIMIT 3;"
    )


def capture_command():
    q = shlex.quote
    schema = (
        "SELECT count(*) FROM pragma_table_info('package_app_info') WHERE name IN ("
        + ",".join("'" + c + "'" for c in COLUMNS)
        + ");"
        + "SELECT count(*) FROM pragma_table_info('package_info') WHERE name IN ('package','package_disable');"
    )
    return (
        f"if schema=$(sqlite3 -readonly {q(PKG_DB)} {q(schema)} 2>/dev/null); then\n"
        f'if test "$schema" = {q("6" + chr(10) + "2")}; then\n'
        f"if rows=$(sqlite3 -readonly -separator '|' {q(PKG_DB)} {q(row_sql())} 2>/dev/null); then\n"
        "printf 'OK\\n%s\\n' \"$rows\"\nelse echo READ_ERROR; fi\n"
        "else echo UNSUPPORTED_SCHEMA; fi\nelse echo READ_ERROR; fi"
    )


def _flag(value):
    if value == {"type": "text", "value": "true"}:
        return True
    if value == {"type": "text", "value": "false"}:
        return False
    return None


def parse_capture(text):
    result = dict(
        schema=1,
        package=PACKAGE,
        service=SERVICE,
        capture="unknown",
        status="unknown",
        reason="incomplete_capture",
        row=None,
        worker_ready="not_observed",
        new_boot_ready="not_observed",
    )
    lines = text.strip().splitlines()
    if lines == ["READ_ERROR"] or lines == ["UNSUPPORTED_SCHEMA"]:
        result.update(capture="error", reason=lines[0].lower())
        return result
    if not lines or lines[0] != "OK":
        return result
    result["capture"] = "observed"
    if len(lines) != 2:
        result["reason"] = "missing_row" if len(lines) == 1 else "duplicate_rows"
        return result
    parts = lines[1].split("|")
    if len(parts) != 2 * len(FIELDS):
        result["reason"] = "malformed_row"
        return result
    row = {}
    try:
        for i, field in enumerate(FIELDS):
            kind, raw = parts[2 * i : 2 * i + 2]
            if kind not in ("null", "text", "integer", "real", "blob") or (
                kind == "null" and raw != "-"
            ):
                raise ValueError()
            value = None if kind == "null" else bytes.fromhex(raw).decode("utf-8")
            row[field] = {"type": kind, "value": value}
    except (ValueError, UnicodeError):
        result["reason"] = "malformed_row"
        return result
    # Do not export unexpected strings or identifiers from an untrusted row.
    if row["app_id"] != {"type": "text", "value": SERVICE} or row["package"] != {
        "type": "text",
        "value": PACKAGE,
    }:
        result["reason"] = "identity_mismatch"
        return result
    if row["app_component"] != {"type": "text", "value": "svcapp"}:
        result["reason"] = "component_mismatch"
        return result
    safe_row = {
        k: v
        if v["value"] in (None, "true", "false")
        else {"type": v["type"], "value": "[unrecognized]"}
        for k, v in row.items()
        if k not in ("app_id", "package", "app_component")
    }
    result["row"] = safe_row
    disabled = [_flag(row[k]) for k in ("app_disable", "package_disable")]
    flags = [_flag(row[k]) for k in ("app_onboot", "app_autorestart")]
    if True in disabled:
        result.update(status="disabled", reason="registration_disabled")
    elif None in disabled or None in flags:
        result["reason"] = "unknown_flags"
    elif flags != [True, True]:
        result.update(status="disabled", reason="startup_flags_disabled")
    else:
        result.update(status="expected", reason="expected_startup_flags")
    return result


def require_expected(state):
    """Refuse readiness without fresh schema-1 evidence."""
    from .common import Refused

    record = state.get("agent_registration")
    if not isinstance(record, dict) or record.get("schema") != 1:
        raise Refused(
            "Agent startup registration unknown; fresh schema-1 readback required"
        )
    if (
        record.get("package"),
        record.get("service"),
        record.get("capture"),
        record.get("status"),
    ) != (PACKAGE, SERVICE, "observed", "expected"):
        raise Refused(
            "Agent startup registration not verified; keep run pending and inspect fresh evidence"
        )


def repair_command():
    """Enable only the two manifest-owned flags on the exact enabled service row."""
    q = shlex.quote
    identity = (
        f"a.app_id='{SERVICE}' AND a.package='{PACKAGE}' "
        "AND a.app_component='svcapp' AND a.app_disable='false'"
    )
    known_flags = (
        "a.app_onboot IN ('true','false') AND a.app_autorestart IN ('true','false')"
    )
    update_identity = identity.replace("a.", "")
    update_flags = known_flags.replace("a.", "")
    sql = "\n".join(
        (
            "BEGIN IMMEDIATE;",
            "CREATE TEMP TABLE setup_registration_guard(ok INTEGER CHECK(ok=1));",
            "INSERT INTO setup_registration_guard SELECT count(*)=1 "
            "FROM package_app_info a JOIN package_info p ON p.package=a.package "
            f"WHERE {identity} AND p.package_disable='false' AND {known_flags};",
            "UPDATE package_app_info SET app_onboot='true',app_autorestart='true' "
            f"WHERE {update_identity} AND {update_flags};",
            "INSERT INTO setup_registration_guard SELECT changes()=1;",
            "DROP TABLE setup_registration_guard;",
            "COMMIT;",
        )
    )
    return (
        f"sqlite3 -bail -cmd '.timeout 2000' {q(PKG_DB)} {q(sql)}\n"
        f"test \"$(sqlite3 -readonly {q(PKG_DB)} 'pragma quick_check;')\" = ok\n"
    )


def finalize_startup(tv):
    """Repair Samsung's known flag reset, then require fresh expected readback.

    Unknown schemas/values and intentionally disabled apps or packages are never
    repaired. The package verifier still independently checks installed bytes.
    """
    from .common import Refused

    record = parse_capture(tv.root(capture_command()))
    if record.get("status") == "expected":
        return record
    if record.get("reason") != "startup_flags_disabled":
        raise Refused(
            "Agent startup registration is not a simple installer flag reset; "
            "refusing automatic repair"
        )
    tv.root(repair_command())
    record = parse_capture(tv.root(capture_command()))
    require_expected({"agent_registration": record})
    return record


def verify_manifest_contract(manifest):
    """Called only after the shared verifier authenticates every package member."""
    from .common import Refused

    services = manifest.findall("{http://tizen.org/ns/widgets}service")
    owned = [service for service in services if service.get("id") == SERVICE]
    if len(owned) != 1 or any(
        owned[0].get(field) != "true" for field in ("on-boot", "auto-restart")
    ):
        raise Refused(
            "Signed agent startup contract differs; explicit policy review required"
        )
