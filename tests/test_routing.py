import json

import pytest

from workbench import router
from workbench.catalog import GENERAL, list_projects


def names(root):
    return [p.name for p in list_projects(root)]


def test_catalog_describes_projects_from_their_docs(settings):
    alpha = next(p for p in list_projects(settings.root) if p.name == "Alpha")
    assert "Alpha fish counter" in alpha.about


def test_catalog_offers_the_root_for_work_across_projects(settings):
    general = next(p for p in list_projects(settings.root) if p.name == GENERAL)
    assert general.path == settings.root


def test_catalog_hides_secrets_backups_and_files(settings):
    for hidden in ("secrets", ".git", "_wt_backup_1", "Alpha_backup", "Alpha_gitbak_2026"):
        (settings.root / hidden).mkdir()
    (settings.root / "notes.txt").write_text("x")
    assert sorted(names(settings.root)) == sorted([GENERAL, "Alpha", "Beta"])


def answer(**over):
    data = {"project": "Alpha", "agent": "codex", "prompt": "Count fish", "title": "Count", "confidence": 0.9, "reason": "r"}
    return json.dumps({"is_error": False, "structured_output": {**data, **over}})


def test_route_returns_the_choice(settings):
    route = router.route("count the fish", list_projects(settings.root), run=lambda prompt: answer())
    assert (route.project, route.agent, route.prompt, route.sure) == ("Alpha", "codex", "Count fish", True)


def test_router_sees_the_message_and_the_projects(settings):
    seen = []
    router.route("count the fish", list_projects(settings.root), run=lambda p: seen.append(p) or answer())
    assert "count the fish" in seen[0] and "Alpha fish counter" in seen[0]


def test_low_confidence_is_not_sure(settings):
    assert not router.route("x", list_projects(settings.root), run=lambda p: answer(confidence=0.3)).sure


@pytest.mark.parametrize("bad", [answer(project="Nope"), answer(project="../x"), answer(agent="rm"),
                                 "not json", json.dumps({"is_error": True, "result": "limit reached"})])
def test_unusable_answers_raise(settings, bad):
    with pytest.raises(router.RoutingError):
        router.route("x", list_projects(settings.root), run=lambda p: bad)


def test_error_explains_why(settings):
    with pytest.raises(router.RoutingError, match="limit reached"):
        router.route("x", list_projects(settings.root), run=lambda p: json.dumps({"is_error": True, "result": "limit reached"}))


def test_event_list_output_is_accepted(settings):
    out = json.dumps([{"type": "system"}, json.loads(answer())])
    assert router.route("x", list_projects(settings.root), run=lambda p: out).project == "Alpha"
