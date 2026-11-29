"""Read-only presentation of publication delivery."""

TELEGRAM_HANDOFF_SQL = "coalesce(starts_with(p.provider_id, 'telegram:'), false)"


def pipeline_stage_sql() -> str:
    """A confirmed public post wins when a content version has multiple deliveries."""
    confirmed = """
        SELECT 1 FROM publication p
        WHERE p.workspace_id = cv.workspace_id AND p.content_version_id = cv.id
          AND p.state = 'confirmed'
    """
    return f"""CASE
        WHEN cv.status = 'archived' THEN cv.status
        WHEN EXISTS ({confirmed} AND NOT {TELEGRAM_HANDOFF_SQL}) THEN 'published'
        WHEN EXISTS ({confirmed} AND {TELEGRAM_HANDOFF_SQL}) THEN 'handed_off'
        ELSE cv.status END"""
