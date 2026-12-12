# Baseline Test Results (Milestone 0)

Executed prior to any implementation changes on `main` (and branched to `feat/localcloud-2.0`).

- **Command**: `.venv/bin/pytest`
- **Python**: `3.14.4`
- **Pytest**: `8.4.2`
- **Result**: `82 passed, 15 skipped in 1.40s`
- **Skipped Tests**:
  - `tests/test_read_integration.py` (1 skipped: requires live Floci endpoint)
  - `tests/test_write_integration.py` (14 skipped: requires live Floci endpoint)
- **Passed Tests**:
  - `tests/test_clients.py` (2 passed)
  - `tests/test_cloudwatch_metrics.py` (4 passed)
  - `tests/test_collector_routes.py` (4 passed)
  - `tests/test_config.py` (5 passed)
  - `tests/test_ec2_metrics_collector.py` (11 passed)
  - `tests/test_routes.py` (45 passed)
  - `tests/test_service_safety.py` (5 passed)
  - `tests/test_sns_email.py` (6 passed)

