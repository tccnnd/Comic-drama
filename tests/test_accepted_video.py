"""Exercise real orchestration and the OpenAI video adapter without network access."""

import json
from unittest.mock import Mock

import pytest

from backend.video_generation import (
    build_shot_provider_request_inputs,
    generate_scene_video_with_retry,
    render_shot_with_provider_policy,
)
from scripts import rw_render
from scripts import video_provider_adapters as adapter
from scripts.rw_models import StoryScene


@pytest.fixture
def remote(tmp_path, monkeypatch):
    monkeypatch.setenv("SORA_API_KEY", "fake")
    monkeypatch.setenv("SORA_BASE_URL", "https://video.example/v1")
    monkeypatch.setenv("VIDEO_MAX_RETRIES", "2")
    monkeypatch.setenv("VIDEO_RETRY_DELAY_SECONDS", "0")
    monkeypatch.setenv("VIDEO_FALLBACK_MODE", "strict")
    submit = Mock(return_value={"id": "video-17", "status": "queued"})
    poll = Mock(side_effect=TimeoutError("poll timed out"))
    download = Mock(side_effect=TimeoutError("download timed out"))
    monkeypatch.setattr(adapter, "_multipart_request", submit)
    monkeypatch.setattr(adapter, "_json_request", poll)
    monkeypatch.setattr(adapter, "_download_video", download)
    (tmp_path / "frame.png").write_bytes(b"frame")
    return submit, poll, download


def render_shot(tmp_path, fallback=None):
    request = build_shot_provider_request_inputs(
        {"scene_id": "scene_001", "order": 1, "title": "Test"},
        {"scene_id": "scene_001", "shots": [{"shot_id": "s1", "duration_seconds": 4}]},
        provider_id="sora",
    )[0]
    return render_shot_with_provider_policy(
        request,
        tmp_path / "frame.png",
        tmp_path / "out.mp4",
        tmp_path,
        video_provider="sora",
        fallback_renderer=fallback,
        max_retries=2,
        retry_delay=0,
    )


@pytest.mark.parametrize("path", ["shot", "scene", "cli"])
def test_poll_timeout_does_not_create_another_video(tmp_path, monkeypatch, remote, path):
    submit, poll, _ = remote
    scene = StoryScene(
        scene=1,
        duration=4,
        title="Test",
        visual="Clouds",
        dialogue="",
        camera="static",
        emotion="neutral",
        characters=[],
        bg_color="#000000",
        accent_color="#ffffff",
    )
    frame = tmp_path / "frame.png"
    voice = tmp_path / "voice.wav"
    monkeypatch.setattr(rw_render, "mix_voice_with_bgm", lambda *a, **kw: voice)
    monkeypatch.setattr(rw_render, "mix_scene_sfx", lambda *a, **kw: voice)
    with pytest.raises(RuntimeError, match="video-17"):
        if path == "shot":
            render_shot(tmp_path)
        elif path == "scene":
            generate_scene_video_with_retry(
                scene,
                frame,
                4,
                tmp_path / "out.mp4",
                tmp_path,
                "sora",
                max_retries=2,
                retry_delay=0,
            )
        else:
            rw_render.render_clip_with_meta(
                "ffmpeg",
                scene,
                tmp_path,
                "local",
                "auto",
                4,
                voice,
                keyframe_path=frame,
                video_provider="sora",
            )
    assert submit.call_count == 1
    assert poll.call_count == 1
    receipt = tmp_path / "debug" / "scene_01_remote_video_sora_submit_response.json"
    assert json.loads(receipt.read_text())["id"] == "video-17"


def test_download_error_preserves_local_fallback(tmp_path, monkeypatch, remote):
    submit, poll, download = remote
    poll.side_effect = None
    poll.return_value = {"status": "completed"}
    monkeypatch.setenv("VIDEO_FALLBACK_MODE", "report")

    def local(request, path):
        path.write_bytes(b"fallback")
        return path

    result = render_shot(tmp_path, local)
    assert result["fallback_used"] and result["attempts"] == 1
    assert "video-17" in result["error"]
    assert submit.call_count == download.call_count == 1


def test_confirmed_failure_still_uses_existing_attempt_limit(tmp_path, remote):
    submit, poll, _ = remote
    poll.side_effect = None
    poll.return_value = {"status": "failed"}
    with pytest.raises(RuntimeError):
        render_shot(tmp_path)
    assert submit.call_count == 3
