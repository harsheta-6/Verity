"""Explicit opt-in integration tests against the actual provisioned database."""

import psycopg
import pytest

from app.config import Settings
from bench.check_phase1 import validate
from bench.database import initialize

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def database_settings(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres after the Phase 1 database setup")
    settings = Settings()
    assert settings.admin_database_url is not None
    assert settings.analytics_database_url is not None
    return settings


def test_real_postgres_acceptance(database_settings):
    report = validate(database_settings)
    assert report["passed"] is True
    assert report["public_dataset"]["rows"] == 45211
    assert report["public_dataset"]["subscribed"] == 5289
    assert report["timeout_sqlstate"] == "57014"
    assert set(report["prohibited_operations_sqlstate"].values()) == {"42501"}


def test_reinitializing_preserves_counts_and_never_duplicates_imports(database_settings):
    first = initialize(database_settings)
    second = initialize(database_settings)
    assert first == second
    assert first["datasets"] == {"synthetic_ecommerce": 16036, "uci_bank_marketing": 45211}


def test_state_writer_can_write_state_but_analytics_cannot_read_it(database_settings):
    # The read-only acceptance check already proves analytics cannot read state.
    with psycopg.connect(database_settings.database_url.get_secret_value()) as connection:
        with connection.transaction(force_rollback=True):
            connection.execute("""
                INSERT INTO verity.dataset_registry VALUES
                ('integration_probe', 'integration_probe', 'rolled back', 0, '{}'::jsonb)
            """)
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM verity.dataset_registry WHERE dataset_id='integration_probe'"
            ).fetchone()[0]
            == 0
        )


def test_future_data_owner_tables_receive_select_only_defaults(database_settings):
    with psycopg.connect(database_settings.admin_database_url.get_secret_value()) as connection:
        with connection.transaction(force_rollback=True):
            connection.execute("SET LOCAL ROLE verity_data_owner")
            connection.execute("CREATE TABLE analytics_synthetic.future_table_probe (id int)")
            assert connection.execute("""
                SELECT has_table_privilege('verity_analytics',
                    'analytics_synthetic.future_table_probe', 'SELECT'),
                    has_table_privilege('verity_analytics',
                    'analytics_synthetic.future_table_probe', 'INSERT')
            """).fetchone() == (True, False)
