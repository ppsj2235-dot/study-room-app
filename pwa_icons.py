"""
앱 아이콘(PNG)을 코드로 그려서 내려주는 모듈.

사이트 로고(잎사귀)와 같은 초록 그라데이션 배경 + 크림색 잎사귀입니다.
별도의 이미지 파일 없이 Pillow로 그리며, 한 번 그린 결과는 메모리에 저장해 재사용합니다.
아이콘 디자인을 바꾸고 싶으면 아래 색상/크기 값만 고치면 됩니다.
"""
import io
from functools import lru_cache

from PIL import Image, ImageDraw

CREAM = (243, 236, 216)
STOPS = [(0.0, (18, 184, 134)), (0.45, (11, 110, 82)), (1.0, (6, 60, 48))]  # 배경 그라데이션


def _bezier(p0, p1, p2, p3, n=500):
    pts = []
    for i in range(n + 1):
        t = i / n
        u = 1 - t
        x = u**3 * p0[0] + 3 * u * u * t * p1[0] + 3 * u * t * t * p2[0] + t**3 * p3[0]
        y = u**3 * p0[1] + 3 * u * u * t * p1[1] + 3 * u * t * t * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def _background(size):
    """왼쪽 위에서 퍼지는 초록 그라데이션 (작게 계산해서 키우면 빠르고 부드럽습니다)."""
    s = 128
    img = Image.new("RGB", (s, s))
    px = img.load()
    cx, cy, radius = 0.2 * s, 0.12 * s, 1.1 * s
    for y in range(s):
        for x in range(s):
            d = (((x - cx) ** 2 + (y - cy) ** 2) ** 0.5) / radius
            d = min(max(d, 0.0), 1.0)
            for i in range(len(STOPS) - 1):
                a, ca = STOPS[i]
                b, cb = STOPS[i + 1]
                if d <= b:
                    t = (d - a) / (b - a)
                    px[x, y] = tuple(int(ca[k] + (cb[k] - ca[k]) * t) for k in range(3))
                    break
    return img.resize((size, size), Image.BICUBIC)


def _draw(size, leaf_scale):
    ss = 3  # 가장자리를 부드럽게 하려고 3배로 그린 뒤 줄입니다
    big = size * ss
    img = _background(big).convert("RGBA")

    # 은은한 장식 원 두 개
    deco = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    dd = ImageDraw.Draw(deco)
    r1 = 140 / 512 * big
    dd.ellipse([90 / 512 * big - r1, 70 / 512 * big - r1, 90 / 512 * big + r1, 70 / 512 * big + r1], fill=(214, 245, 200, 36))
    r2 = 150 / 512 * big
    dd.ellipse([420 / 512 * big - r2, 440 / 512 * big - r2, 420 / 512 * big + r2, 440 / 512 * big + r2], fill=(244, 201, 93, 36))
    img = Image.alpha_composite(img, deco)

    k = leaf_scale / 512 * big  # 24x24 좌표 -> 픽셀

    def tf(p):
        return (big / 2 + k * (p[0] - 12), big / 2 + k * (p[1] - 12.5))

    outline = (
        _bezier((5, 19), (5, 11), (10, 5), (19, 5))
        + _bezier((19, 5), (19, 14), (14, 19), (5, 19))[1:]
    )
    vein = _bezier((5, 19), (7, 15), (10, 12), (14, 10))
    outline_px = [tf(p) for p in outline]
    vein_px = [tf(p) for p in vein]

    leaf = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    ld = ImageDraw.Draw(leaf)
    ld.polygon(outline_px, fill=CREAM + (36,))  # 잎 안쪽의 연한 채움
    img = Image.alpha_composite(img, leaf)

    stroke = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    sd = ImageDraw.Draw(stroke)
    r = 1.5 * k / 2
    # 곡선 위의 촘촘한 점마다 원을 찍어 선을 만듭니다 (끝과 꺾이는 곳이 자연스럽게 둥글어짐)
    for (x, y) in outline_px + vein_px:
        sd.ellipse([x - r, y - r, x + r, y + r], fill=CREAM + (255,))
    img = Image.alpha_composite(img, stroke)
    return img.convert("RGB").resize((size, size), Image.LANCZOS)


# 파일 이름 -> (크기, 잎사귀 크기). 마스커블은 가장자리가 잘려도 안전하도록 잎을 더 작게 그립니다.
ICONS = {
    "icon-512.png": (512, 15),
    "icon-192.png": (192, 15),
    "apple-touch-icon.png": (180, 15),
    "icon-maskable-512.png": (512, 11.5),
    "favicon-32.png": (32, 15),
}


@lru_cache(maxsize=None)
def icon_png(name):
    """아이콘 PNG 바이트. 모르는 이름이면 None."""
    spec = ICONS.get(name)
    if not spec:
        return None
    size, leaf = spec
    buf = io.BytesIO()
    _draw(size, leaf).save(buf, "PNG", optimize=True)
    return buf.getvalue()
