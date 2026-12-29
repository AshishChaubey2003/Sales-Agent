"""P2-9: purge script ke wo hisse jinhe database nahi chahiye."""

import pytest

from app.config import MaintenanceSettings
from app.database import purge_audit


def no_env_file() -> MaintenanceSettings:
    return MaintenanceSettings(_env_file=None)  # pyright: ignore[reportCallIssue]


def test_main_fails_safely_without_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("APP_MAINTENANCE_PASSWORD", "")
    monkeypatch.setattr(purge_audit, "MaintenanceSettings", no_env_file)
    assert purge_audit.main([]) == 2
    assert "APP_MAINTENANCE_PASSWORD is not set" in capsys.readouterr().err


def test_main_reports_a_purge_error_without_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("APP_MAINTENANCE_PASSWORD", "m-secret")
    monkeypatch.setattr(purge_audit, "MaintenanceSettings", no_env_file)

    def boom(*_args: object, **_kwargs: object) -> None:
        raise purge_audit.PurgeError("cannot list tenants: OperationalError")

    monkeypatch.setattr(purge_audit, "purge", boom)
    assert purge_audit.main(["--apply"]) == 1
    err = capsys.readouterr().err
    assert "cannot list tenants: OperationalError" in err
    assert "m-secret" not in err


def test_run_result_sums_deleted_rows_and_lists_failures() -> None:
    run = purge_audit.RunResult(run_id="r", apply=True)
    ok = purge_audit.TenantResult(purge_audit.uuid.uuid4(), expired=3, deleted=3)
    bad = purge_audit.TenantResult(purge_audit.uuid.uuid4(), error="OperationalError")
    run.tenants.extend([ok, bad])
    assert run.deleted == 3
    assert run.failed == [bad]
