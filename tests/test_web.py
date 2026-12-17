import json
import os
import re
import sys

import pytest

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from cmm.web import config_store  # noqa: E402
from cmm.web.server import create_app  # noqa: E402

ENV_PATTERN = re.compile(r"(_API_KEY|_BASE_URL)$|^(PLANNER_MODEL|JUDGE_MODEL|PREFILTER_MODEL|EMBEDDING_MODEL|SCRIPTMATE_|PEXELS|PIXABAY|COVERR)")
JOB_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in list(os.environ):
        if ENV_PATTERN.search(name):
            monkeypatch.delenv(name, raising=False)


def form(**overrides):
    values = {
        "planner": {"preset": "deepseek", "api_key": "sk-planner-secret-1234"},
        "judge": {"same_as_planner": True, "vision": False},
        "embedding": {"enabled": True, "preset": "dashscope", "api_key": "sk-embed-secret-5678"},
        "scoring": {"mode": "auto", "independent": None, "video_frames": True},
        "sources": {"enabled": ["nasa", "openverse"], "keys": {"pexels": {"api_key": "pexels-secret-0000"}}},
        "library": {"root": ""},
    }
    values.update(overrides)
    return values


def test_dump_toml_round_trips_nested_values():
    data = {
        "title": 'quote " and \\ backslash',
        "flag": True,
        "count": 3,
        "ratio": 0.5,
        "names": ["a", "中文"],
        "section": {"key": "value", "inner": {"x": 1}},
        "empty": {},
    }
    assert tomllib.loads(config_store.dump_toml(data)) == data


def test_apply_form_writes_config_and_never_echoes_keys(tmp_path):
    path = tmp_path / "config.toml"
    config_store.apply_form(path, form())
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    assert raw["planner_model"]["api_key"] == "sk-planner-secret-1234"
    assert raw["judge_model"]["api_key"] == "sk-planner-secret-1234"
    assert raw["embedding_model"]["model"] == "text-embedding-v4"
    assert raw["sources"]["enabled"] == ["nasa", "openverse"]
    if os.name != "nt":
        assert oct(path.stat().st_mode & 0o777) == "0o600"

    view = json.dumps(config_store.settings_view(path))
    for secret in ("sk-planner-secret-1234", "sk-embed-secret-5678", "pexels-secret-0000"):
        assert secret not in view
    assert config_store.settings_view(path)["planner"]["key"] == {"configured": True, "hint": "sk-…1234"}


def test_blank_key_keeps_stored_value_and_clear_key_removes_it(tmp_path):
    path = tmp_path / "config.toml"
    config_store.apply_form(path, form())
    config_store.apply_form(path, form(planner={"preset": "deepseek", "api_key": ""}))
    assert tomllib.loads(path.read_text(encoding="utf-8"))["planner_model"]["api_key"] == "sk-planner-secret-1234"
    assert (tmp_path / "config.toml.bak").exists()
    config_store.apply_form(path, form(planner={"preset": "deepseek", "clear_key": True}))
    assert tomllib.loads(path.read_text(encoding="utf-8"))["planner_model"]["api_key"] == ""


def test_apply_form_rejects_bad_input(tmp_path):
    path = tmp_path / "config.toml"
    with pytest.raises(ValueError):
        config_store.apply_form(path, form(planner={"preset": "deepseek", "api_key": "sk bad key"}))
    with pytest.raises(ValueError):
        config_store.apply_form(path, form(scoring={"mode": "magic"}))
    assert not path.exists()


def test_vision_judge_and_disabled_embedding(tmp_path):
    path = tmp_path / "config.toml"
    config_store.apply_form(path, form(
        judge={"same_as_planner": False, "preset": "dashscope_vision", "api_key": "sk-judge-secret", "vision": True},
        embedding={"enabled": False},
        scoring={"mode": "direct", "independent": True, "video_frames": False},
    ))
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    assert raw["judge_model"]["model"] == "qwen-vl-max"
    assert raw["judge_model"]["supports_vision"] is True
    assert raw["judge_model"]["image_transport"] == "inline"
    assert "embedding_model" not in raw
    assert raw["judge"] == {**raw["judge"], "vision": True, "scoring": "direct", "independent": True, "video_frames": False}


def test_readiness_reports_missing_pieces(tmp_path):
    path = tmp_path / "config.toml"
    status = config_store.readiness(path)
    assert status["ready"] is False
    assert status["planner_ready"] is False

    config_store.apply_form(path, form())
    status = config_store.readiness(path)
    assert status["ready"] is True
    assert status["scoring_mode"] == "ssr"
    assert status["usable_sources"] == ["nasa", "openverse"]

    config_store.apply_form(path, form(embedding={"enabled": True, "preset": "dashscope", "clear_key": True}))
    status = config_store.readiness(path)
    assert status["ready"] is False
    assert "SSR" in status["scoring_error"]


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "config.toml", tmp_path / "out")
    with TestClient(app) as test_client:
        yield test_client


def test_state_and_settings_endpoints_mask_keys(client):
    state = client.get("/api/state").json()
    assert state["readiness"]["ready"] is False
    assert "dashscope" in state["presets"]["embeddings"]
    saved = client.put("/api/settings", json=form())
    assert saved.status_code == 200
    assert "sk-planner-secret-1234" not in saved.text
    assert saved.json()["readiness"]["ready"] is True
    bad = client.put("/api/settings", json=form(scoring={"mode": "magic"}))
    assert bad.status_code == 400


def test_start_job_reads_json_body(client):
    # Not configured yet: a readable 400, not a request-shape error.
    response = client.post("/api/jobs", json={"text": "上海港每天都有大量汽车装船。", "aspect": "9:16"})
    assert response.status_code == 400
    assert "API Key" in response.json()["detail"]


def test_start_job_passes_options_to_service(client, monkeypatch):
    client.put("/api/settings", json=form())
    calls = []
    service = client.app.state.web.service
    folder = service.output_root / JOB_ID

    def fake_start(*args):
        calls.append(args)
        folder.mkdir(parents=True)
        return {"job_id": JOB_ID, "status": "running", "created_at": "2026-01-01T00:00:00+00:00", "output_dir": str(folder)}

    monkeypatch.setattr(service, "start_match", fake_start)
    response = client.post("/api/jobs", json={"text": "上海港装船。", "aspect": "16:9", "top": 5})
    assert response.status_code == 200
    assert calls[0][:3] == ("上海港装船。", "16:9", 5)
    stored = json.loads((folder / "input.json").read_text(encoding="utf-8"))
    assert stored["scoring_mode"] == "ssr"
    assert "api_key" not in json.dumps(stored)
    assert client.post("/api/jobs", json={"text": "x", "top": 99}).status_code == 422


def test_start_job_passes_media_type(client, monkeypatch):
    client.put("/api/settings", json=form())
    calls = []
    service = client.app.state.web.service
    folder = service.output_root / JOB_ID

    def fake_start(*args):
        calls.append(args)
        folder.mkdir(parents=True)
        return {"job_id": JOB_ID, "status": "running", "created_at": "2026-01-01T00:00:00+00:00", "output_dir": str(folder)}

    monkeypatch.setattr(service, "start_match", fake_start)
    response = client.post("/api/jobs", json={"text": "上海港装船。", "aspect": "9:16", "media_type": "image"})
    assert response.status_code == 200
    assert calls[0][-1] == "image"
    assert json.loads((folder / "input.json").read_text(encoding="utf-8"))["media_type"] == "image"
    assert client.post("/api/jobs", json={"text": "x", "media_type": "gif"}).status_code == 422


def write_job(root, library_file):
    folder = root / JOB_ID
    folder.mkdir(parents=True)
    (folder / "job.json").write_text(json.dumps({"job_id": JOB_ID, "status": "completed", "created_at": "2026-01-01T00:00:00+00:00",
                                                 "output_dir": str(folder), "total_segments": 1}), encoding="utf-8")
    manifest = {"segments": [{
        "id": 1, "text": "上海港装船",
        "chosen": {"id": "auto", "score": 0.8, "uri": str(library_file), "p_usable": 0.7, "fit_statement": "可以用。"},
        "alternatives": [{"id": "alt", "score": 0.6, "uri": "https://example.org/alt.jpg"}],
    }]}
    (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    (folder / "input.json").write_text(json.dumps({"text": "上海港装船", "aspect": "9:16", "scoring_mode": "ssr"}, ensure_ascii=False), encoding="utf-8")
    return folder


def test_job_review_feedback_export_and_media(tmp_path, client):
    library = tmp_path / "library"
    library.mkdir()
    picture = library / "port.jpg"
    picture.write_bytes(b"\xff\xd8\xff\xd9")
    client.put("/api/settings", json=form(library={"root": str(library)}))
    folder = write_job(client.app.state.web.output_root, picture)

    jobs = client.get("/api/jobs").json()["jobs"]
    assert jobs[0]["job_id"] == JOB_ID and jobs[0]["rated"] == 0
    detail = client.get("/api/jobs/" + JOB_ID).json()
    assert detail["manifest"]["segments"][0]["chosen"]["id"] == "auto"
    assert client.get("/api/jobs/not-a-job").status_code == 404

    assert client.put("/api/jobs/" + JOB_ID + "/feedback", json={"segment_id": 1, "candidate_id": "alt", "rating": 4}).status_code == 200
    assert client.put("/api/jobs/" + JOB_ID + "/feedback", json={"segment_id": 1, "candidate_id": "alt", "select": True}).status_code == 200
    assert client.put("/api/jobs/" + JOB_ID + "/feedback", json={"segment_id": 1, "candidate_id": "ghost", "rating": 3}).status_code == 404
    assert client.put("/api/jobs/" + JOB_ID + "/feedback", json={"segment_id": 1, "candidate_id": "alt", "rating": 9}).status_code == 422
    assert json.loads((folder / "feedback.json").read_text(encoding="utf-8"))["selections"]["1"]["candidate_id"] == "alt"

    csv_response = client.get("/api/jobs/" + JOB_ID + "/export/selection")
    assert csv_response.status_code == 200
    assert csv_response.content.startswith("﻿".encode("utf-8"))
    rows = csv_response.content.decode("utf-8-sig").splitlines()
    assert rows[1].startswith("1,上海港装船,alt,是")
    assert rows[1].endswith(",4")
    assert client.get("/api/jobs/" + JOB_ID + "/export/secrets").status_code == 404

    assert client.get("/api/jobs/" + JOB_ID + "/media", params={"path": str(picture)}).status_code == 200
    assert client.get("/api/jobs/" + JOB_ID + "/media", params={"path": str(tmp_path / "config.toml")}).status_code == 404
    assert client.get("/api/jobs/" + JOB_ID + "/media", params={"path": str(library / ".." / "config.toml")}).status_code == 404

    report = client.get("/api/eval").json()
    assert report["rated_candidates"] == 1
    assert report["selections"] == 1


def test_token_protects_api_but_not_page(tmp_path):
    app = create_app(tmp_path / "config.toml", tmp_path / "out", token="secret-token")
    with TestClient(app) as test_client:
        assert test_client.get("/").status_code == 200
        assert test_client.get("/api/state").status_code == 401
        assert test_client.get("/api/state", headers={"X-ScriptMate-Token": "wrong"}).status_code == 401
        assert test_client.get("/api/state", headers={"X-ScriptMate-Token": "secret-token"}).status_code == 200
        assert test_client.get("/api/state?token=secret-token").status_code == 200


def test_index_versions_static_assets(client):
    html = client.get("/").text
    assert '/static/app.js?v=' in html and '/static/app.css?v=' in html
