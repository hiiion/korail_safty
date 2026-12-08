"""사진 AI 선별: 중복·흔들림 판별, 촬영정보 자동 기입 제안, 사진함 배정, 개선 전·후 자동 매칭."""
import io

from PIL import Image, ImageFilter

from app.demo_images import render
from app.services import photo_ai
from conftest import all_items, confirm_ready, fill_all, new_insp, set_result, submit_ready


def scene(key, kind="before", seed="a", blur=0, shift=0):
    img = Image.open(io.BytesIO(render(key, kind, "2026/12/08 10:00", seed))).convert("RGB")
    if shift:
        img = img.crop((shift, shift, img.width, img.height)).resize(img.size)
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def up(c, url, data, name="p.jpg", **meta):
    r = c.post(url, data={"file": (io.BytesIO(data), name), **meta}, content_type="multipart/form-data")
    return r


def test_analysis_marks_duplicates_and_blur():
    def feats(b):
        img = Image.open(io.BytesIO(b)).convert("RGB")
        return photo_ai.features(img)

    photos = [{"id": 1, **feats(scene("oil"))}, {"id": 2, **feats(scene("oil", shift=12))},
              {"id": 3, **feats(scene("oil", blur=3))}, {"id": 4, **feats(scene("ext"))}]
    an = photo_ai.analyze_batch(photos)
    assert an[1]["group"] == an[2]["group"] == an[3]["group"] != an[4]["group"]
    assert sum(an[i]["rep"] for i in (1, 2, 3)) == 1 and not an[3]["rep"]
    assert an[3]["blurry"] and not an[1]["blurry"] and not an[4]["blurry"]
    assert an[4]["rep"] and not an[4]["dup"]


def test_inbox_upload_suggest_assign(make_client):
    c = make_client("insp")
    d = new_insp(c)
    url = f"/api/inspections/{d['id']}/inbox"
    gps = {"lat": "37.55", "lng": "126.97"}
    assert up(c, url, scene("oil"), "a.jpg", taken_at="2026-12-08T09:41", **gps).status_code == 200
    assert up(c, url, scene("oil", shift=10), "b.jpg", taken_at="2026-12-08T09:42", **gps).status_code == 200
    assert up(c, url, scene("pit", blur=3), "c.jpg", taken_at="2026-12-08T09:50").status_code == 200
    # 같은 파일 다시 올리면 거부
    r = up(c, url, scene("oil"), "a.jpg")
    assert r.status_code == 409 and r.json["error"]["code"] == "DUPLICATE"
    # 잘못된 메타데이터는 무시
    assert up(c, url, scene("ext"), "d.jpg", taken_at="어제", lat="999", lng="x").status_code == 200

    data = c.get(url).json["data"]
    s = data["summary"]
    assert s["total"] == 4 and s["dup"] == 1 and s["blurry"] == 1
    sug = data["suggest"]
    assert sug["datetime"]["date"] == "2026-12-08" and sug["datetime"]["time"] == "09:41"
    assert sug["range"] == ["2026-12-08T09:41", "2026-12-08T09:50"] and sug["gps_count"] == 2

    # 중복·흔들림 정리
    drop = [p["id"] for p in data["photos"] if p["dup"] or p["blurry"]]
    r = c.post(f"{url}/delete", json={"ids": drop})
    assert r.json["data"]["deleted"] == 2 and r.json["data"]["summary"]["total"] == 2

    # 항목에 배정 → 현장 사진이 되고 사진함에서 빠진다 (촬영 정보 유지)
    keep = r.json["data"]["photos"][0]["id"]
    it = all_items(d)[0]
    r = c.post(f"/api/inbox/{keep}/assign", json={"item_id": it["id"], "kind": "finding"})
    assert r.status_code == 200, r.json
    pid = r.json["data"]["photo"]["id"]
    d2 = c.get(f"/api/inspections/{d['id']}").json["data"]
    assert pid in [x for i in all_items(d2) if i["id"] == it["id"] for x in i["photos"]]
    assert c.get(f"/photos/{pid}").status_code == 200
    assert c.get(url).json["data"]["summary"]["total"] == 1
    # 적합 항목에는 개선 전 사진 배정 불가
    left = c.get(url).json["data"]["photos"][0]["id"]
    assert c.post(f"/api/inbox/{left}/assign", json={"item_id": it["id"], "kind": "before"}).status_code == 400


def test_place_suggestion_from_past_photos(make_client):
    c = make_client("insp")
    past = new_insp(c, place="수도권 차량기지 검수고 2번선")
    it = all_items(past)[0]
    r = c.post(f"/api/items/{it['id']}/photos", data={"kind": "finding", "file": (io.BytesIO(scene("aisle")), "x.jpg"),
                                                      "lat": "37.5000", "lng": "127.0000"}, content_type="multipart/form-data")
    assert r.status_code == 200
    d = new_insp(c, place="")
    up(c, f"/api/inspections/{d['id']}/inbox", scene("oil"), lat="37.5010", lng="127.0000")  # 약 111m
    sug = c.get(f"/api/inspections/{d['id']}/inbox").json["data"]["suggest"]
    assert sug["places"] and sug["places"][0]["place"] == "수도권 차량기지 검수고 2번선"
    assert 90 <= sug["places"][0]["distance_m"] <= 130


def test_inbox_permissions(make_client):
    c = make_client("insp")
    d = new_insp(c)
    sid = up(c, f"/api/inspections/{d['id']}/inbox", scene("oil")).json["data"]["photo"]["id"]
    other = make_client("insp2")  # 같은 소속: 보기만 가능
    assert other.get(f"/inbox-photos/{sid}/thumb").status_code == 200
    assert up(other, f"/api/inspections/{d['id']}/inbox", scene("pit")).status_code == 403
    assert other.delete(f"/api/inbox/{sid}").status_code == 403
    assert make_client("other").get(f"/inbox-photos/{sid}").status_code == 403


def test_after_photo_auto_match(make_client):
    c, conf = make_client("insp"), make_client("conf")
    d = fill_all(c, new_insp(c))
    items = all_items(d)
    keys = ["oil", "ext", "helmet"]
    for it, key in zip(items, keys):
        v = c.get(f"/api/inspections/{d['id']}").json["data"]["version"]
        set_result(c, v, it["id"], "ng")
        r = c.post(f"/api/items/{it['id']}/photos", data={"kind": "before", "file": (io.BytesIO(scene(key)), "b.jpg")},
                   content_type="multipart/form-data")
        assert r.status_code == 200
    d = c.get(f"/api/inspections/{d['id']}").json["data"]
    submit_ready(c, d)
    confirm_ready(conf, d["id"])

    # 조치 완료 후 사진 (같은 장면의 '개선 후' 모습)을 순서 없이 일괄 등록
    for key in ("helmet", "oil", "ext"):
        assert up(c, "/api/after-inbox", scene(key, kind="after", seed="z"), f"{key}.jpg").status_code == 200
    data = c.get("/api/after-inbox").json["data"]
    assert data["candidate_count"] == 3
    expect = {k: it["id"] for it, k in zip(items, keys)}
    for p in data["photos"]:
        key = p["name"].split(".")[0]
        assert p["matches"][0]["item_id"] == expect[key], (key, p["matches"])
        assert p["suggested"] == expect[key]
    # 담당자가 확인한 매칭 반영 → 개선 후 사진 + 조치 이력
    p = data["photos"][0]
    r = c.post(f"/api/after-inbox/{p['id']}/assign", json={"item_id": p["suggested"]})
    assert r.status_code == 200, r.json
    assert len(r.json["data"]["photos"]) == 2
    rep = c.get(f"/api/inspections/{d['id']}").json["data"]
    target = [i for i in all_items(rep) if i["id"] == p["suggested"]][0]
    assert len(target["after"]) == 1
    # 다른 사람의 개선 후 사진함은 볼 수 없다
    other_photo = data["photos"][1]["id"]
    assert make_client("insp2").post(f"/api/after-inbox/{other_photo}/assign", json={"item_id": p["suggested"]}).status_code == 403
