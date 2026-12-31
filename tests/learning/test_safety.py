import json

import pytest

from teach_me import config
from teach_me.safety import inside, is_sensitive, norm, redact, repo_id, resolve_in_repo


def test_norm_unifies_windows_spellings():
    assert norm("D:\\code\\X\\") == norm("d:/code/x")


def test_repo_id_is_stable_across_spellings_and_distinct_across_repos():
    assert repo_id("D:\\a\\My Repo") == repo_id("d:/a/my repo/")
    assert repo_id("D:/a/x") != repo_id("D:/b/x")
    assert repo_id("D:/a/My Repo").startswith("my-repo-")


def test_repo_id_works_for_chinese_names():
    rid = repo_id("D:/a/测试")
    assert rid.isascii() and "/" not in rid


def test_inside():
    assert inside("D:/a/repo/x/f.py", "D:/a/repo")
    assert inside("D:/a/repo", "D:/a/repo")
    assert not inside("D:/a/repo2/f.py", "D:/a/repo")


@pytest.mark.parametrize("n", [".env", ".env.prod", "aws_credentials.json", "k.pem", "id_rsa", "id_ed25519.pub", "server.key"])
def test_sensitive(n):
    assert is_sensitive(f"D:/r/{n}")


@pytest.mark.parametrize("n", ["environment.py", "app.py", "keyboard.js", "README.md", "id_map.py"])
def test_not_sensitive(n):
    assert not is_sensitive(f"D:/r/{n}")


def test_resolve_in_repo(tmp_path):
    (tmp_path / "a.py").write_text("x")
    assert resolve_in_repo(tmp_path, "a.py").name == "a.py"
    for bad in ("../x.py", ".env", "C:/Windows/win.ini"):
        with pytest.raises(PermissionError):
            resolve_in_repo(tmp_path, bad)


@pytest.mark.parametrize("s", [
    "sk-ant-api03-" + "a" * 40, "ghp_" + "b" * 36, "API_KEY=abcd1234efgh",
    "password: hunter2hunter2", '"secret_key": "abcdefgh12345678"', "Authorization: Bearer abc.def.ghijklmnop",
    "-----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY-----"])
def test_redacts(s):
    out = redact(s)
    assert "[已隐藏]" in out
    for piece in ("a" * 40, "b" * 36, "abcd1234efgh", "hunter2hunter2", "abcdefgh12345678", "ghijklmnop", "MIIabc"):
        assert piece not in out


@pytest.mark.parametrize("s", ["token_count = len(tokens)", "password = get_password(user)", "def reset_password(user):"])
def test_redact_leaves_code(s):
    assert redact(s) == s


def test_config_defaults_and_override(tmp_path):
    cfg = config.load(tmp_path / "none.json")
    assert (cfg.port, cfg.tutor_model, cfg.digest_model, cfg.digest_daily_cap) == (8765, "sonnet", "sonnet", 40)
    f = tmp_path / "c.json"
    f.write_text(json.dumps({"tutor_model": "opus", "unknown": 1}), encoding="utf-8")
    assert config.load(f).tutor_model == "opus"


@pytest.mark.parametrize("s", ["postgres://admin:Sup3rPw@host/db", "SMTP_PASS=corr3cthorse", "PRIVATE_KEY=0xabc123def456"])
def test_redacts_more_shapes(s):
    assert not any(x in redact(s) for x in ("Sup3rPw", "corr3cthorse", "abc123def456"))


def test_redact_is_fast_on_long_base64():
    import time
    t = time.process_time()
    redact("iVBORw0KGgo" + "aB3_-xY9" * 25_000)
    assert time.process_time() - t < 1


@pytest.mark.parametrize("n", ["secrets.toml", ".npmrc", ".netrc", "cert.pfx"])
def test_more_sensitive_names(n):
    assert is_sensitive(n)
