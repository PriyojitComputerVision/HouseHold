"""Notice board: admins post, everyone in the household sees, members cannot post,
other households cannot see, global notices are Super Admin only, expiry and read state."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


def test_admin_posts_everyone_sees_and_members_cannot_post(client):
    admin = client.super_admin()
    boss = client.make_user(admin, "n_boss", role="ADMIN")
    member = client.make_user(admin, "n_member")
    r = boss.post("/api/v1/notices", json={"title": "Water supply off Sunday", "message": "Store water on Saturday night.",
                                           "priority": "urgent", "pinned": True})
    assert r.status_code == 201, r.text
    nid = r.json()["id"]
    seen = member.get("/api/v1/notices").json()
    assert seen[0]["title"] == "Water supply off Sunday" and seen[0]["pinned"] and seen[0]["read"] is False
    assert seen[0]["can_manage"] is False
    # Urgent notices also arrive as notifications.
    assert any(n["type"] == "notice" for n in member.get("/api/v1/notifications").json()["items"])
    assert member.post(f"/api/v1/notices/{nid}/read").status_code == 200
    assert member.get("/api/v1/notices").json()[0]["read"] is True
    # Members cannot post, edit or delete.
    assert member.post("/api/v1/notices", json={"title": "x", "message": "y"}).status_code == 403
    assert member.patch(f"/api/v1/notices/{nid}", json={"title": "x"}).status_code == 403
    assert member.delete(f"/api/v1/notices/{nid}").status_code == 403
    # Admin edits and removes.
    assert boss.patch(f"/api/v1/notices/{nid}", json={"priority": "info"}).status_code == 200
    assert boss.delete(f"/api/v1/notices/{nid}").status_code == 200
    assert member.get("/api/v1/notices").json() == []


def test_household_isolation_global_notices_and_expiry(client):
    admin = client.super_admin()
    hh2 = admin.post("/api/v1/households", json={"name": "Next door"}).json()["id"]
    outsider = client.make_user(admin, "n_out", household_id=hh2)
    boss = client.make_user(admin, "n_boss2", role="ADMIN")
    own = boss.post("/api/v1/notices", json={"title": "Family dinner", "message": "Friday 8 pm"}).json()["id"]
    assert outsider.get("/api/v1/notices").json() == []
    assert outsider.post(f"/api/v1/notices/{own}/read").status_code == 404
    # Only the Super Admin can post to every household.
    assert boss.post("/api/v1/notices", json={"title": "All", "message": "x", "for_all_households": True}).status_code == 403
    assert admin.post("/api/v1/notices", json={"title": "Maintenance tonight", "message": "App offline 11 pm",
                                               "for_all_households": True}).status_code == 201
    assert [n["title"] for n in outsider.get("/api/v1/notices").json()] == ["Maintenance tonight"]
    # Expired notices disappear for readers but stay visible to managers with include_inactive.
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    older = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    boss.patch(f"/api/v1/notices/{own}", json={"starts_at": older, "expires_at": past})
    assert "Family dinner" not in [n["title"] for n in boss.get("/api/v1/notices").json()]
    assert "Family dinner" in [n["title"] for n in boss.get("/api/v1/notices", params={"include_inactive": True}).json()]
    bad = boss.post("/api/v1/notices", json={"title": "x", "message": "y", "starts_at": past, "expires_at": older})
    assert bad.status_code == 422
