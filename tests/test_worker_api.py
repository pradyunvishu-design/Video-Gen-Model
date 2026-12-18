from datetime import date

from fastapi.testclient import TestClient

from pipeline import worker
from pipeline.job_store import JobStore
from pipeline.models import EpisodeProject
from pipeline.project_store import save_project


def _episode(tmp_path):
    episode_id = "episode_test"
    episode_dir = tmp_path / episode_id
    video = episode_dir / "preview.mp4"
    episode_dir.mkdir(parents=True)
    video.write_bytes(b"test-video")
    project = EpisodeProject(
        episode_id=episode_id,
        scheduled_date=date.today().isoformat(),
        artifacts={"video": str(video)},
    )
    save_project(project, episode_dir)
    return episode_id


def test_artifact_accepts_signed_link_without_exposing_bearer(monkeypatch, tmp_path):
    episode_id = _episode(tmp_path)
    monkeypatch.setattr(worker, "EPISODE_DATA_DIR", tmp_path)
    monkeypatch.setattr(worker, "WORKER_API_TOKEN", "x" * 32)
    monkeypatch.setattr(worker, "WORKER_PUBLIC_BASE_URL", "https://review.example")
    link = worker._signed_artifact_url(episode_id, "video")

    response = TestClient(worker.app).get(link)

    assert response.status_code == 200
    assert response.content == b"test-video"
    assert "x" * 32 not in link


def test_artifact_rejects_missing_authorization(monkeypatch, tmp_path):
    episode_id = _episode(tmp_path)
    monkeypatch.setattr(worker, "EPISODE_DATA_DIR", tmp_path)
    monkeypatch.setattr(worker, "WORKER_API_TOKEN", "x" * 32)

    response = TestClient(worker.app).get(f"/artifacts/{episode_id}/video")

    assert response.status_code == 401


def test_cooperative_cancel_stops_job_without_marking_error(monkeypatch, tmp_path):
    job_store = JobStore(tmp_path / "jobs.sqlite3")
    job_store.create("job_cancel", "cancel-key", "produce_episode", {"episode_id": "episode_test"})
    job_store.update("job_cancel", cancel_requested=1)
    monkeypatch.setattr(worker, "store", job_store)

    worker._run_job("job_cancel", "produce_episode", {"episode_id": "episode_test"})

    assert job_store.get("job_cancel")["status"] == "canceled"


def test_credit_approval_raises_episode_limit(monkeypatch, tmp_path):
    episode_id = _episode(tmp_path)
    monkeypatch.setattr(worker, "EPISODE_DATA_DIR", tmp_path)

    result = worker._approve_credits({"episode_id": episode_id, "new_limit": 20_000})

    assert result["credit_limit"] == 20_000
    assert result["status"] == "approved_for_production"


def test_unconfigured_worker_refuses_even_matching_header(monkeypatch):
    client = TestClient(worker.app)
    for value in ("", "short", "replace_with_a_random_secret", "change-me-before-use"):
        monkeypatch.setattr(worker, "WORKER_API_TOKEN", value)
        headers = {"Authorization": f"Bearer {value}"}
        assert client.get("/jobs/nonexistent", headers=headers).status_code == 503
        assert client.get("/artifacts/no/video", headers=headers).status_code == 503
    assert client.get("/health").status_code == 200


def test_project_relative_artifact_does_not_escape(monkeypatch, tmp_path):
    from pipeline.project_store import load_project

    episode_id = _episode(tmp_path)
    root = tmp_path / episode_id
    project = load_project(root)
    project.artifacts.update({"video": "preview.mp4", "other": "../outside.mp4"})
    save_project(project, root)
    (tmp_path / "outside.mp4").write_bytes(b"private")
    monkeypatch.setattr(worker, "EPISODE_DATA_DIR", tmp_path)
    monkeypatch.setattr(worker, "WORKER_API_TOKEN", "x" * 32)
    client = TestClient(worker.app)
    headers = {"Authorization": "Bearer " + "x" * 32}
    assert client.get(f"/artifacts/{episode_id}/video", headers=headers).content == b"test-video"
    assert client.get(f"/artifacts/{episode_id}/other", headers=headers).status_code == 404


def test_shared_starter_cannot_mask_worker_providers(tmp_path, monkeypatch):
    import runpy
    from pathlib import Path
    from pipeline import config
    from pipeline.starter import setup

    # Run the actual config module against a synthetic tree only.
    root = tmp_path / "isolated checkout"
    code = root / "pipeline" / "config.py"
    code.parent.mkdir(parents=True)
    import os
    monkeypatch.setattr(os, "environ", dict(os.environ))
    code.write_bytes(Path(config.__file__).read_bytes())
    (code.parent / "worker.py").touch()
    names = (*setup.PROVIDERS, "WORKER_API_TOKEN")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    values = {key: f"synthetic-worker-{i}" for i, key in enumerate(names)}
    (root / ".env.worker").write_text("".join(f"{k}={v}\n" for k, v in values.items()))
    assert setup.init_env(root)
    loaded = runpy.run_path(str(code))
    assert all(loaded[k] == v for k, v in values.items())
    assert (root / ".env.starter").is_file() and not (root / ".env").exists()


def test_legacy_dotenv_order_and_redacted_conflict(tmp_path, monkeypatch):
    import runpy
    import pytest
    from pathlib import Path
    from pipeline import config

    code = tmp_path / "pipeline" / "config.py"
    code.parent.mkdir()
    import os
    monkeypatch.setattr(os, "environ", dict(os.environ))
    code.write_bytes(Path(config.__file__).read_bytes())
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-process")
    for k in ["OPENROUTER_API_KEY", "MAGIC_HOUR_API_KEY", "WORKER_API_TOKEN"]:
        monkeypatch.delenv(k, raising=False)
    (tmp_path / ".env").write_text("GEMINI_API_KEY=synthetic-file\nOPENROUTER_API_KEY=\nMAGIC_HOUR_API_KEY=synthetic-first\n")
    (tmp_path / ".env.worker").write_text("OPENROUTER_API_KEY=synthetic-shadowed\nMAGIC_HOUR_API_KEY=synthetic-second\nWORKER_API_TOKEN=synthetic-worker-only\n")
    with pytest.warns(RuntimeWarning, match="OPENROUTER_API_KEY") as caught:
        result = runpy.run_path(str(code))
    assert "synthetic-" not in str([str(w.message) for w in caught])
    assert result["GEMINI_API_KEY"] == "synthetic-process"
    assert result["OPENROUTER_API_KEY"] == ""
    assert result["MAGIC_HOUR_API_KEY"] == "synthetic-first"
    assert result["WORKER_API_TOKEN"] == "synthetic-worker-only"


def test_auth_readiness_and_signed_link_rotation(monkeypatch, tmp_path):
    client = TestClient(worker.app)
    episode_id = _episode(tmp_path)
    monkeypatch.setattr(worker, "EPISODE_DATA_DIR", tmp_path)
    monkeypatch.setattr(worker, "WORKER_PUBLIC_BASE_URL", "https://testserver")
    old = "z" * 32
    monkeypatch.setattr(worker, "WORKER_API_TOKEN", old)
    link = worker._signed_artifact_url(episode_id, "video")
    for value in ("", "x" * 15, "replace-this-placeholder"):
        monkeypatch.setattr(worker, "WORKER_API_TOKEN", value)
        assert client.get("/health").status_code == 200
        assert client.get("/ready/auth").status_code == 503
        assert client.get(link).status_code == 503
    token = "a" * 32
    monkeypatch.setattr(worker, "WORKER_API_TOKEN", token)
    assert client.get(link).status_code == 401
    assert client.get("/ready/auth", headers={"Authorization": "Bearer " + old}).status_code == 401
    reply = client.get("/ready/auth", headers={"Authorization": "Bearer " + token})
    assert reply.json() == {"auth": "ready"}
    assert client.get(worker._signed_artifact_url(episode_id, "video")).content == b"test-video"


def test_nested_relative_artifact_anchored_to_episode(monkeypatch, tmp_path):
    from pipeline.project_store import load_project

    episode_id = _episode(tmp_path)
    root = tmp_path / episode_id
    project = load_project(root)
    project.artifacts.update({"video": "private cut/preview.mp4", "other": "private cut/../../outside.mp4"})
    for directory, contents in [(root, b"correct"), (tmp_path / "different cwd", b"wrong")]:
        (directory / "private cut").mkdir(parents=True)
        (directory / "private cut/preview.mp4").write_bytes(contents)
    (tmp_path / "outside.mp4").write_bytes(b"private")
    save_project(project, root)
    monkeypatch.chdir(tmp_path / "different cwd")
    monkeypatch.setattr(worker, "EPISODE_DATA_DIR", tmp_path)
    monkeypatch.setattr(worker, "WORKER_API_TOKEN", "x" * 32)
    client = TestClient(worker.app)
    headers = {"Authorization": "Bearer " + "x" * 32}
    assert client.get(f"/artifacts/{episode_id}/video", headers=headers).content == b"correct"
    assert client.get(f"/artifacts/{episode_id}/other", headers=headers).status_code == 404


def test_repo_relative_and_ambiguous_artifacts(monkeypatch, tmp_path):
    from pipeline.project_store import load_project

    repo = tmp_path / "cloned repo"
    data = repo / "data" / "episodes"
    eid = _episode(data)
    folder = data / eid
    other = tmp_path / "external"
    other.mkdir()
    target = "nested cut/scene.mp4"
    raw = f"data/episodes/{eid}/{target}"
    (folder / target).parent.mkdir()
    (folder / target).write_bytes(b"only")
    project = load_project(folder)
    project.artifacts.update({"clip": raw, "outside": str(other / "private.mp4")})
    (other / "private.mp4").write_bytes(b"must not be served")
    save_project(project, folder)
    monkeypatch.setattr(worker, "PROJECT_ROOT", repo, raising=False)
    monkeypatch.setattr(worker, "EPISODE_DATA_DIR", data)
    monkeypatch.setattr(worker, "WORKER_API_TOKEN", "y" * 32)
    monkeypatch.setattr(worker, "WORKER_PUBLIC_BASE_URL", "https://testserver")
    client = TestClient(worker.app)
    url = worker._signed_artifact_url(eid, "clip")
    for cwd in (other, repo, folder):
        monkeypatch.chdir(cwd)
        assert client.get(url).content == b"only"
        assert client.get(worker._signed_artifact_url(eid, "outside")).status_code == 404
    # Both interpretations point to different files, each inside this episode.
    (folder / raw).parent.mkdir(parents=True)
    (folder / raw).write_bytes(b"wrong")
    assert client.get(url).status_code == 404
