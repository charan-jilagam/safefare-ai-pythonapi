from fastapi.testclient import TestClient

from app import db
from app.main import create_app
from app.modules import notifications as n
from tests.test_monitor import headers

B = "/safe-fare/api/v1"


def test_notifications_flow_and_push_tokens(seeded):
    with db.transaction() as c:
        n.notify(c, 1, 1, "ALARM", 1, "Overspeed", "bus-1 at 90", "ALERT", 5, {"speed": 90})
        n.notify(c, 1, 1, "AI_EVENT", 2, "Drowsy", None, "ALERT", 6)
        n.notify(c, 1, 99, "ALARM", 1, "ghost", None, None)          # user not in tenant: skipped
        assert n.users_with_roles(c, 1, ["ADMIN"]) == [1]
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    assert cl.get(f"{B}/notifications/unread-count", headers=h).json()["data"] == {"unread": 2}
    p = cl.get(f"{B}/notifications/poll", headers=h).json()["data"]
    assert p["unreadTotal"] == 2 and p["alarm"]["items"][0]["details"] == {"speed": 90}
    lst = cl.get(f"{B}/notifications?type=ALARM", headers=h).json()
    assert lst["total"] == 1 and lst["data"][0]["read"] is False
    nid = lst["data"][0]["id"]
    assert cl.post(f"{B}/notifications/{nid}/read", headers=h).json()["data"]["read"] is True
    assert cl.post(f"{B}/notifications/999/read", headers=h).status_code == 404
    assert cl.post(f"{B}/notifications/read-all", headers=h).json()["data"] == {"updated": 1}
    t = {"platform": "ANDROID", "token": "abc", "locale": "en"}
    assert cl.post(f"{B}/me/push-tokens", json=t, headers=h).json()["data"]["active"] is True
    cl.post(f"{B}/me/push-tokens", json={**t, "locale": "hi"}, headers=h)
    toks = cl.get(f"{B}/me/push-tokens", headers=h).json()["data"]
    assert len(toks) == 1 and toks[0]["locale"] == "hi"
    assert cl.post(f"{B}/me/push-tokens", json={**t, "platform": "X"}, headers=h).status_code == 400
    assert cl.request("DELETE", f"{B}/me/push-tokens", json={"token": "abc"}, headers=h).status_code == 200
    assert cl.get(f"{B}/me/push-tokens", headers=h).json()["data"] == []
