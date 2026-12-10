"""
앱 아이콘(PNG)을 만들어서 내려주는 모듈.

로고 캐릭터(얼굴 사진)와 "느루" 글씨 모양을 코드 안에 넣어두고, 초록 그라데이션 배경 위에
노란 테두리 원 + 노란 라벨로 합성합니다. (서버에 한글 글꼴이 없어도 되도록 글씨는 모양으로 저장해 둠)
한 번 합성한 결과는 메모리에 저장해 재사용합니다.
색상/크기를 바꾸고 싶으면 아래 값만 고치면 됩니다.
"""
import base64
import io
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

GOLD = (244, 201, 93)
INK = (10, 70, 52)  # 라벨 글씨 색
STOPS = [(0.0, (18, 184, 134)), (0.45, (11, 110, 82)), (1.0, (6, 60, 48))]  # 배경 그라데이션

# 로고 캐릭터 (300x300 WebP)
FACE_B64 = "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"
# "느루" 글씨 모양 (220x80 흑백 PNG: 흰색 부분이 글씨)
TEXT_B64 = "iVBORw0KGgoAAAANSUhEUgAAANwAAABQCAAAAABXQ0T+AAADJElEQVR42u1bMWtUQRCe2d1L7iQmESV9wEJsrFIFBNuAoGBpYWuhlZUo6i8QrMTC2trGLkgqK41YXBFS2AWNRkNy5JK3MxY5ziO5y76dd++93WOnC+y92W9nZ+ab2QlAkiRJkoxJsCa9yksxcbJUKJZbmvFZ/W0bY7Jdm33kFmiJEiPb24AuJskH9olU3rVWZ7JdCsHZwgFFQW5wrLBCcMjXF+hYIenNLzhRsUzBp//+8FZ0QJ/Z5va4jG9W6nN71h6ry0wnXCMIwSndO0vWSua0mSugoK4LXGGZN+FarrC8W7RnhkCkSyvRgnvqXHFlhTFScMbhcdpeiPdaujnHbqzgkF9es45oeL44qa8L3PLSBEfLPgsYfQAqWnB9FlAuTZxgmWhwpv4tsKs4tMzRgkPj3ONUpOAYv7/XZ1uG9AZwlOBIf32YZ1mk13K6qd1el0UKrnsQbrRErblAO1zB1eeuDhPj/quuoA1VHFzX2mIt78vPcnQl3nRrsBzC4g2ny0B764xzd+Y5YPzJFdKaVc582uH3Thyigo8+HyD+MSspgIpfSzd9sPooVvqFWFo7PBHnAPMc+cRYRhsVuBntVavOYYXgiCi/OjqVBxgeLXh8gLHbkVBnIbiWUj5+3Tj5UI1rkvdtrgZcezbLj47M9sC+hOmYY3jwn5oWkw3qhB1QTHb/8aEWFn5byx0/9mwqGfEY2NLcgvhkNFZkOfHdyjiT6SR1GHyeQ0SU/jDRr8QtSxLmETUSOhya/VuzlYPT2JCFYg2N0sEVOA0iAOjsDHu7Qm41+38c7Q1LZ4y/OHSG0mwNe8fX9sWDXoqwevWOomHgaJfLNATy1N1zwhRHjbV1RXAwoks5QK0Od2oKKK3XDbGuJ+uKRlwVk+nBjDain1Z2VcC/LwrHQ3pTYgzuUMjM9aQCbaSzL0alJJ7AJXD+Pmet0Ods9dPCvuBwXjo+omE6dHBHH+akltObwCGDY+jcLqLNBu5zqsz3oLrBEUBKBWk8aliFzuO7vcGA61foZnx7Cgbc/p9+sfoXIv/nwNOF4mCbAZLEYzkcR68+SZIkScqSf0+Pq8HKo4jdAAAAAElFTkSuQmCC"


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


def _circle_mask(n, aa=4):
    m = Image.new("L", (n * aa, n * aa), 0)
    ImageDraw.Draw(m).ellipse([0, 0, n * aa - 1, n * aa - 1], fill=255)
    return m.resize((n, n), Image.LANCZOS)


def _master(scale):
    """512x512 원본. scale < 1 이면 안쪽 그림을 줄여서(마스커블용) 가장자리를 넉넉하게 둡니다."""
    S = 512
    img = _background(S)
    layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 캐릭터 원 + 노란 테두리
    dia, ring = 380, 8
    face = Image.open(io.BytesIO(base64.b64decode(FACE_B64))).convert("RGB").resize((dia, dia), Image.LANCZOS)
    rd = dia + 2 * ring
    cx, cy = 256, 222
    layer.paste(Image.new("RGBA", (rd, rd), GOLD + (255,)), (cx - rd // 2, cy - rd // 2), _circle_mask(rd))
    layer.paste(face.convert("RGBA"), (cx - dia // 2, cy - dia // 2), _circle_mask(dia))

    # 노란 라벨(알약) "느루" - 그림자 포함
    pw, ph = 220, 80
    px0, py0 = 146, 376
    shadow = Image.new("L", (S, S), 0)
    ImageDraw.Draw(shadow).rounded_rectangle([px0, py0 + 6, px0 + pw, py0 + ph + 6], radius=40, fill=120)
    shadow = shadow.filter(ImageFilter.GaussianBlur(8))
    black = Image.new("RGBA", (S, S), (0, 0, 0, 255))
    black.putalpha(shadow)
    layer = Image.alpha_composite(layer, black)
    pill = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    ImageDraw.Draw(pill).rounded_rectangle([0, 0, pw - 1, ph - 1], radius=40, fill=GOLD + (255,))
    text = Image.open(io.BytesIO(base64.b64decode(TEXT_B64))).convert("L")
    pill.paste(Image.new("RGBA", (pw, ph), INK + (255,)), (0, 0), text)
    layer.alpha_composite(pill, (px0, py0))

    if scale != 1:
        n = int(S * scale)
        layer = layer.resize((n, n), Image.LANCZOS)
        full = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        full.alpha_composite(layer, ((S - n) // 2, (S - n) // 2))
        layer = full
    return Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")


# 파일 이름 -> (크기, 그림 크기 비율). 마스커블은 가장자리가 잘려도 안전하도록 그림을 줄여서 그립니다.
ICONS = {
    "icon-512.png": (512, 1.0),
    "icon-192.png": (192, 1.0),
    "apple-touch-icon.png": (180, 1.0),
    "icon-maskable-512.png": (512, 0.8),
    "favicon-32.png": (32, 1.0),
}


@lru_cache(maxsize=None)
def _master_cached(scale):
    return _master(scale)


@lru_cache(maxsize=None)
def icon_png(name):
    """아이콘 PNG 바이트. 모르는 이름이면 None."""
    spec = ICONS.get(name)
    if not spec:
        return None
    size, scale = spec
    img = _master_cached(scale)
    if size != 512:
        img = img.resize((size, size), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
