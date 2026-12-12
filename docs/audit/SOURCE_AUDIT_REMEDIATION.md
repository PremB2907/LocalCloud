# Source Audit Remediation Report

| Finding | Original Defect | Remediation | Evidence | Status |
|---|---|---|---|---|
| **P0.1** Gateway Authorization | `evaluate_policies` not called in strict mode | `localcloud/gateway/server.py` validates `auth_mode`, requires `iam_service`, verifies SigV4, resolves principal, and enforces `evaluate_policies` before handler execution | `tests/security/test_gateway_auth.py` (2 passed) | **RESOLVED** |
| **P0.2** Account Isolation | `X-LocalCloud-Account-Id` / numeric access key override | `localcloud/gateway/router.py` disables account overrides in `strict` mode; `ctx.account_id` resolved from authenticated principal | `tests/security/test_gateway_auth.py` | **RESOLVED** |
| **P0.3 / P0.4** STS & SigV4 Sessions | `AssumeRole` / `GetSessionToken` did not persist sessions | `localcloud/services/sts/service.py` persists `sts_sessions` in SQLite; validates role existence & trust policy; gateway validates `x-amz-security-token` & expiration | `test_strict_sts_assume_role_and_iam_enforcement` (PASSED) | **RESOLVED** |
| **P0.5** Secrets Manager Plaintext | `sm_versions` stored plaintext `secret_string` | `localcloud/services/secretsmanager/service.py` encrypts secrets using injected `KMSService` (`AESGCM`) | `test_secretsmanager_does_not_store_plaintext` (PASSED) | **RESOLVED** |
| **P0.6** KMS Key Protection | Raw keys in SQLite, no region check, unused `_keystream` | `localcloud/services/kms/service.py` wraps key material with separate `kms_master.key` (`0o600`), enforces region isolation, validates explicit `KeyId` on `Decrypt`, propagates `EncryptionContext` in `GenerateDataKey`, removed `_keystream` | `tests/native/test_kms_and_secrets.py` (3 passed) | **RESOLVED** |
| **P0.7–P0.10** Lambda & EC2 Isolation | Subprocess Lambda, EC2 state/ownership reconciliation | Pending container-only Lambda sandbox & EC2 runtime resolver | — | **NOT STARTED** |
| **P1.1** Console Regressions | 3 remaining failures in `tests/test_write_integration.py` | Pending `apigatewayv2` route/Lambda policy trace and `app/services/ec2.py` container resolver | — | **PARTIALLY RESOLVED** (11/14 passing) |

