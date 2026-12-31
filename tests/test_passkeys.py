import json

import pytest

from soft_passkey import SoftPasskey
from workbench.auth import Auth
from workbench.passkeys import PasskeyError, Passkeys

SITE = "pc.example.ts.net"


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def auth(tmp_path, clock):
    a = Auth(tmp_path, now=clock)
    a.set_passcode("correct horse")
    return a


@pytest.fixture
def door(auth, clock):
    return Passkeys(auth, SITE, now=clock)


@pytest.fixture
def phone(door):
    p = SoftPasskey(SITE)
    door.add(p.create(door.setup_options()))
    return p


def test_a_saved_passkey_unlocks(auth, door, phone):
    assert auth.check(door.unlock(phone.get(door.unlock_options())))


def test_it_still_works_after_a_restart(tmp_path, clock, phone):
    door = Passkeys(Auth(tmp_path, now=clock), SITE, now=clock)
    assert door.unlock(phone.get(door.unlock_options()))


def test_the_phone_is_asked_to_check_the_person(door, phone):
    assert door.setup_options()["authenticatorSelection"]["userVerification"] == "required"
    assert door.unlock_options()["userVerification"] == "required"


def test_nothing_is_offered_before_setup(door):
    assert door.unlock_options() is None


def test_the_same_phone_is_not_set_up_twice(door, phone):
    assert [c["id"] for c in door.setup_options()["excludeCredentials"]] == [c["id"] for c in door.unlock_options()["allowCredentials"]]


def test_an_answer_works_only_once(door, phone):
    answer = phone.get(door.unlock_options())
    door.unlock(answer)
    with pytest.raises(PasskeyError):
        door.unlock(answer)


def test_a_late_answer_is_refused(door, phone, clock):
    answer = phone.get(door.unlock_options())
    clock.t += 301
    with pytest.raises(PasskeyError):
        door.unlock(answer)


@pytest.mark.parametrize("change", [
    {"origin": "https://evil.example"}, {"origin": f"http://{SITE}"}, {"origin": f"https://{SITE}:8443"},
    {"site": "evil.example"}, {"flags": 1},  # 1: a tap, but no Face ID or phone passcode
])
def test_wrong_site_or_unchecked_person_is_refused(door, phone, change):
    vars(phone).update(change)
    with pytest.raises(PasskeyError):
        door.unlock(phone.get(door.unlock_options()))


def test_setup_without_face_id_is_refused(auth, door):
    with pytest.raises(PasskeyError):
        door.add(SoftPasskey(SITE, verified=False).create(door.setup_options()))
    assert not auth.passkeys()


def test_a_stranger_is_refused(door, phone):
    with pytest.raises(PasskeyError):
        door.unlock(SoftPasskey(SITE).get(door.unlock_options()))


def test_a_stranger_using_a_known_id_is_refused(door, phone):
    stranger = SoftPasskey(SITE)
    stranger.id = phone.id
    with pytest.raises(PasskeyError):
        door.unlock(stranger.get(door.unlock_options()))


def test_an_unlock_question_cannot_be_used_to_add_a_passkey(auth, door, phone):
    with pytest.raises(PasskeyError):
        door.add(SoftPasskey(SITE).create(door.unlock_options()))
    assert len(auth.passkeys()) == 1


@pytest.mark.parametrize("junk", [{}, {"response": []}, {"response": {"clientDataJSON": 5}}, {"response": {"clientDataJSON": "!!"}},
                                  {"response": {"clientDataJSON": "bnVsbA"}}, {"id": [], "response": {"clientDataJSON": "e30"}}])
def test_junk_is_refused(door, phone, junk):
    for act in (door.unlock, door.add):
        with pytest.raises(PasskeyError):
            act(junk)


def test_junk_around_a_real_question_is_refused(door, phone):
    for broken in ({"id": 7}, {"response": None}, {"rawId": None}):
        with pytest.raises(PasskeyError):
            door.unlock({**phone.get(door.unlock_options()), **broken})
    answer = phone.get(door.unlock_options())
    answer["response"] = {"clientDataJSON": answer["response"]["clientDataJSON"]}
    with pytest.raises(PasskeyError):
        door.unlock(answer)


def test_open_questions_do_not_pile_up(door, phone):
    for _ in range(500):
        door.unlock_options()
    assert len(door._asked) <= 100


def test_a_new_passcode_removes_passkeys(auth, door, phone):
    answer = phone.get(door.unlock_options())
    auth.set_passcode("another one")
    assert door.unlock_options() is None
    with pytest.raises(PasskeyError):
        door.unlock(answer)


def test_wrong_passcodes_do_not_block_face_id(auth, door, phone):
    for _ in range(5):
        auth.login("nope", "1.1.1.1")
    assert door.unlock(phone.get(door.unlock_options()))


def test_a_file_from_before_passkeys_still_works(tmp_path, auth, clock):
    token = auth.login("correct horse", "1.1.1.1")
    path = tmp_path / "auth.json"
    old = json.loads(path.read_text(encoding="utf-8"))
    del old["passkeys"]
    path.write_text(json.dumps(old), encoding="utf-8")
    again = Auth(tmp_path, now=clock)
    door = Passkeys(again, SITE, now=clock)
    assert again.check(token) and door.unlock_options() is None
    door.add(SoftPasskey(SITE).create(door.setup_options()))
    assert len(again.passkeys()) == 1
