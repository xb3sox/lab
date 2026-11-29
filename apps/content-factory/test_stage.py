"""The derived journey stage: what really waits for the owner."""
import stage


def test_awaiting_decision_excludes_scheduled_and_decided():
    sql = stage.awaiting_decision("cv")
    assert "cv.status = 'review'" in sql
    assert "NOT EXISTS (SELECT 1 FROM publication p" in sql
    assert "ap.approved_at IS NOT NULL" in sql
    assert "ORDER BY ap.created_at DESC" in sql


def test_stage_maps_publication_and_approval_to_columns():
    sql = stage.stage_sql("cv")
    for word in ("'published'", "'scheduled'", "'archived'", "p.state = 'confirmed'", "p.state <> 'failed'"):
        assert word in sql
