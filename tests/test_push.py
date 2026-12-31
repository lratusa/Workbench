import json

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from workbench.errors import JobError
from workbench.push import Push, _derive, _point, b64, encrypt, unb64, words_for

APPLE = "https://web.push.apple.com/QabcDEF"


class Phone:
    def __init__(self, endpoint=APPLE):
        self.key, self.auth = ec.generate_private_key(ec.SECP256R1()), b"0123456789abcdef"
        self.point = _point(self.key.public_key())
        self.subscription = {"endpoint": endpoint, "keys": {"p256dh": b64(self.point), "auth": b64(self.auth)}}

    def read(self, body):
        salt, theirs, sealed = body[:16], body[21:86], body[86:]
        shared = self.key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), theirs))
        secret = _derive(shared, self.auth, b"WebPush: info\0" + self.point + theirs, 32)
        plain = AESGCM(_derive(secret, salt, b"Content-Encoding: aes128gcm\0", 16)).decrypt(
            _derive(secret, salt, b"Content-Encoding: nonce\0", 12), sealed, None)
        return json.loads(plain.rstrip(b"\x02"))


@pytest.fixture
def sent():
    return []


@pytest.fixture
def push(tmp_path, sent):
    answers = []

    def post(url, content, headers, timeout):
        sent.append((url, content, headers))
        answer = answers.pop(0) if answers else 201
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, text="{}")

    made = Push(tmp_path, post=post, pauses=(0, 0, 0))
    made.answers = answers
    return made


def job(**kw):
    return {"id": "abc123", "title": "Fish", "state": "done", "error": None, "turns": [{"answer": "**42** fish\n\n| a | b |\n|---|---|"}], **kw}


def test_encryption_matches_the_example_in_rfc_8291():
    mine = ec.derive_private_key(int.from_bytes(unb64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
    phone = unb64("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4")
    body = encrypt(b"When I grow up, I want to be a watermelon", phone, unb64("BTBZMqHH6r4Tts7J_aSIgg"), mine, unb64("DGv6ra1nlYgDCS1FRnbzlw"))
    assert b64(body) == ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95b"
                         "Qpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")


def test_the_phone_can_read_the_news_and_nobody_else(push, sent):
    phone = Phone()
    push.add(phone.subscription)
    push.tell(job(), 2)
    [(url, body, headers)] = sent
    assert url == APPLE and b"Fish" not in body
    assert phone.read(body) == {"title": "手机工作台", "body": "任务状态已更新，请解锁查看。", "tag": "abc123", "url": "#/job/abc123", "unread": 2}
    assert headers["Urgency"] == "high" and headers["Topic"] == "abc123"


def test_the_signature_is_valid_and_names_the_push_service(push, sent):
    push.add(Phone().subscription)
    push.tell(job(), 1)
    token, key = sent[0][2]["Authorization"].removeprefix("vapid t=").split(", k=")
    head, claims, sig = token.split(".")
    raw = unb64(sig)
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(key))
    public.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                  f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    assert json.loads(unb64(claims))["aud"] == "https://web.push.apple.com" and key == push.key()


@pytest.mark.parametrize("endpoint", ["http://web.push.apple.com/x", "https://127.0.0.1:8790/api/jobs", "https://evil.com/x",
                                      "https://evilpush.apple.com.evil.com/x", "https://notpush.apple.com.cn/x", "https://a@push.apple.com/x",
                                      "https://web.push.apple.com:8443/x", "file:///c:/x", "", None])
def test_only_real_push_services_are_contacted(push, sent, endpoint):
    with pytest.raises(JobError):
        push.add({**Phone().subscription, "endpoint": endpoint})
    push.tell(job(), 1)
    assert sent == []


@pytest.mark.parametrize("keys", [{}, {"p256dh": "AAAA", "auth": "AAAA"}, None, {"p256dh": 5, "auth": 6}])
def test_nonsense_keys_are_refused(push, keys):
    with pytest.raises(JobError):
        push.add({"endpoint": APPLE, "keys": keys})


def test_a_phone_that_is_gone_is_forgotten(push, sent):
    push.add(Phone().subscription)
    push.answers.append(410)
    push.tell(job(), 1)
    push.tell(job(), 1)
    assert len(sent) == 1


def test_short_trouble_is_tried_again_and_refusals_are_not(push, sent):
    push.add(Phone().subscription)
    push.answers += [httpx.ConnectTimeout("slow"), 503, 201]
    push.tell(job(), 1)
    assert len(sent) == 3
    push.answers += [403]
    push.tell(job(), 1)
    assert len(sent) == 4


def test_turning_on_twice_sends_once_and_everything_survives_a_restart(push, sent, tmp_path):
    phone = Phone()
    push.add(phone.subscription)
    push.add(phone.subscription)
    push.tell(job(), 1)
    assert len(sent) == 1
    again = Push(tmp_path, post=push._post)
    assert again.key() == push.key()
    again.tell(job(), 1)
    assert len(sent) == 2
    again.remove(APPLE)
    again.tell(job(), 1)
    assert len(sent) == 2


def test_the_test_message_reports_problems(push):
    with pytest.raises(JobError, match="aren't on"):
        push.test(APPLE)
    push.add(Phone().subscription)
    push.test(APPLE)
    push.answers.append(403)
    with pytest.raises(JobError, match="refused"):
        push.test(APPLE)


@pytest.mark.parametrize("news,title,body", [
    (job(state="failed", error="No credit"), "Didn't work: Fish", "No credit"),
    (job(state="needs_choice", turns=[]), "Which project? Fish", "Tap to choose."),
    (job(turns=[{"answer": ""}]), "Done: Fish", "")])
def test_wording(news, title, body):
    assert words_for(news) == (title, body)


def test_long_answers_fit_in_a_push_message(push, sent):
    push.add(Phone().subscription)
    push.tell(job(title="题" * 60, turns=[{"answer": "长" * 5000}]), 1)
    assert len(sent[0][1]) < 4096
