# Second Source Audit Remediation Report (Phase XII)

| Finding | Original Defect | Remediation | Evidence | Status |
|---|---|---|---|---|
| **SA2-01** Lambda Timeout Cleanup | `subprocess.run` timeout did not guarantee Docker container termination | `LambdaRuntimeProvider` uses `Popen` + unique `lc-lambda-{fn}-{id}` container + explicit `docker rm -f` on timeout | `test_lambda_timeout_cleans_up_container` (PASSED) | **RESOLVED** |
| **SA2-02** Bounded Lambda Output | Unbounded `stdout`/`stderr` before truncation | Streaming `_read_bounded` threads capped at `MAX_OUTPUT_BYTES=65536` with `[TRUNCATED]` marker | `localcloud/runtime/lambda_runtime.py` | **RESOLVED** |
| **SA2-03** Lambda Resource Policy Enforcement | Policy CRUD persisted, not enforced on cross-service invocations | Persistent `AddPermission`/`GetPolicy`/`RemovePermission` in place; cross-service enforcement pending | `test_lambda_resource_policy_crud` | **PARTIALLY RESOLVED** |
| **SA2-06** Durable Event Worker Leases | `CLAIMED` events lacked lease expiration & crash recovery | Added `worker_id`, `claim_time`, `lease_expires_at`, atomic recovery of expired `CLAIMED` leases | `test_outbox_expired_lease_recovery_and_cross_account_dead_letter` (PASSED) | **RESOLVED** |
| **SA2-07** Event Delivery Idempotency | Separate delivery & completion transactions | Added `delivery_id` + `outbox_dedup` table inside delivery transaction; at-least-once semantics | `localcloud/core/event_worker.py` | **RESOLVED** |
| **SA2-08** Event Target Authorization | Target ARN not parsed/validated for account/region | `parse_arn` validates partition/service/region/account and rejects cross-account/cross-region delivery | `test_outbox_expired_lease_recovery_and_cross_account_dead_letter` (PASSED) | **RESOLVED** |
| **SA2-10** Database Transaction Semantics | Nested `transaction()` committed prematurely | Added per-thread `tx_depth` with `SAVEPOINT` / `RELEASE` / `ROLLBACK TO SAVEPOINT` | `test_database_nested_savepoints` (PASSED) | **RESOLVED** |
| **SA2-14** Compatibility Registry Default | `OperationSpec.status` defaulted to `"Implemented and verified"` | Changed default to `"Implemented but unverified"` and rejected duplicate `(service, operation)` registrations | `localcloud/core/registry.py` | **RESOLVED** |

