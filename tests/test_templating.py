"""/api/meta's commit detection — real Docker rehearsal (2026-12-07) found it
returns {"commit": null} inside a container, because the image has no .git
(docker/Dockerfile doesn't copy it) and _git_commit()'s `git rev-parse`
subprocess silently fails. Fixed by baking the commit in at build time via a
GIT_COMMIT build-arg -> ENV (docker/Dockerfile, docker-compose.dev.yml),
with templating.py preferring that env var and falling back to the
subprocess for local dev (where GIT_COMMIT isn't set)."""

from app.api.templating import _git_commit


def test_git_commit_prefers_baked_in_env_var(monkeypatch):
    monkeypatch.setenv("GIT_COMMIT", "abc1234")
    assert _git_commit() == "abc1234"


def test_git_commit_falls_back_to_subprocess_when_env_var_is_the_dockerfile_default(monkeypatch):
    # docker/Dockerfile's ARG GIT_COMMIT=unknown is the value when no
    # --build-arg is passed — must not be treated as a real commit.
    monkeypatch.setenv("GIT_COMMIT", "unknown")
    result = _git_commit()
    assert result != "unknown"


def test_git_commit_falls_back_to_subprocess_when_env_var_absent(monkeypatch):
    monkeypatch.delenv("GIT_COMMIT", raising=False)
    result = _git_commit()
    # Real local dev checkout — git is on PATH and .git exists, so this
    # should resolve to a real short hash, not silently return None.
    assert result is not None and len(result) >= 7
