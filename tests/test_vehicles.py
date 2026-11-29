from fastapi.testclient import TestClient
from sqlalchemy import text

from app import db
from app.main import create_app
from tests.test_monitor import headers

B = "/safe-fare/api/v1/vehicles"


def test_vehicle_crud(with_devices):
    with db.transaction() as c:
        c.execute(text("INSERT INTO dbo.permissions VALUES ('vehicle.read','','TENANT'), ('vehicle.create','','TENANT'), "
                       "('vehicle.update','','TENANT'), ('vehicle.delete','','TENANT')"))
    cl = TestClient(create_app(start_pollers=False))
    h = headers(cl)
    r = cl.post(B, json={"vehicleNumber": " ka01ab1234 ", "chassisNumber": "abc", "passengerCapacity": 50}, headers=h)
    assert r.status_code == 201, r.text
    v = r.json()["data"]
    assert v["vehicleNumber"] == "KA01AB1234" and v["chassisNumber"] == "ABC" and v["deviceAssigned"] is False
    vid = v["id"]
    assert cl.post(B, json={"vehicleNumber": "KA01AB1234"}, headers=h).status_code == 409
    assert cl.post(B, json={"vehicleNumber": "X", "yearOfManufacture": 2100}, headers=h).status_code == 400
    cl.post(B, json={"vehicleNumber": "KA02"}, headers=h)
    assert cl.get(f"{B}?keyword=ka01", headers=h).json()["total"] == 1
    assert cl.get(f"{B}/available", headers=h).json()["total"] == 2
    assert cl.get(f"{B}/summary", headers=h).json()["data"][0]["vehicleNo"] == "KA01AB1234"
    assert cl.put(f"{B}/{vid}", json={"vehicleNumber": "KA02"}, headers=h).status_code == 409
    assert cl.put(f"{B}/{vid}", json={"vehicleNumber": "KA09", "status": "INACTIVE"}, headers=h).json()["data"]["status"] == "INACTIVE"
    with db.transaction() as c:
        c.execute(text("UPDATE dbo.devices SET vehicle_id = :v WHERE id = 1"), {"v": vid})
    g = cl.get(f"{B}/{vid}", headers=h).json()["data"]
    assert g["deviceAssigned"] is True and g["device"]["name"] == "bus-1"
    assert cl.get(f"{B}?assigned=true", headers=h).json()["total"] == 1
    assert cl.delete(f"{B}/{vid}", headers=h).status_code == 409
    with db.transaction() as c:
        c.execute(text("UPDATE dbo.devices SET vehicle_id = NULL"))
    assert cl.delete(f"{B}/{vid}", headers=h).status_code == 200
    assert cl.get(f"{B}/{vid}", headers=h).status_code == 404
