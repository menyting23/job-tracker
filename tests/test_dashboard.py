from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parents[1] / "app" / "dashboard.py")


@pytest.fixture(autouse=True)
def clear_streamlit_caches():
    import streamlit as st

    st.cache_data.clear()
    st.cache_resource.clear()
    yield


def _run(at: AppTest) -> AppTest:
    at.run(timeout=60)
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_dashboard_demo_mode(monkeypatch):
    monkeypatch.setenv("JT_DEMO_ONLY", "1")
    at = _run(AppTest.from_file(APP))
    labels = [t.label for t in at.tabs]
    assert labels == ["Overview", "Pipeline", "Follow-ups", "Discovery", "Skills gap"]
    assert any("Demo mode" in i.value for i in at.sidebar.info)
    assert [mt.label for mt in at.metric][:2] == ["Applications", "Response rate"]
    assert at.metric[0].value == "40"
    # change filters / role and re-render
    at.selectbox[0].select("Data Engineer")
    _run(at)
    at.sidebar.slider[0].set_value(14)
    _run(at)


@pytest.fixture
def real_db(monkeypatch, engine):
    from jobtracker.config import get_settings
    from jobtracker.db import get_engine
    from tests.conftest import TEST_DB_URL

    monkeypatch.delenv("JT_DEMO_ONLY", raising=False)
    monkeypatch.setenv("DATABASE_URL", TEST_DB_URL)
    monkeypatch.setenv("DATABASE_URL_UNPOOLED", TEST_DB_URL)
    get_settings.cache_clear()
    get_engine.cache_clear()
    yield
    get_settings.cache_clear()
    get_engine.cache_clear()


def test_dashboard_real_mode_renders_log_tab(real_db):
    at = _run(AppTest.from_file(APP))
    labels = [t.label for t in at.tabs]
    assert labels[-1] == "Log"
    assert at.sidebar.radio[0].value == "Real"
    at.sidebar.radio[0].set_value("Demo")
    _run(at)
    assert "Log" not in [t.label for t in at.tabs]
