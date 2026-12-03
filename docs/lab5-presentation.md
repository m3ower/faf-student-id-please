# Lab 5 presentation and release checklist

Use the [Lab 5 architecture](architecture-lab5.mmd) for the optional Warehouse,
cache and HA overlays and Broker-coordinated saga. The [transport diagram](architecture.mmd)
shows the full public, internal and monitoring paths. Grade 8 (2PC) remains an
independently documented deployment and test history.

```mermaid
flowchart LR
    Client -->|HTTPS and player JWT| Gateway
    Gateway -->|Public request queue and results| Broker
    Broker <-->|Registration and eligible instances| Discovery
    Broker -->|Authenticated delivery| Sources

    subgraph Sources["Eight business services"]
        direction TB
        Core["Player, Session, Rules"]
        Credential["Credential"]
        Record["University Record"]
        Applicant["Applicant"]
        Social["Moderation, Discord DMs"]
    end

    Broker -->|"Saga step 1: create documents"| Credential
    Broker -->|"Saga step 2: attach references"| Record
    Broker -->|"Saga step 3: attach references"| Applicant
    Broker --- Journal[("Durable queues, dead letters and saga journal")]
    Sources --- Stores[("Service-owned PostgreSQL or Redis")]
    Sources -->|Optional hot reads and authentication cache| Cache[("Private Redis caches and consistent-hash shards")]
    Applicant --- HA["Optional Applicant and Record PostgreSQL HA<br/>Primary and two replicas per service"]
    Record --- HA
    ETL["One-shot ETL job"] -->|Eight authenticated HTTP snapshots| Sources
    ETL -->|Atomic batch load| Warehouse[("Warehouse PostgreSQL<br/>Nine typed views")]
    Prometheus -->|Scrape| Broker
    Grafana -->|Query| Prometheus
```

## Postman walkthrough

Import [the Lab 5 collection](../postman/lab5.postman_collection.json) for the
saga control plane and reporting snapshot. Use the [shared business collection](../postman/Student-ID-Please-Lab-1.postman_collection.json)
to create synthetic data through Gateway. The Lab 5 requests run on the private
test network or through an authorized local tunnel. Fill tokens locally and
never export a populated collection or environment.

1. Create real Applicant and Record initialization context on `DOSSIER_SAGA_V1`.
   Take the initialization ID and applicant ID from that setup. A CRUD-created
   profile alone is insufficient. Use a fresh workflow UUID and a future UTC deadline.
2. Start the saga with a permitted participant's Broker caller token. A 202
   confirms admission. Poll status until `state=SUCCEEDED` and `ready=true`.
3. Select one real source and read its reporting snapshot with that source's
   reporting token. Repeat for all eight. Use the
   [ETL instructions](warehouse-all-sources.md) to verify all nine typed views.
4. In a disposable deployment, replay a batch ID and verify a real source outage
   preserves the last committed batch. For saga failure and restart semantics,
   use the [saga handoff](dossier-saga.md).

## Published saga images

These immutable images were used by the saved 89-check Grade 9 run.
The run used the four real applications and a Discovery contract peer.
It covered lost replies, failure after every committed prefix, duplicate and
late delivery, restarts, compensation conflicts and readiness.

| Image tag | OCI source revision | Registry digest |
| --- | --- | --- |
| `andreiisthebest/student-id-message-broker:lab4-0.10.0` | `545a75a8417149c70d0f07d9b08e8afc6284a6e6` | `sha256:8c97e8cc72cde698d64b825b78edcaddfbbb5c222b6f248d4ab3719911c61487` |
| `andreiisthebest/student-id-applicant-service:lab3-1.9.0` | `0a8233fd2bd025309f3ee499235b35ebe21f3b4f` | `sha256:c54efd2d4e4c177d536f9d4ae7338c231d3aef7a9ce4db163c69cde1e2cf818d` |
| `andreiisthebest/student-id-university-record-service:lab3-1.9.0` | `e4d97124b1ed6bb2aa9907f1850c2e6823472090` | `sha256:3392546ce4586af742f48a7912b7f7ceba5a188d9a563bb673c822c0296a4da2` |
| `cmmarin/student-id-credential-service:lab5-1.8.1` | `058e7719bdd5685650568004e6488c13cb7f9763` | `sha256:0a8ace0f44e396c6560d2f2025aa46fbcc15c15478c727930d262b36e5e17dfb` |

Use Broker `lab4-0.10.1` for the sanitized status API shown in Postman.
OCI source revision is `84451b834713f18b797d1fd287006f93bb4c49f5`.
Its Docker Hub digest is
`sha256:9a0e59fe811045a1be84247ab87c381007654a953ed378abec6eba73c04fac3c`.
Set `BROKER_DOSSIER_SAGA_ENABLED=true` with a persistent `BROKER_STATE_PATH`
and configure participant gRPC, caller grants and receiver credentials.
Existing 2PC, ETL and other published selections are recorded in
[Lab 5 release pins](lab5-release-pins.md). The later full Warehouse pass
reported by the Player/Session owners used diagnostic Broker source `5bb66b2`,
a local build with default timeouts. It is separate from the released-image
saga run. Two registration timeouts in another deployment remain unresolved.
