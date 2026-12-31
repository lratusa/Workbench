import pytest

from workbench.auth import Auth, Locked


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


def test_right_passcode_gives_a_working_token(auth):
    assert auth.check(auth.login("correct horse", "1.1.1.1"))


def test_wrong_passcode_gives_nothing(auth):
    assert auth.login("nope", "1.1.1.1") is None


def test_no_passcode_set_means_nobody_gets_in(tmp_path):
    assert Auth(tmp_path / "new").login("", "1.1.1.1") is None


@pytest.mark.parametrize("token", [None, "", "made-up"])
def test_unknown_tokens_are_refused(auth, token):
    assert not auth.check(token)


def test_five_misses_lock_that_device_even_for_the_right_passcode(auth):
    for _ in range(5):
        auth.login("nope", "1.1.1.1")
    with pytest.raises(Locked):
        auth.login("correct horse", "1.1.1.1")


def test_lock_is_per_device_and_expires(auth, clock):
    for _ in range(5):
        auth.login("nope", "1.1.1.1")
    assert auth.login("correct horse", "2.2.2.2")
    clock.t += 16 * 60
    assert auth.login("correct horse", "1.1.1.1")


def test_tokens_survive_restart_but_expire(auth, clock, tmp_path):
    token = auth.login("correct horse", "1.1.1.1")
    assert Auth(tmp_path, now=clock).check(token)
    clock.t += 91 * 86400
    assert not auth.check(token)


def test_logout_ends_the_token(auth):
    token = auth.login("correct horse", "1.1.1.1")
    auth.logout(token)
    assert not auth.check(token)


def test_changing_passcode_signs_everyone_out(auth):
    token = auth.login("correct horse", "1.1.1.1")
    auth.set_passcode("another one")
    assert not auth.check(token)


def test_neither_passcode_nor_token_is_stored_readably(auth, tmp_path):
    token = auth.login("correct horse", "1.1.1.1")
    saved = "".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("*.json"))
    assert "correct horse" not in saved and token not in saved
