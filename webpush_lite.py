"""
웹 푸시(Web Push) 전송 - 외부 패키지 없이 "cryptography"만으로 구현한 최소 버전.

표준 문서
- RFC 8030  (Web Push 프로토콜: 푸시 서버로 POST)
- RFC 8291  (메시지 암호화, aes128gcm)
- RFC 8292  (VAPID: 보내는 서버 식별용 JWT)

아이폰(Safari 홈 화면 웹앱), 갤럭시(크롬/삼성 인터넷) 모두 같은 표준을 쓰기 때문에
이 코드 하나로 두 곳에 모두 보낼 수 있습니다. 별도 유료 계정은 필요 없습니다.
"""
import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class PushGone(Exception):
    """구독이 만료/삭제됨(404, 410) - 서버 DB에서 지워야 합니다."""


class PushError(Exception):
    """그 밖의 전송 실패."""


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    text = text.strip()
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# ---------------------------------------------------------------------------
# VAPID 키 (서버 한 쌍, 처음 한 번 만들어서 DB에 저장)
# ---------------------------------------------------------------------------
def generate_vapid_keys():
    """(공개키 b64url, 개인키 b64url) - 공개키는 65바이트 비압축 점, 개인키는 32바이트 값."""
    key = ec.generate_private_key(ec.SECP256R1())
    priv = key.private_numbers().private_value.to_bytes(32, "big")
    pub = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return b64u_encode(pub), b64u_encode(priv)


def _load_private(priv_b64u: str):
    return ec.derive_private_key(int.from_bytes(b64u_decode(priv_b64u), "big"), ec.SECP256R1())


def _vapid_authorization(endpoint, pub_b64u, priv_b64u, subject, now=None):
    parsed = urllib.parse.urlparse(endpoint)
    audience = f"{parsed.scheme}://{parsed.netloc}"
    now = int(now if now is not None else time.time())
    header = {"typ": "JWT", "alg": "ES256"}
    claims = {"aud": audience, "exp": now + 12 * 3600, "sub": subject}
    signing_input = (
        b64u_encode(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + b64u_encode(json.dumps(claims, separators=(",", ":")).encode())
    )
    der = _load_private(priv_b64u).sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    jwt = signing_input + "." + b64u_encode(sig)
    return f"vapid t={jwt}, k={pub_b64u}"


# ---------------------------------------------------------------------------
# 메시지 암호화 (RFC 8291, aes128gcm)
# ---------------------------------------------------------------------------
def encrypt_payload(plaintext: bytes, ua_public: bytes, auth_secret: bytes,
                    as_private=None, salt=None) -> bytes:
    """구독자 공개키(p256dh)와 auth 값으로 payload를 암호화한 본문(body)을 만듭니다.

    as_private / salt 는 테스트(표준 문서의 예시 값 검증)용으로만 지정하고,
    실제 전송에서는 매번 새로 랜덤 생성합니다.
    """
    if as_private is None:
        as_private = ec.generate_private_key(ec.SECP256R1())
    if salt is None:
        salt = os.urandom(16)
    as_public = as_private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    ecdh_secret = as_private.exchange(ec.ECDH(), ua_key)

    key_info = b"WebPush: info\x00" + ua_public + as_public
    ikm = HKDF(algorithm=hashes.SHA256(), length=32, salt=auth_secret, info=key_info).derive(ecdh_secret)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt,
               info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt,
                 info=b"Content-Encoding: nonce\x00").derive(ikm)

    record = plaintext + b"\x02"  # 마지막(유일한) 레코드 표시
    ciphertext = AESGCM(cek).encrypt(nonce, record, None)
    header = salt + (4096).to_bytes(4, "big") + bytes([len(as_public)]) + as_public
    return header + ciphertext


def decrypt_payload(body: bytes, ua_private, auth_secret: bytes) -> bytes:
    """테스트용: 받는 쪽(브라우저)이 하는 복호화를 그대로 재현합니다."""
    salt = body[:16]
    idlen = body[20]
    as_public = body[21:21 + idlen]
    ciphertext = body[21 + idlen:]
    ua_public = ua_private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    as_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
    ecdh_secret = ua_private.exchange(ec.ECDH(), as_key)
    key_info = b"WebPush: info\x00" + ua_public + as_public
    ikm = HKDF(algorithm=hashes.SHA256(), length=32, salt=auth_secret, info=key_info).derive(ecdh_secret)
    cek = HKDF(algorithm=hashes.SHA256(), length=16, salt=salt,
               info=b"Content-Encoding: aes128gcm\x00").derive(ikm)
    nonce = HKDF(algorithm=hashes.SHA256(), length=12, salt=salt,
                 info=b"Content-Encoding: nonce\x00").derive(ikm)
    record = AESGCM(cek).decrypt(nonce, ciphertext, None)
    return record.rstrip(b"\x00")[:-1] if record.endswith(b"\x02") else record


# ---------------------------------------------------------------------------
# 전송
# ---------------------------------------------------------------------------
def send_push(subscription, payload: dict, vapid_public: str, vapid_private: str,
              subject: str, ttl: int = 86400, urgency: str = "normal", timeout: int = 10) -> int:
    """구독 1건에 알림을 보냅니다. 성공하면 HTTP 상태코드를 돌려줍니다.

    subscription: {"endpoint": ..., "p256dh": b64url, "auth": b64url}
    구독이 만료된 경우 PushGone, 그 외 실패는 PushError 를 발생시킵니다.
    """
    body = encrypt_payload(
        json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        b64u_decode(subscription["p256dh"]),
        b64u_decode(subscription["auth"]),
    )
    headers = {
        "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream",
        "TTL": str(ttl),
        "Urgency": urgency,
        "Authorization": _vapid_authorization(
            subscription["endpoint"], vapid_public, vapid_private, subject
        ),
    }
    req = urllib.request.Request(subscription["endpoint"], data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        if e.code in (404, 410):
            raise PushGone(f"구독 만료({e.code})") from e
        raise PushError(f"푸시 서버 응답 {e.code}") from e
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise PushError(f"푸시 서버 연결 실패: {e}") from e
