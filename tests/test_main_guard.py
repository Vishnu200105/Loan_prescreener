"""
main.py is the command-line version. Started with `streamlit run main.py`
(e.g. the wrong main file on Streamlit Community Cloud) it must show a clear
message and do nothing else: no screening, no dashboard write.
"""

from pathlib import Path

from streamlit.testing.v1 import AppTest

from src import dashboard_storage, screening_service

MAIN_PY = Path(__file__).resolve().parent.parent / "main.py"


def test_streamlit_run_of_main_py_screens_and_writes_nothing(monkeypatch):
    calls = []
    monkeypatch.setattr(screening_service, "screen_application", lambda *a, **k: calls.append("screen"))
    monkeypatch.setattr(dashboard_storage, "record_screening", lambda *a, **k: calls.append("write"))

    at = AppTest.from_file(str(MAIN_PY), default_timeout=30).run()

    assert not at.exception
    assert len(at.error) == 1 and "app.py" in at.error[0].value
    assert calls == []


def test_command_line_is_not_mistaken_for_streamlit():
    import main

    assert main.running_under_streamlit() is False
