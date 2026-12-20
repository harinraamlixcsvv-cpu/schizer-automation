"""Pure, dependency-free send gates shared by the application and tests."""


def row_is_send_eligible(
    *, permission: str, sent: str, status: str, recipient: str, message_id: str, thread_id: str
) -> bool:
    """Apply the durable Sheet row gates before any source-message checks."""
    return (
        permission.strip().upper() == "YES"
        and sent.strip().upper() != "YES"
        and status.strip().upper() == "DRAFT GENERATED"
        and bool(recipient.strip())
        and bool(message_id.strip())
        and bool(thread_id.strip())
    )


def live_send_enabled(dry_run: bool) -> bool:
    """A live send is possible only when dry-run is explicitly disabled."""
    return not dry_run


def dry_run_from_env(value: str | None) -> bool:
    """Default safe; only an explicit false value enables live-send mode."""
    return (value or "true").strip().lower() != "false"
