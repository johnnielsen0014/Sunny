import logging

from sunny_agent.doctor import report, run_checks
from sunny_agent.logsetup import setup_logging
from sunny_agent.tools.backend import Screenshot


class Fake:
    def screenshot(self, w):
        return Screenshot(b"\x89PNG", 100, 50, 2.0)

    def list_windows(self):
        return [{"handle": 1, "title": "Notepad", "class": "Notepad"}]

    def find_controls(self, handle, name, control_type, limit):
        return [{"id": "c1"}]


def test_doctor_reports_each_part():
    checks = {c.name: c for c in run_checks(Fake)}
    assert checks["screenshot"].ok and "100x50" in checks["screenshot"].detail
    assert checks["window list"].ok and checks["ui automation"].ok


def test_doctor_names_a_failed_backend_without_crashing():
    def broken():
        raise ImportError("DLL load failed while importing win32ui")

    checks = run_checks(broken)
    text = report(checks)
    assert "[FAIL] desktop backend: ImportError: DLL load failed" in text
    assert "screenshot" not in {c.name for c in checks}


def test_log_file_is_written_and_redacted(tmp_path):
    path = setup_logging(tmp_path)
    logging.getLogger("sunny.tools").error("token ghp_" + "a" * 36)
    for h in logging.getLogger("sunny").handlers:
        h.flush()
    text = path.read_text()
    assert "sunny.tools" in text and "ghp_" + "a" * 36 not in text
