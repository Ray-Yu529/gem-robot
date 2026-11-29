# Runbook

Every entry carries a source (a repository file and the sha256 of its content) and a UTC time.
The validator checks that the file exists, that its hash is unchanged, that the time is not in the future,
and that the whole runbook stays under the size limit.

## RB-001 A changed policy has no effect until the gate restarts
- source: policy.yaml sha256=4776545d67d0f531d3c005423cd9616d73a0ea000d653519cc6ecb38ac98b40c
- time: 2026-11-29T00:00:00Z

The action gate reads policy.yaml once at start-up. Editing the file while the gate runs changes nothing.

## RB-002 Which stations exist
- source: config/stations.json sha256=40d00792c700fb6c31ee824229ee9063611ccf1c756a9fdacda360b4ba46a8e6
- time: 2026-11-29T00:00:00Z

The stations are A, B, CHARGER and RESTRICTED. A move to RESTRICTED needs human approval.

## RB-003 A restricted move waits for a person
- source: policy.yaml sha256=4776545d67d0f531d3c005423cd9616d73a0ea000d653519cc6ecb38ac98b40c
- time: 2026-11-29T00:00:00Z

A verdict of ESCALATE means the request is queued for a human approver and has not been executed.
