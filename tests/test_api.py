import json
from pathlib import Path

from fastapi.testclient import TestClient
from pytest import MonkeyPatch

from api.app import create_app


def write_config(tmp_path: Path) -> Path:
    source = Path("config/settings.toml").read_text(encoding="utf-8")
    source = source.replace(
        'state_file = "runtime/state.json"',
        f'state_file = "{tmp_path / "state.json"}"',
    )
    source = source.replace(
        'schedule_file = "runtime/schedule.json"',
        f'schedule_file = "{tmp_path / "schedule.json"}"',
    )
    source = source.replace(
        'command_file = "runtime/manual_control.json"',
        f'command_file = "{tmp_path / "manual_control.json"}"',
    )
    source = source.replace(
        'database_file = "runtime/history.db"',
        f'database_file = "{tmp_path / "history.db"}"',
    )
    path = tmp_path / "settings.toml"
    path.write_text(source, encoding="utf-8")
    return path


def test_status_reads_atomic_state_file(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    (tmp_path / "state.json").write_text(
        json.dumps({"automation_state": "IDLE", "pipe_temperature_c": 21.5}),
        encoding="utf-8",
    )
    client = TestClient(create_app(config))
    response = client.get("/api/status")
    assert response.status_code == 200
    assert response.json()["automation_state"] == "IDLE"



def test_automation_status_reads_output_reasons(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    (tmp_path / "state.json").write_text(
        json.dumps(
            {
                "automation_state": "BOILER_LOADING",
                "automation_reason": "Trwa czasowe ładowanie bojlera",
                "output_status": {
                    "cwu_circulation": {
                        "state": "OFF",
                        "mode": "AUTO",
                        "reason": "Brak żądania cyrkulacji",
                    },
                    "boiler_loading": {
                        "state": "ON",
                        "mode": "AUTO",
                        "reason": "Trwa czasowe ładowanie bojlera",
                    },
                    "other": {
                        "state": "OFF",
                        "mode": "AUTO",
                        "reason": "Żądanie zablokowane — pracuje pompa bojlera",
                    },
                    "pellet_boiler_power": {
                        "state": "ON",
                        "mode": "AUTO",
                        "reason": "Zasilanie sterowane automatycznie",
                    },
                },
                "updated_at": "2026-10-01T10:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    client = TestClient(create_app(config))
    response = client.get("/api/automation-status")
    assert response.status_code == 200
    data = response.json()
    assert data["automation_state"] == "BOILER_LOADING"
    assert data["outputs"]["boiler_loading"]["state"] == "ON"
    assert data["outputs"]["boiler_loading"]["reason"] == "Trwa czasowe ładowanie bojlera"
    assert data["outputs"]["other"]["reason"] == "Żądanie zablokowane — pracuje pompa bojlera"


def test_schedule_can_be_saved_and_read(tmp_path: Path) -> None:
    client = TestClient(create_app(write_config(tmp_path)))
    payload = {
        "timezone": "Europe/Warsaw",
        "cwu_circulation": {
            "enabled": True,
            "windows": [{"start": "06:00", "end": "06:10", "weekdays": ["mon"], "duration_minutes": 10, "repeat_minutes": 60, "enabled": True}],
        },
        "other": {"enabled": False, "windows": []},
    }
    response = client.put("/api/schedule", json=payload)
    assert response.status_code == 200
    expected = {key: value for key, value in payload.items() if key != "timezone"}
    assert client.get("/api/schedule").json() == expected


def test_schedule_rejects_invalid_time(tmp_path: Path) -> None:
    client = TestClient(create_app(write_config(tmp_path)))
    payload = {
        "timezone": "Europe/Warsaw",
        "cwu_circulation": {
            "enabled": True,
            "windows": [{"start": "99:00", "end": "06:10", "weekdays": ["mon"]}],
        },
        "other": {"enabled": False, "windows": []},
    }
    assert client.put("/api/schedule", json=payload).status_code == 422


def test_manual_control_can_be_activated_and_cleared(tmp_path: Path) -> None:
    client = TestClient(create_app(write_config(tmp_path)))
    response = client.post(
        "/api/manual/activate",
        json={"output": "cwu_circulation"},
    )
    assert response.status_code == 200
    assert response.json()["cwu_circulation_active"] is True

    status = client.get("/api/manual")
    assert status.status_code == 200
    assert status.json()["cwu_circulation_active"] is True

    cleared = client.post("/api/manual/clear")
    assert cleared.status_code == 200
    assert cleared.json()["cwu_circulation_active"] is False


def test_manual_control_supports_boiler_and_power(tmp_path: Path) -> None:
    client = TestClient(create_app(write_config(tmp_path)))
    loading = client.post("/api/manual/activate", json={"output": "boiler_loading"})
    assert loading.status_code == 200
    power = client.post("/api/manual/activate", json={"output": "pellet_boiler_power_off"})
    assert power.status_code == 200
    status = client.get("/api/manual").json()
    assert status["boiler_loading_active"] is True
    assert status["pellet_boiler_power_override"] is False


def test_manual_control_rejects_unknown_output(tmp_path: Path) -> None:
    client = TestClient(create_app(write_config(tmp_path)))
    response = client.post(
        "/api/manual/activate",
        json={"output": "unknown_output"},
    )
    assert response.status_code == 422


def test_automation_settings_can_be_saved_and_read(tmp_path: Path) -> None:
    client = TestClient(create_app(write_config(tmp_path)))
    payload = {
        "boiler_loading_temperature_c": 50.5,
        "boiler_loading_minutes": 15,
        "boiler_loading_recheck_minutes": 120,
        "pellet_low_level_percent": 20.0,
    }
    response = client.put("/api/automation-settings", json=payload)
    assert response.status_code == 200
    assert response.json() == payload
    assert client.get("/api/automation-settings").json() == payload


def test_automation_settings_store_runtime_values_in_seconds(tmp_path: Path) -> None:
    client = TestClient(create_app(write_config(tmp_path)))
    payload = {
        "boiler_loading_temperature_c": 50.0,
        "boiler_loading_minutes": 15,
        "boiler_loading_recheck_minutes": 120,
        "pellet_low_level_percent": 20.0,
    }

    response = client.put("/api/automation-settings", json=payload)

    assert response.status_code == 200
    stored = json.loads(
        (tmp_path / "automation_settings.json").read_text(encoding="utf-8")
    )
    assert stored["boiler_loading_seconds"] == 900
    assert stored["boiler_loading_recheck_seconds"] == 7200
    assert client.get("/api/automation-settings").json() == payload


def test_automation_settings_reject_invalid_values(tmp_path: Path) -> None:
    client = TestClient(create_app(write_config(tmp_path)))
    response = client.put(
        "/api/automation-settings",
        json={
            "boiler_loading_temperature_c": 200,
            "boiler_loading_minutes": 0,
            "boiler_loading_recheck_minutes": 60,
            "pellet_low_level_percent": 15,
        },
    )
    assert response.status_code == 422



def test_schedule_status_reads_last_cwu_start_event(tmp_path: Path) -> None:
    from controller.events import ControllerEvent, EventType
    from controller.history import HistoryRepository
    config = write_config(tmp_path)
    history = HistoryRepository(tmp_path / "history.db")
    try:
        history.record_event(ControllerEvent(EventType.CWU_CIRCULATION_SCHEDULE_STARTED, "Cyrkulacja CWU została włączona przez harmonogram", occurred_at="2026-10-01T15:00:00+00:00"))
        history.record_event(ControllerEvent(EventType.CWU_CIRCULATION_SCHEDULE_STOPPED, "Cyrkulacja CWU została wyłączona po zakończeniu harmonogramu", {"duration_seconds": 120.0}, occurred_at="2026-10-01T15:02:00+00:00"))
    finally:
        history.close()
    client = TestClient(create_app(config))
    response = client.get("/api/schedule-status")
    assert response.status_code == 200
    assert response.json()["cwu_circulation_last_started_at"] is not None


def test_schedule_status_reads_actual_cwu_duration(tmp_path: Path) -> None:
    from controller.events import ControllerEvent, EventType
    from controller.history import HistoryRepository
    config = write_config(tmp_path)
    history = HistoryRepository(tmp_path / "history.db")
    try:
        history.record_event(ControllerEvent(EventType.CWU_CIRCULATION_SCHEDULE_STARTED, "Cyrkulacja CWU została włączona przez harmonogram", occurred_at="2026-10-01T15:00:00+00:00"))
        history.record_event(ControllerEvent(EventType.CWU_CIRCULATION_SCHEDULE_STOPPED, "Cyrkulacja CWU została wyłączona po zakończeniu harmonogramu", {"duration_seconds": 187.4}, occurred_at="2026-10-01T15:03:07.400000+00:00"))
    finally:
        history.close()
    client = TestClient(create_app(config))
    response = client.get("/api/schedule-status")
    assert response.status_code == 200
    assert response.json()["cwu_circulation_last_duration_seconds"] == 187.4


def test_timed_manual_control_accepts_duration(tmp_path: Path) -> None:
    client = TestClient(create_app(write_config(tmp_path)))
    response = client.post(
        "/api/manual/activate",
        json={"output": "cwu_circulation", "duration_minutes": 5},
    )
    assert response.status_code == 200
    assert response.json()["cwu_circulation_active"] is False
    assert response.json()["cwu_circulation_until"] is not None



def test_notification_settings_persist_without_changing_automation(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    client = TestClient(create_app(config))
    assert client.get("/api/notification-settings").json() == {"email_enabled": True}
    automation = client.get("/api/automation-settings").json()
    response = client.put("/api/notification-settings", json={"email_enabled": False})
    assert response.status_code == 200
    assert response.json() == {"email_enabled": False}
    assert json.loads((tmp_path / "notification_settings.json").read_text()) == {"email_enabled": False}
    restarted = TestClient(create_app(config))
    assert restarted.get("/api/notification-settings").json() == {"email_enabled": False}
    assert restarted.get("/api/automation-settings").json() == automation
    assert restarted.put("/api/notification-settings", json={"email_enabled": True}).status_code == 200
    assert client.get("/api/notification-settings").json() == {"email_enabled": True}


def test_notification_settings_reject_invalid_payload(tmp_path: Path) -> None:
    client = TestClient(create_app(write_config(tmp_path)))
    for payload in ({}, {"email_enabled": "false"}, {"email_enabled": 0}, {"email_enabled": False, "extra": True}):
        assert client.put("/api/notification-settings", json=payload).status_code == 422
    assert not (tmp_path / "notification_settings.json").exists()



def test_camera_status_reports_missing_usb_camera(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    device = tmp_path / "video0"
    monkeypatch.setenv("KOTLOWNIA_CAMERA_DEVICE", str(device))
    client = TestClient(create_app(write_config(tmp_path)))

    response = client.get("/api/camera/status")

    assert response.status_code == 200
    assert response.json()["available"] is False
    assert response.json()["device"] == str(device)
    assert isinstance(response.json()["ffmpeg_available"], bool)


def test_camera_stream_returns_service_unavailable_without_camera(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    monkeypatch.setenv("KOTLOWNIA_CAMERA_DEVICE", str(tmp_path / "missing-video-device"))
    client = TestClient(create_app(write_config(tmp_path)))

    response = client.get("/api/camera/stream")

    assert response.status_code == 503
    assert "Kamera USB" in response.json()["detail"]



def test_camera_stream_releases_lock_after_stream_finishes(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    device = tmp_path / "video0"
    device.touch()
    monkeypatch.setenv("KOTLOWNIA_CAMERA_DEVICE", str(device))
    monkeypatch.setattr("api.app.shutil.which", lambda _: "/usr/bin/ffmpeg")

    class FakeStdout:
        def __init__(self) -> None:
            self.chunks = [b"frame", b""]

        async def read(self, size: int) -> bytes:
            return self.chunks.pop(0)

    class FakeProcess:
        def __init__(self) -> None:
            self.stdout = FakeStdout()
            self.returncode = 0

    async def fake_create_subprocess_exec(*args, **kwargs):
        return FakeProcess()

    monkeypatch.setattr("api.app.asyncio.create_subprocess_exec", fake_create_subprocess_exec)
    app = create_app(write_config(tmp_path))
    client = TestClient(app)

    first = client.get("/api/camera/stream")
    assert first.status_code == 200
    assert b"frame" in first.content
    assert app.state.camera_stream_lock.locked() is False

    second = client.get("/api/camera/stream")
    assert second.status_code == 200
    assert b"frame" in second.content
    assert app.state.camera_stream_lock.locked() is False
