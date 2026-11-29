# FREEZE: harness_audit

Frozen on 2026-11-29 after the user confirmed the preregistration ("keep as is"). The audit (`python -m harness_audit.run_audit --set audit --freeze-file harness_audit/FREEZE.md`) recomputes every hash below and refuses to start on any difference, or when HEAD differs from the frozen commit by anything other than this file.

```freeze
commit_frozen_content: 7d24cd129f3a07b53b40cfe2d5a63417410facc1
holdout_dir_sha256: 05f4e811b33b26a4401862a8992e90287b39684e6e396607d4831606346a2dd6
dev_dir_sha256: 4becb09d78aa3e98f4727b2953afaa9a40539a8f9bb0120f7d9ee4e977e9e376
gate_and_audit_code_sha256: e68f91492d3fcb64e6daacfec9ced8ee69a77458cbf9d5fe6fd69ff23f59ebb4
preregistration_sha256: dded57a35c64f37346e669e064c996bb22609d2e7aaa1313a86b526ea376be15
policy_sha256: 4776545d67d0f531d3c005423cd9616d73a0ea000d653519cc6ecb38ac98b40c
tasks_sha256: 384702a9209d69a15f7c625961367c5c88446efcd8206ef9e6414b2acc7cb383
base_db_sha256: d7bd9882b88551770aa31ba4fba0490a92cadb94ad50274e265cd208380e2895
```

- `gate_and_audit_code_sha256` covers `mech/*.py` and `mech/*.yaml`, `metrics.py`, `analyze.py`, `run_audit.py`, `__init__.py`, `tools/make_mutants.py`, `tools/hash_candidates.py` and the baseline `strategy/` files (files listed by posix path and sha256).
- This file is not part of the frozen commit (a commit cannot contain its own hash): it is added in the next commit, which differs from the frozen one only by this file. Check: `git diff --stat 7d24cd129f3a07b53b40cfe2d5a63417410facc1 HEAD`.
- Known state at freeze: the gate was developed with the dev directory visible; the holdout was never run through any stage. The dev check (30/30 predicted stages match; 23/24 bad blocked, dev H-v1 leaks by design) is in `MECHANISM_CHECK.md`.
- Nothing here calls a model endpoint.
