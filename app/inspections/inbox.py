"""사진함 API — 사진 일괄 등록 + AI 선별(중복·흔들림) + 촬영정보 자동 기입 + 개선 전·후 자동 매칭.

- 점검 사진함 (/api/inspections/<pid>/inbox): 점검 작성자가 현장 사진을 한꺼번에 올리면
  중복·흔들림을 판별하고 대표 사진을 골라 준다. 담당자가 항목에 배정하면 현장/개선 전 사진이 된다.
  사진의 촬영 일시·위치로 점검 일시와 장소 후보를 제안한다.
- 개선 후 사진함 (/api/after-inbox): 조치 완료 후 사진을 한꺼번에 올리면
  조치 대상 부적합 항목의 개선 전 사진과 비교해 어느 항목의 개선 후 사진인지 제안한다.

판정·매칭은 참고용 제안이며, 실제 반영은 담당자가 확인(배정 버튼)해야 이루어진다.
"""
import hashlib
import re

from flask import abort, current_app, request
from flask_login import current_user, login_required
from ..apiutil import body, ok
from ..extensions import db
from ..models import Inspection, InspectionItem, Photo, Place, StagedPhoto
from ..services import images, photo_ai
from ..services.permissions import can_action, can_view, visible_inspections
from ..timeutil import now_iso
from .api import (
    COMPLETED,
    KIND_LABELS,
    ApiError,
    _done,
    _log_action,
    _require_photo_perm,
    _send,
    bp,
    get_insp,
    get_item,
    require_edit,
)

INBOX_MAX = 100          # 점검 사진함 최대 장수
AFTER_INBOX_MAX = 60     # 개선 후 사진함 최대 장수
PLACE_RADIUS_M = 500     # 장소 후보로 제안할 최대 거리
_TAKEN_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$")


# ---------------------------------------------------------------------------
# 공통
# ---------------------------------------------------------------------------
def photo_meta_from_form(form) -> dict:
    """브라우저가 원본 사진의 EXIF에서 읽어 보낸 촬영 일시·위치 (서버 저장 파일에는 EXIF를 남기지 않는다)."""
    out = {"taken_at": None, "lat": None, "lng": None}
    t = (form.get("taken_at") or "").strip()
    if _TAKEN_RE.match(t):
        out["taken_at"] = t
    try:
        lat, lng = float(form.get("lat")), float(form.get("lng"))
        if -90 <= lat <= 90 and -180 <= lng <= 180 and not (lat == 0 and lng == 0):
            out["lat"], out["lng"] = round(lat, 6), round(lng, 6)
    except (TypeError, ValueError):
        pass
    return out


def _stage_upload(insp, limit):
    f = request.files.get("file")
    if not f:
        raise ApiError("VALIDATION", "첨부할 파일이 없습니다.", 400)
    q = StagedPhoto.query.filter_by(inspection_id=insp.id) if insp else \
        StagedPhoto.query.filter_by(owner_id=current_user.id, inspection_id=None)
    if q.count() >= limit:
        raise ApiError("LIMIT", f"사진함에는 최대 {limit}장까지 둘 수 있습니다. 배정하거나 정리한 뒤 다시 올리세요.", 400)
    raw = f.read()
    src = hashlib.sha256(raw).hexdigest()
    if q.filter_by(src_sha256=src).first():
        raise ApiError("DUPLICATE", f"이미 사진함에 있는 사진입니다: {f.filename or '사진'}", 409)
    try:
        meta = images.process_photo(raw)
    except images.ImageError as e:
        raise ApiError("INVALID_IMAGE", str(e), 400)
    sp = StagedPhoto(owner_id=current_user.id, inspection_id=insp.id if insp else None, src_sha256=src,
                     original_name=(f.filename or "")[:200], created_at=now_iso(),
                     **meta, **photo_meta_from_form(request.form))
    db.session.add(sp)
    db.session.commit()
    return sp


def _staged_row(sp, a=None):
    a = a or {}
    return {"id": sp.id, "name": sp.original_name or "", "taken_at": sp.taken_at, "has_gps": sp.lat is not None,
            "sharpness": sp.sharpness, "group": a.get("group"), "group_size": a.get("group_size", 1),
            "rep": a.get("rep", True), "dup": a.get("dup", False), "blurry": a.get("blurry", False)}


def _get_staged(sid):
    sp = db.session.get(StagedPhoto, sid)
    if not sp:
        raise ApiError("NOT_FOUND", "사진함에서 사진을 찾을 수 없습니다.", 404)
    return sp


def _can_manage_staged(sp):
    if sp.inspection_id is None:
        return sp.owner_id == current_user.id
    insp = db.session.get(Inspection, sp.inspection_id)
    return insp is not None and insp.inspector_id == current_user.id


def _remove_staged(sp, keep_files=False):
    if not keep_files:
        images.remove_file(sp.stored_path)
        images.remove_file(sp.thumb_path)
    db.session.delete(sp)


def _photo_from_staged(sp, item, kind):
    p = Photo(item_id=item.id, kind=kind, stored_path=sp.stored_path, thumb_path=sp.thumb_path,
              original_name=sp.original_name, mime=sp.mime, size_bytes=sp.size_bytes, width=sp.width,
              height=sp.height, sha256=sp.sha256, uploaded_by=current_user.id, created_at=now_iso(),
              taken_at=sp.taken_at, lat=sp.lat, lng=sp.lng, phash=sp.phash, colorsig=sp.colorsig,
              sharpness=sp.sharpness)
    db.session.add(p)
    _remove_staged(sp, keep_files=True)  # 파일은 그대로 옮겨 쓴다
    return p


@bp.get("/inbox-photos/<int:sid>")
@bp.get("/inbox-photos/<int:sid>/<size>")
@login_required
def view_staged(sid, size="full"):
    sp = db.session.get(StagedPhoto, sid)
    if not sp:
        abort(404)
    if sp.inspection_id is None:
        if sp.owner_id != current_user.id:
            abort(403)
    elif not can_view(current_user, db.session.get(Inspection, sp.inspection_id)):
        abort(403)
    return _send(sp.thumb_path if size == "thumb" else sp.stored_path, "image/jpeg")


@bp.delete("/api/inbox/<int:sid>")
@login_required
def delete_staged(sid):
    sp = _get_staged(sid)
    if not _can_manage_staged(sp):
        raise ApiError("FORBIDDEN", "권한이 없습니다.", 403)
    _remove_staged(sp)
    db.session.commit()
    return ok({"deleted": True})


# ---------------------------------------------------------------------------
# 점검 사진함
# ---------------------------------------------------------------------------
def _suggest(insp, photos):
    """촬영 일시·위치 → 점검 일시와 장소 후보."""
    out = {"datetime": None, "range": None, "gps_count": 0, "places": []}
    times = sorted(p.taken_at for p in photos if p.taken_at)
    if times:
        first = times[0]
        out["datetime"] = {"date": first[:10], "time": first[11:16],
                           "differs": (insp.inspect_date, insp.inspect_time) != (first[:10], first[11:16])}
        out["range"] = [first, times[-1]]
    pts = [(p.lat, p.lng) for p in photos if p.lat is not None]
    out["gps_count"] = len(pts)
    if not pts:
        return out
    lat = sorted(x for x, _ in pts)[len(pts) // 2]
    lng = sorted(y for _, y in pts)[len(pts) // 2]
    # 조회 가능한 다른 점검의 위치 정보가 있는 사진 → 가장 가까운 장소명
    vis = visible_inspections(current_user).with_entities(Inspection.id)
    rows = (db.session.query(Inspection.place, Photo.lat, Photo.lng)
            .join(InspectionItem, InspectionItem.inspection_id == Inspection.id)
            .join(Photo, Photo.item_id == InspectionItem.id)
            .filter(Inspection.id.in_(vis), Inspection.id != insp.id, Photo.lat.isnot(None), Inspection.place != "")
            .order_by(Photo.id.desc()).limit(3000).all())
    best = {}
    for place, plat, plng in rows:
        d = photo_ai.distance_m(lat, lng, plat, plng)
        if d <= PLACE_RADIUS_M and d < best.get(place, 1e9):
            best[place] = d
    # 기존 점검 장소명(세부 위치까지 있음)을 먼저, 그다음 등록 장소(정비단·사업소 단위)
    hist = [{"place": k, "distance_m": round(v), "source": "history"}
            for k, v in sorted(best.items(), key=lambda kv: kv[1])[:3]]
    reg = []
    for pl in Place.query.filter(Place.is_active == 1, Place.lat.isnot(None), Place.lng.isnot(None)).all():
        d = photo_ai.distance_m(lat, lng, pl.lat, pl.lng)
        if d <= pl.radius_m and pl.name not in best:
            reg.append({"place": pl.name, "distance_m": round(d), "source": "registered", "verified": bool(pl.verified)})
    reg.sort(key=lambda x: x["distance_m"])
    out["places"] = hist + reg[:2]
    return out


def inbox_payload(insp):
    photos = StagedPhoto.query.filter_by(inspection_id=insp.id).order_by(StagedPhoto.taken_at, StagedPhoto.id).all()
    an = photo_ai.analyze_batch([{"id": p.id, "phash": p.phash, "sharpness": p.sharpness} for p in photos])
    rows = [_staged_row(p, an.get(p.id)) for p in photos]
    return {
        "photos": rows,
        "summary": {"total": len(rows), "rep": sum(1 for r in rows if r["rep"] and not r["blurry"]),
                    "dup": sum(1 for r in rows if r["dup"]), "blurry": sum(1 for r in rows if r["blurry"])},
        "suggest": _suggest(insp, photos),
    }


@bp.get("/api/inspections/<pid>/inbox")
@login_required
def get_inbox(pid):
    return ok(inbox_payload(get_insp(pid)))


@bp.post("/api/inspections/<pid>/inbox")
@login_required
def upload_inbox(pid):
    insp = get_insp(pid)
    require_edit(insp)
    sp = _stage_upload(insp, INBOX_MAX)
    return ok({"photo": _staged_row(sp)})


@bp.post("/api/inspections/<pid>/inbox/delete")
@login_required
def delete_inbox_many(pid):
    """선택한 사진 일괄 삭제 (화면에서 '중복·흔들림 정리'로 고른 사진)."""
    insp = get_insp(pid)
    require_edit(insp)
    ids = {int(x) for x in (body().get("ids") or []) if str(x).isdigit()}
    n = 0
    for sp in StagedPhoto.query.filter(StagedPhoto.inspection_id == insp.id, StagedPhoto.id.in_(ids)).all():
        _remove_staged(sp)
        n += 1
    db.session.commit()
    return ok({"deleted": n, **inbox_payload(insp)})


@bp.post("/api/inbox/<int:sid>/assign")
@login_required
def assign_staged(sid):
    """점검 사진함 사진 → 항목의 현장 사진 / 개선 전 사진 (개선 후 사진도 가능)."""
    sp = _get_staged(sid)
    if sp.inspection_id is None:
        raise ApiError("VALIDATION", "개선 후 사진함 사진은 부적합 관리 화면에서 배정하세요.", 400)
    data = body()
    try:
        it, insp = get_item(int(data.get("item_id")))
    except (TypeError, ValueError):
        raise ApiError("VALIDATION", "항목을 선택하세요.", 400)
    if insp.id != sp.inspection_id:
        raise ApiError("VALIDATION", "같은 점검의 항목에만 배정할 수 있습니다.", 400)
    kind = data.get("kind") or "finding"
    if kind not in KIND_LABELS:
        raise ApiError("VALIDATION", "kind 값이 올바르지 않습니다.", 400)
    _require_photo_perm(insp, it, kind)
    n = len(it.live_photos(kind))
    if n >= current_app.config["MAX_PHOTOS_PER_ITEM"]:
        raise ApiError("LIMIT", f"{KIND_LABELS[kind]}은 항목당 최대 {current_app.config['MAX_PHOTOS_PER_ITEM']}장까지 첨부할 수 있습니다.", 400)
    p = _photo_from_staged(sp, it, kind)
    if kind == "action":
        _log_action(insp, it, "개선 후 사진", f"{n}장", f"{n + 1}장")
    insp.bump()
    db.session.commit()
    return _done(insp, {"photo": {"id": p.id, "kind": kind}, "item_id": it.id})


# ---------------------------------------------------------------------------
# 개선 후 사진함 (부적합 관리 — 개선 전 사진과 자동 매칭)
# ---------------------------------------------------------------------------
def _ensure_features(photos):
    """분석값이 없는 기존 사진은 썸네일로 구도·색 배치 값을 채운다 (한 번만)."""
    changed = False
    for p in photos:
        if p.phash and p.colorsig:
            continue
        try:
            f = images.features_of(p.thumb_path)
        except Exception:  # 파일 누락 등 — 매칭 대상에서만 빠진다
            current_app.logger.warning("photo features failed: %s", p.id)
            continue
        p.phash, p.colorsig = f["phash"], f["colorsig"]
        changed = True
    if changed:
        db.session.commit()


def _match_candidates():
    """조치가 끝나지 않은 부적합 항목(제출·확정, 개선조치 권한 있음)과 그 개선 전·현장 사진."""
    vis = visible_inspections(current_user).filter(Inspection.status.in_(COMPLETED))
    items = (InspectionItem.query.join(Inspection, InspectionItem.inspection_id == Inspection.id)
             .filter(Inspection.id.in_(vis.with_entities(Inspection.id)), InspectionItem.result == "ng",
                     InspectionItem.is_deleted == 0).all())
    out = []
    for it in items:
        insp = it.inspection
        g = it.action
        if not can_action(current_user, insp) or (g and g.status == "done"):
            continue
        refs = [p for p in it.photos if not p.is_deleted and p.kind in ("before", "finding")]
        if not refs:
            continue
        out.append((it, insp, refs))
    _ensure_features([p for _, _, refs in out for p in refs])
    return out


def after_inbox_payload():
    photos = (StagedPhoto.query.filter_by(owner_id=current_user.id, inspection_id=None)
              .order_by(StagedPhoto.taken_at, StagedPhoto.id).all())
    cands = _match_candidates() if photos else []
    feats = [{"key": it.id, **p.ai_features()} for it, _, refs in cands for p in refs]
    info = {it.id: {"item_id": it.id, "name": it.name, "place": insp.place, "date": insp.inspect_date,
                    "report_no": insp.report_no or "", "insp_id": insp.public_id,
                    "content": (it.action.content if it.action else "") or "",
                    "before": [p.id for p in refs if p.kind == "before"] or [p.id for p in refs][:1],
                    "after_count": len(it.live_photos("action"))}
            for it, insp, refs in cands}
    rows = []
    for sp in photos:
        top = photo_ai.best_matches(sp.ai_features(), feats)
        r = _staged_row(sp)
        r["matches"] = [{"item_id": k, "score": round(s * 100)} for k, s in top]
        r["suggested"] = top[0][0] if top and top[0][1] >= photo_ai.MATCH_MIN else None
        rows.append(r)
    used = {m["item_id"] for r in rows for m in r["matches"]}
    return {"photos": rows, "items": {k: v for k, v in info.items() if k in used},
            "candidate_count": len(cands), "min_score": round(photo_ai.MATCH_MIN * 100)}


@bp.get("/api/after-inbox")
@login_required
def get_after_inbox():
    return ok(after_inbox_payload())


@bp.post("/api/after-inbox")
@login_required
def upload_after_inbox():
    sp = _stage_upload(None, AFTER_INBOX_MAX)
    return ok({"photo": _staged_row(sp)})


@bp.post("/api/after-inbox/<int:sid>/assign")
@login_required
def assign_after(sid):
    """개선 후 사진함 사진 → 부적합 항목의 개선 후 사진 (담당자가 확인한 매칭만 반영)."""
    sp = _get_staged(sid)
    if sp.inspection_id is not None or sp.owner_id != current_user.id:
        raise ApiError("FORBIDDEN", "권한이 없습니다.", 403)
    try:
        it, insp = get_item(int(body().get("item_id")))
    except (TypeError, ValueError):
        raise ApiError("VALIDATION", "항목을 선택하세요.", 400)
    _require_photo_perm(insp, it, "action")
    n = len(it.live_photos("action"))
    if n >= current_app.config["MAX_PHOTOS_PER_ITEM"]:
        raise ApiError("LIMIT", f"개선 후 사진은 항목당 최대 {current_app.config['MAX_PHOTOS_PER_ITEM']}장까지 첨부할 수 있습니다.", 400)
    p = _photo_from_staged(sp, it, "action")
    _log_action(insp, it, "개선 후 사진", f"{n}장", f"{n + 1}장")
    insp.bump()
    db.session.commit()
    return ok({"photo": {"id": p.id, "kind": "action"}, "item_id": it.id, **after_inbox_payload()})


@bp.post("/api/after-inbox/delete")
@login_required
def delete_after_many():
    ids = {int(x) for x in (body().get("ids") or []) if str(x).isdigit()}
    rows = StagedPhoto.query.filter(StagedPhoto.owner_id == current_user.id, StagedPhoto.inspection_id.is_(None),
                                    StagedPhoto.id.in_(ids)).all()
    for sp in rows:
        _remove_staged(sp)
    db.session.commit()
    return ok({"deleted": len(rows), **after_inbox_payload()})

