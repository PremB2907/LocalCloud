# LocalCloud 2.0 Migration Plan

## Strategy
Incremental, vertical-slice migration from Floci-backed console to an independent LocalCloud emulation engine (`localcloud/`).

1. **Milestone 0 (Audit & Preparation)**: Audit repo, dependencies, security, baseline tests; create `feat/localcloud-2.0` branch.
2. **Milestone 1 (Independent Engine Foundation)**:
   - Native HTTP Edge Gateway (`localcloud/gateway/`)
   - Protocol routing & error serialization (`localcloud/protocols/`)
   - Request context, Account/Region isolation, Service Registry (`localcloud/core/`)
   - SQLite WAL persistence (`localcloud/persistence/`)
   - Native health endpoint (`/_localcloud/health`) and STS (`GetCallerIdentity`, `AssumeRole`, `GetSessionToken`)
3. **Milestone 2 (Native Storage & Messaging)**:
   - S3 (filesystem blob store + SQLite metadata, path-style & virtual-hosted-style)
   - DynamoDB (typed items, tables, Put/Get/Update/Delete/Scan/Query)
   - SQS (persistent queues, Send/Receive/Delete/Purge, visibility timeout)
   - SNS (topics, subscriptions, fan-out to native SQS)
   - CloudWatch Logs (log groups, streams, PutLogEvents, GetLogEvents)
4. **Milestone 3+ (Compute, Console Migration, CLI, Compatibility Registry)**:
   - Connect `app/` console to native engine, remove Floci from default `compose.yaml`, add `localcloud` CLI and machine-readable compatibility registry.

