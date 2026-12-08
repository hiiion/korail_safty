"""사진 AI 선별 (서버 내 이미지 분석 — 외부 전송 없음, Pillow만 사용).

- 중복·유사 사진: 차이 해시(dHash, 64비트) 해밍 거리로 묶고, 묶음마다 가장 선명한 사진을 대표로 고른다.
- 흔들림(초점 흐림): 라플라시안 응답의 분산(선명도 점수)이 낮은 사진을 '흔들림 의심'으로 표시한다.
- 개선 전·후 매칭: 구도(dHash) + 6×6 칸 색 배치 유사도, 촬영 위치(GPS)가 있으면 거리로 가감한다.

판정은 참고용이며 최종 선택은 담당자가 확인한다 (화면에서 대표·제외를 바꿀 수 있음).
"""
import math

from PIL import Image, ImageFilter, ImageOps, ImageStat

DUP_DISTANCE = 10        # dHash 해밍 거리 이하이면 같은 장면(중복·연속 촬영)으로 본다
BLUR_SCORE = 120.0       # 선명도 점수 기준 (640px 회색조 라플라시안 분산)
BLUR_RELATIVE = 0.35     # 같은 묶음 대표 대비 이 비율 미만이면 흔들림 의심
MATCH_MIN = 0.55         # 개선 전·후 자동 매칭 제안 최소 유사도

_LAPLACE = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)


def features(img: Image.Image) -> dict:
    """RGB 이미지 → 분석값 (DB 저장용 문자열·실수)."""
    return {"phash": dhash(img), "colorsig": color_signature(img), "sharpness": round(sharpness(img), 1)}


def dhash(img: Image.Image) -> str:
    g = ImageOps.grayscale(img).resize((9, 8), Image.LANCZOS)
    px = g.tobytes()
    bits = 0
    for y in range(8):
        row = px[y * 9:(y + 1) * 9]
        for x in range(8):
            bits = (bits << 1) | (1 if row[x] > row[x + 1] else 0)
    return f"{bits:016x}"


def hamming(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1")


def sharpness(img: Image.Image) -> float:
    g = ImageOps.grayscale(img)
    g.thumbnail((640, 640), Image.LANCZOS)
    return ImageStat.Stat(g.filter(_LAPLACE)).var[0]


def color_signature(img: Image.Image) -> str:
    """6×6 칸 평균 색(RGB) → 216자 hex. 같은 장소·구도면 칸별 색 배치가 비슷하다."""
    return img.convert("RGB").resize((6, 6), Image.BOX).tobytes().hex()


def color_similarity(a: str, b: str) -> float:
    x, y = bytes.fromhex(a), bytes.fromhex(b)
    if len(x) != len(y) or not x:
        return 0.0
    return 1 - sum(abs(p - q) for p, q in zip(x, y)) / (len(x) * 255)


def distance_m(lat1, lng1, lat2, lng2) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(h)))


def similarity(a: dict, b: dict) -> float:
    """두 사진(dict: phash, colorsig, lat, lng)의 같은 장소·구도 유사도 0~1."""
    if not a.get("phash") or not b.get("phash"):
        return 0.0
    s = 0.4 * (1 - hamming(a["phash"], b["phash"]) / 64)
    if a.get("colorsig") and b.get("colorsig"):
        s += 0.6 * color_similarity(a["colorsig"], b["colorsig"])
    else:
        s /= 0.4
    if None not in (a.get("lat"), a.get("lng"), b.get("lat"), b.get("lng")):
        d = distance_m(a["lat"], a["lng"], b["lat"], b["lng"])
        s += 0.1 if d <= 30 else (-0.25 if d > 300 else 0)
    return max(0.0, min(1.0, s))


def analyze_batch(photos):
    """photos: [{id, phash, sharpness, ...}] → {id: {group, rep, dup, blurry}}.

    해시가 가까운 사진끼리 묶고(유니온 파인드), 묶음에서 선명도가 가장 높은 사진을 대표로 정한다.
    """
    ids = [p["id"] for p in photos]
    parent = {i: i for i in ids}

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(photos):
        for b in photos[i + 1:]:
            if a.get("phash") and b.get("phash") and hamming(a["phash"], b["phash"]) <= DUP_DISTANCE:
                parent[find(a["id"])] = find(b["id"])
    groups = {}
    for p in photos:
        groups.setdefault(find(p["id"]), []).append(p)
    out = {}
    for n, (_root, members) in enumerate(sorted(groups.items(), key=lambda kv: min(m["id"] for m in kv[1])), start=1):
        best = max(members, key=lambda m: (m.get("sharpness") or 0, -m["id"]))
        for m in members:
            sh = m.get("sharpness") or 0
            blurry = sh < BLUR_SCORE or (m is not best and sh < (best.get("sharpness") or 0) * BLUR_RELATIVE)
            out[m["id"]] = {"group": n, "group_size": len(members), "rep": m is best, "dup": m is not best,
                            "blurry": bool(blurry)}
    return out


def best_matches(photo: dict, candidates, limit=3):
    """candidates: [{key, ...photo features}] → 유사도 높은 순 [(key, score)] (같은 key는 최고점만)."""
    best = {}
    for c in candidates:
        s = similarity(photo, c)
        if s > best.get(c["key"], -1):
            best[c["key"]] = s
    return sorted(best.items(), key=lambda kv: -kv[1])[:limit]
