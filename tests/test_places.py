"""등록 장소: 사진 GPS가 반경 안이면 장소 제안, 관리자 화면에서 좌표 관리."""
import io

from PIL import Image

from app.extensions import db
from app.models import Place
from app.places_seed import PLACES, seed_places
from conftest import new_insp


def jpeg(color=(90, 120, 160)):
    buf = io.BytesIO()
    Image.new("RGB", (320, 240), color).save(buf, "JPEG")
    return buf.getvalue()


def up(c, pid, **meta):
    r = c.post(f"/api/inspections/{pid}/inbox", data={"file": (io.BytesIO(jpeg()), "a.jpg"), **meta},
               content_type="multipart/form-data")
    assert r.status_code == 200, r.json


def test_seed_places_idempotent(app):
    with app.app_context():
        assert seed_places() == len(PLACES)
        assert seed_places() == 0
        p = Place.query.filter_by(name="수도권철도차량정비단").one()
        assert p.lat and p.radius_m == 800 and p.verified == 0
        assert Place.query.filter_by(source="none").count() == 2


def test_registered_place_suggested(app, make_client):
    with app.app_context():
        seed_places()
    c = make_client("insp")
    d = new_insp(c, place="")
    up(c, d["id"], lat="37.6105", lng="126.8260")  # 수도권철도차량정비단 기준점에서 약 50m
    places = c.get(f"/api/inspections/{d['id']}/inbox").json["data"]["suggest"]["places"]
    assert places[0]["place"] == "수도권철도차량정비단" and places[0]["source"] == "registered"
    assert places[0]["distance_m"] < 100 and places[0]["verified"] is False
    # 반경 밖이면 제안 없음, 사용 중지한 장소는 제외
    d2 = new_insp(c, place="")
    up(c, d2["id"], lat="37.70", lng="126.95")
    assert c.get(f"/api/inspections/{d2['id']}/inbox").json["data"]["suggest"]["places"] == []
    with app.app_context():
        Place.query.filter_by(name="수도권철도차량정비단").update({"is_active": 0})
        db.session.commit()
    assert c.get(f"/api/inspections/{d['id']}/inbox").json["data"]["suggest"]["places"] == []


def test_admin_places_page(app, make_client):
    with app.app_context():
        seed_places()
        pid = Place.query.filter_by(name="시흥차량사업소").one().id
    assert make_client("insp").get("/admin/places").status_code == 403
    admin = make_client("admin")
    page = admin.get("/admin/places").get_data(as_text=True)
    assert "수도권철도차량정비단" in page and "좌표 없음" in page
    r = admin.post("/admin/places", data={"act": "update", "place_id": pid, "name": "시흥차량사업소", "group_name": "차량사업소",
                                         "lat": "37.4512", "lng": "126.9020", "radius_m": "600", "verified": "1", "is_active": "1"})
    assert r.status_code == 302
    with app.app_context():
        p = db.session.get(Place, pid)
        assert (p.lat, p.lng, p.radius_m, p.verified, p.source) == (37.4512, 126.902, 600, 1, "manual")
    # 범위 밖 좌표는 거부
    admin.post("/admin/places", data={"act": "update", "place_id": pid, "name": "시흥차량사업소", "lat": "10", "lng": "10", "radius_m": "600"})
    with app.app_context():
        assert db.session.get(Place, pid).lat == 37.4512
    admin.post("/admin/places", data={"act": "create", "name": "테스트 검수고", "lat": "36.5", "lng": "127.5", "radius_m": "300"})
    with app.app_context():
        assert Place.query.filter_by(name="테스트 검수고").one().source == "manual"
