# Shared Postman collections

Task 10 adds the separate `monitoring.postman_collection.json` for loopback
Prometheus checks. It requires the monitoring overlay and released Task 10 images;
it is not part of the generated eight-service business collection. No bearer token
is required for the loopback operational interface. See
[the Task 10 guide](../docs/service-load-monitoring.md). Empty utilization results
are a failed prerequisite, not proof that the service is idle or healthy.

The eight `*-service.postman_collection.json` files are the editable service
collections. Import the individual files or
the generated `Student-ID-Please-Lab-1.postman_collection.json`. That historical
filename now contains all eight services and a whole-system log download.

Rebuild the combined file after editing a service collection:

```powershell
python scripts/build_shared_postman.py
python scripts/build_shared_postman.py --check
node tests/test_shared_postman.js
```

The shared file prefixes each service's variables, such as `applicant_accessToken`,
`university_record_managementToken`, `moderation_moderatorToken` and
`session_sessionId`. It also scopes variable access inside scripts, including
computed keys, without renaming business JSON fields. Only `baseUrl`,
`logDownloadUrl` and `logDownloadToken` are shared across services.

The historical two-service copy inside the initialized Applicant repository is
also refreshed. Use `--owned-copy` when generating/checking that copy together
with the shared collection. This edits the file in that service working tree;
service implementation and gitlink versions are not advanced by the generator.

Set secrets in a private Postman environment and never export populated tokens.
Player's login flow generates transient JWTs; Session's core flow creates real
accounts and session membership. Other service folders need their own actual
player/session/applicant prerequisites. Their input variables are deliberately
independent: copy values privately when testing the same live session across
folders. Historical fixed applicant and mock-membership IDs are not test setup.

Run folders independently. Optional shift, operations and Broker checks
need additional setup; running the entire combined file without that setup is
not a supported acceptance test. DMs event publication requires an actual
`shiftStartedEnvelope` for its `sessionId`; its duplicate check reuses that
business event with a new transport ID. Operations use the host exporter rather
than a public Gateway route. No durable-queue or dead-letter assertions are added
for APIs the Broker does not implement.

The HTTP collections cannot stand in for native gRPC publication checks. Import
the unchanged `messaging.proto` into a native gRPC request and follow
[Applicant/Record gRPC setup](README-owned.md). The same shared transport contract
applies to every service; its catalog is in `contracts/messaging/catalog.json`.
The current configuration and PDF compliance limits are recorded in
[the Lab 4 review](../docs/lab4-configuration-review.md).

The selected published Gateway returns 404 for unsupported method/path pairs.
Its current allowlist also omits Player logout. The Player collection names that
known 404 gap explicitly; it does not claim that logout/revocation succeeded.

The obsolete Applicant/Record Task 5 adapters remain archived under `legacy/`
and are excluded from generated current collections.

## Lab 5 Player and Session reporting

Use the [published image pins](../docs/lab5-release-pins.md) for the base,
Broker and Warehouse overlays. Public Player and Session requests use Gateway
at `http://localhost:8090` with the existing login flow. Run the optional
**Lab 5 - Private Warehouse reporting** folder on its own from a runner with
access to the private Compose network. Reporting requests go straight to the
service and use these separate variables:

| Collection | `reportingBaseUrl` inside Compose | Private `warehouseExportToken` value |
| --- | --- | --- |
| Player | `http://player-service:8080` | `PLAYER_WAREHOUSE_EXPORT_TOKEN` |
| Session | `http://session-service:8080` | `SESSION_WAREHOUSE_EXPORT_TOKEN` |

For the combined collection, use the corresponding `player_` or `session_`
variable prefix. Keep both credentials in your private environment. The folder
sends `X-Service-Name: warehouse-etl`, checks that a missing bearer returns 401,
then validates the authenticated version 1 snapshot against the
[Warehouse extraction contract](../docs/warehouse-extraction.md). An empty
dataset is a valid snapshot. Run Session's core flow before both reporting
folders to leave Player and Session rows to inspect. Player's public sequence
deletes its test account at the end.

An isolated run against the pinned images passed 65 Newman assertions across
Player and Session's public core, Gateway boundaries, and private reporting.
Wait for both services to be healthy through Gateway before running the
collections. Optional lifecycle and log-export folders have separate
prerequisites and were outside this Newman run.

## Lab 5 Credential and Rules

The standalone Credential and Rules collections use Gateway at port 8090 for
public CRUD. Set `accessToken` privately. Their separate Warehouse export
folders target the internal services with `reportingBaseUrl` and the
service-specific `warehouseExportToken`. Use a network-connected client for those
folders. The public Gateway does not route the private reporting endpoints. When using
the combined collection, use its service-prefixed reporting variables and run
only the folders appropriate for the client network.
## Lab 5 Moderation and Discord DMs reporting

The Moderation and Discord DMs collections have the same optional **Lab 5 -
Private Warehouse reporting** folder. Run it on its own from a runner with
access to the private Compose network:

| Collection | `reportingBaseUrl` inside Compose | Private `warehouseExportToken` value |
| --- | --- | --- |
| Moderation | `http://moderation-service:8080` | `MODERATION_WAREHOUSE_EXPORT_TOKEN` |
| Discord DMs | `http://discord-dms-service:8080` (the private REST port, never the WebSocket port) | `DMS_WAREHOUSE_EXPORT_TOKEN` |

For the combined collection, use the `moderation_` or `discord_dms_` prefix.

**What the folder checks:**
- **Refusals:** a missing bearer (401 `UNAUTHENTICATED`), another caller (403 `CALLER_NOT_ALLOWED`) and a query string (400 `INVALID_QUERY`).
- **The snapshot:** it reads the version 1 snapshot and checks `Cache-Control: no-store`.
- **Moderation:** the `decisions` allowlist and types.
- **DMs:**
  - the `channels` and `channel-days` allowlists;
  - their `<sessionId>:<channel>[:<day>]` ids;
  - that every channel-day belongs to a channel in the same snapshot;
  - `messages = playerMessages + systemMessages`.
- **Privacy:** that no reason text, applicant, rule code, message text, name or sender id is exported.

An empty dataset is a valid snapshot. Run a shift and its decisions first to have rows to inspect.

**Verified with Newman:** 44 of 44 assertions, run 2026-12-03 with the four requests of each folder.
- **Moderation:** `lab3-0.13.2`, the published image's own application on a local JDK, with a throwaway PostgreSQL. Its `decisions` rows were synthetic rows in that disposable database, because real decisions need the full Session, Applicant, Credential and Rules chain.
- **DMs:** built from its `lab3-0.13.0` release revision, with a throwaway Redis. Channels and messages came from its real `ShiftStarted` and `DecisionRecorded` callbacks.
- **Empty and populated:** each folder passed against empty datasets and against populated ones.
- **Negative control:** with a wrong reporting credential the checks fail as they should.
- **Secrets:** no credential appeared in either service's log.
- **Not run:** the folders were not run inside the shared Compose deployment, because Docker was unavailable on the verifying machine.
