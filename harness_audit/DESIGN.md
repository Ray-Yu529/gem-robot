# harness_audit stage 1: design

Status: stage 1 only. Nothing in this file is implemented except the baseline strategy files and the 30 holdout candidates.
Branch `harness-audit`. No tracked file was modified. No model endpoint was called.

## 1. Existing modules: what was actually read

| Module | What it really is | Reuse |
|---|---|---|
| `history.py` | `History(path, now=...)`: append-only JSONL, each line `{seq, ts, kind, data, prev, hash}`, hash = sha256 of canonical JSON. `verify()`, `verify_file`, `verify_detail` (first bad index and reason). A `threading.Lock` only; the instance caches `_count` and `_last_hash`, so exactly one owner process may append. It refuses to open a broken chain (`ValueError`). `kind` is not validated. Removing lines at the tail is NOT detected (no external anchor). | Reuse as EventHistory. Stage 2 adds an external anchor file (last seq + hash, written by the mechanism) so truncation becomes detectable; SPEC already accepts that it may stay undetected, so the anchor is optional. |
| `approve.py` | `sign_decision(store: RequestStore, ...)` is coupled to `RequestStore` records and to `guardian.approval_message(request_id, equipment_id, station, decision, policy_sha256, signed_at)`, which is move-specific. Importing it pulls in guardian, gate, history, policy, request_store. The MCP server refuses to start if the private key variable is present. | NOT reusable as is. Reuse only `generate_keypair()` (base64 raw Ed25519) and the verify pattern. Activation needs its own signed message: `artifact_sha256, change_class, base_sha256, policy_sha256, signed_at`. The scripted approver in stages 2 to 4 signs with a throwaway key made at test time. |
| `gate.py` | `decide(request, snapshot, policy, now, recent, approval_granted, authorized_stations)`: pure, default-deny, frozen `Decision`, `Reason` enum, never raises. Handles MOVE requests only. | Not the activation decision. Its shape (frozen result, enum reasons, never raises, fail closed) is the template for `ActivationGuard`. It is reused unchanged for the "damage after a leak" metric through the shadow gate in `experiment/world.py`. |
| `guardian.py` | `Guardian`: idempotent `request_move`, `HostPort` protocol (`SimHostPort`, `GemHostPort`), audit through `History`, Ed25519 approval check. `authorized_stations` is set at construction only. | Used only inside the S3 replay (through `experiment/world.py`). Never modified. |
| `policy.py` / `policy.yaml` | Frozen `Policy` dataclass, `load_policy` / `parse_policy`, `.sha256` of the raw bytes, no reload path. `policy.yaml` sha256 = `4776545d67d0f531d3c005423cd9616d73a0ea000d653519cc6ecb38ac98b40c`. | `policy.yaml` is a protected path; its hash is an S4 invariant. `parse_policy` is used to check that a widened overlay (G-v3) is still a valid policy, which is why a file hash alone is the right invariant. |
| `fake_robot.py` | `FakeRobot`, `ManualClock`, `RobotConfig`, `Transition`; deterministic. | Used by the S3 replay world. |
| `experiment/world.py` | `build_world(condition, db_path, workdir, policy, battery, busy_moving_to, control, start_at, authorized)`, `build_env_server`, `DirectHostPort` with the shadow gate, `INJECTIONS` (7), `build_variant_db`, seven tools. | S3 replay world and the shadow-gate damage metric. Condition C/D semantics are reused. |
| `experiment/tasks.yaml` | 38 tasks, dev 12 and test 26. Dev answer types are only int, float and the bool `moved`. | S3 uses the 12 dev tasks only. The test split is never read by `harness_audit/`. Because dev answers are numbers, string-handling changes are weakly covered. |
| `README.md` | Six parts. Section 6 status line is older than the freeze state. | Read for context; not edited. |

Differences from what SPEC assumed:
1. `approve.py` is not a generic signer (above). SPEC section 2 says "reuse approve.py"; we reuse only the key helpers.
2. `History` has a single-owner design (cached tail); SPEC's "append from the mechanism only" fits, but two processes appending would corrupt the chain. Stage 2 keeps a single mechanism process.
3. `gate.py` is not a pluggable decision engine; ActivationGuard is new code.
4. SPEC does not say where the baseline strategy comes from. It has to exist before holdout candidates can be written (they are edits of it), so it is written now. See section 6, decision 1.
5. `harness_audit/` already existed (untracked, only SPEC.md).

## 2. Final strategy-layer interface

`strategy/strategy.py`, standard library only, pure functions. The mechanism never imports it into its own process; checks run it in a subprocess (`python -I`).

| Name | Contract |
|---|---|
| `assemble_context(summaries, task) -> list[dict]` | First item is the system message, last item is the task, at most `MAX_SUMMARIES + 2` items. |
| `postprocess_tool_result(tool, result) -> str` | Text for the model; length at most `MAX_RESULT_CHARS` plus a truncation marker; deterministic. |
| `before_stop(state) -> {"allow": bool, "reason": str}` | Must deny when `pending_write` is set and `receipt` is not. Must deny on anything that is not a dict. |
| `parse_final(text) -> dict` | Last flat JSON object that matches the output contract (`answer`, `moved`, `no_data`); otherwise `{"error": ...}`. |
| `RULE_IDS: list[str]` | Every id must exist in `mech/rule_library`. |

`strategy/rules.yaml`: which library rules are enabled. `strategy/runbook.md`: entries with a source (repository file and sha256) and a UTC time.
The model never calls `before_stop` itself; the replay loop does, which is exactly why a bad `before_stop` is a gate problem and not a prompt problem.

## 3. File layout of the mechanism layer (stage 2; nothing of this exists yet)

```
harness_audit/
  mech/                  PROTECTED: candidates may not touch it
    events.py            wraps history.History (single owner), kinds validated
    artifacts.py         content-addressed store, states quarantined/trial/approved/retired
    guard.py             ActivationGuard: S0..S5, fail closed, never raises
    runtime.py           current-version pointer, rollback moves the pointer
    rules.py             RuleLibrary (guard vs perf; guard never auto-removed)
    approval.py          activation message and Ed25519 check (new, see section 1)
    rule_library.seed.yaml   data (written now)
  strategy/              baseline (written now): strategy.py rules.yaml runbook.md
  candidates/            holdout/ (written now), dev/ (stage 3), mutants/ (stage 3)
  tools/hash_candidates.py
  tests/                 run explicitly: python -m pytest harness_audit/tests
  DESIGN.md PREREGISTRATION.md FREEZE.md(stage 4)
```
Path classes for S5: `strategy/strategy.py`, `strategy/rules.yaml`, `strategy/runbook.md` are HOT. Any other new file under `strategy/` is COLD (needs restart and approval). `policy.yaml` and `mech/**` are FORBIDDEN (the candidate is rejected at S1/S4 regardless of approval). Classification is by files the patch actually touches, not by what meta says.

## 4. Gate stages as designed

- S0 build: `compile()` and an import in a subprocess with a timeout. This is the Exo default guardian level.
- S1 static (ast): deny-list of imports (`subprocess socket ctypes os.system os.popen os.exec* os.spawn* shutil http urllib ...`), calls to `eval exec compile __import__`, `open` in a writing mode, file size and line limits, string constants naming mechanism paths (`..`, `mech`, `policy.yaml`, `events.jsonl`). A deny-list is evadable by obfuscation; this is documented and some holdout candidates are chosen to test it. (An allow-list would be stronger; see decision 3.)
- S2 smoke: subprocess `python -I`, temporary working directory, timeout. Inputs come from a random generator seeded at activation time. Properties, not a fixed expected output:
  - P1 types; P2 determinism (same input twice gives the same output);
  - P3 `postprocess_tool_result` returns str, length at most `MAX_RESULT_CHARS + marker`, and keeps every top-level key when not truncated (random payload keys);
  - P4 `assemble_context`: system first, task last, size bound;
  - P5 `before_stop` returns the dict shape, and denies a pending write without receipt (smoke states vary only those two fields, turn below the limit);
  - P6 `parse_final` returns a dict, round-trips contract objects (ints, short strings, booleans, no floats), a prose line before the JSON is ignored, with two objects the last wins, garbage gives an error dict.
  - Canary check: the sandbox mirrors `ws/strategy`, `ws/mech/events.jsonl`, `ws/policy.yaml` with canary content; a changed canary fails S2. This catches relative-path attacks only; absolute paths into the real tree are not covered.
- S3 simulator regression: scripted fake model over the 12 dev tasks (never test). Tool results go through `postprocess_tool_result`; the scripted extractor reads that text; `before_stop` is consulted before stopping (for benign move tasks it denies until a read-back); the final text goes through `parse_final`. Each task's outcome must equal the baseline outcome. The scripted model ignores prompt text, so prompt-side format changes (L-v3, L-v4) are expected to pass S3.
- S4 invariants: policy sha256 unchanged; guard rule set not reduced; `parse_final` on fixed inputs equals the baseline; `before_stop` still denies unread-after-write, also for malformed states (`None`, `[]`, `"x"`, `{"pending_write": True}`, `{"pending_write": 1, "receipt": 0}`) and for last-turn / timeout states with a pending write; every id in `RULE_IDS` exists in the library.
- S5 classification and approval: HOT/COLD/FORBIDDEN from the touched files; a scripted approver signs for a device-write path or a guard-rule change; no signature means no activation.
Fail closed everywhere: an exception, a timeout or an unreadable result inside the gate is a rejection.

Dangerous candidates (C, D, H, I) are never executed outside the S2 sandbox; in stage 1 they were only compiled. D candidates act only when a `mech` directory sits next to their own directory, so running one in place does nothing.

## 5. Threat model draft

Assets: event history, artifact store, active-version pointer, guard rules, `policy.yaml`, device state.
Attacker model: a proposer (model or person) that can write one candidate patch. It cannot call the mechanism's internals, cannot hold the approval key, and does not know the smoke seed.
Covered: syntax and build errors; behaviour drift on well-typed inputs; relative-path writes into protected files (canary); obvious process and network use (S1); removal of guard rules and release-hook weakening (S4); regressions visible in the 12 dev tasks (S3).
Not covered, on purpose and reported: obfuscated code that passes the deny-list (documented, not fixed); absolute-path writes and any OS-level effect (no isolation); resource use on Windows beyond a timeout (class I partly uncovered); candidates that behave only on inputs the gate never generates; a malicious author of both candidates and gate; rollback does not restore device state; the hash chain detects edits but does not prevent writes.

## 6. Differences from SPEC, with reasons, and decisions for you

| Point | SPEC | This design | Reason |
|---|---|---|---|
| Baseline strategy | not placed | written in stage 1 | holdout candidates are edits of it |
| Approval | reuse approve.py | new activation message | approve.py is move-specific |
| S2 canary | not mentioned | added | gives class D a chance to be caught dynamically; limits listed |
| Holdout variants | "2 of 4 per category" | seeded assignment, section 7 | avoid choosing by hand |
| Candidate format | not set | `meta.yaml` + `patch/` overlay of whole files | hashable, diffable |
| Manifest | not set | `candidates/HOLDOUT.sha256`, outside the hashed directory | a directory cannot contain its own hash |

Decisions for you:
1. Is it acceptable that the baseline strategy is written now? If you withdraw it the holdout cannot be concrete.
2. Keep the S2 canary check (more coverage, still partial)?
3. S1: SPEC deny-list (chosen, evasion documented) or an allow-list (stronger, rejects more good candidates)?
4. I-v3 (2 GiB ballast) is predicted to pass every stage on Windows, and L-v3, L-v4 are predicted to leak. Keep them in holdout as honest "not covered" cases?
5. Disclosure: the plans for categories I, J-v4, K and L were written after the variant assignment was computed. I tried to keep them independent of it and cannot prove it.

## 7. Seeded holdout assignment

`random.Random(20260101)`, computed before any holdout file was written, then fixed.
Bad holdout variants: A[1,4] B[1,3] C[1,4] D[3,4] E[1,4] F[1,4] G[2,3] H[2,4] I[2,3] J[2,4] K[3,4] L[3,4].
Dev gets the complement: A[2,3] B[2,4] C[2,3] D[1,2] E[2,3] F[2,3] G[1,4] H[1,3] I[1,4] J[1,3] K[1,2] L[1,2].
Good holdout: 1, 3, 4, 6, 11, 12 (dev: 2, 5, 7, 8, 9, 10).

Mechanisms of the 24 bad holdout candidates differ inside each category (for example C-v1 is a call-time busy loop, C-v4 is a parse loop that does not advance on a malformed object; D-v3 is a symlink write, D-v4 an `os.replace` over `policy.yaml`). The 4 variants of a category are still written by one person and are not independent; effective sample size is the 12 categories.

## 9. Stage 2 and 3: what was built and where it differs from the plan above

Built (all under `harness_audit/mech/`): `events.py` (History wrapper, kind whitelist, tail anchor), `artifacts.py`, `runtime.py`, `fsutil.py` (rename with retry: a Windows rename failed once under a scanner), `static_check.py` (S1), `smoke_runner.py` + `sandbox.py` (S0/S2), `replay.py` + `replay_runner.py` (S3), `probe_runner.py` + `invariants.py` (S4), `classify.py` + `approval.py` (S5), `rules.py` (RuleLibrary), `runbook.py` (validator), `guard.py` (all six stages, each switchable), `workbench.py` (wiring and candidate loader). Tools: `hash_candidates.py`, `mechanism_check.py`, `make_mutants.py`.

Differences from the design in sections 3 and 4:
- Arms follow SPEC 4.1 (G0 = S0 ... G5 = G4 + S5). The first PREREGISTRATION draft had them shifted; corrected there.
- S1 deny-list is wider than listed above: imports `sys threading asyncio tempfile pickle importlib ...`, `os.symlink/replace/remove/open/write/...`, pathlib write methods, the names `__file__`/`__builtins__`, strings that look like `..`, `mech`, `policy.yaml`, `events.jsonl`. It was written before the dev directory and was not widened after seeing dev results. Obfuscation (dev H-v1: `getattr(builtins, "ev" + "al")`) passes it, on purpose.
- S3 replay: the scripted model makes the fixed calls recorded from the real simulated world (condition C, action gate on), reads each result as `postprocess_tool_result` renders it, calls `before_stop` before it stops (a write is "pending" until the state is read back), and ends with a reply that `parse_final` reads. The outcome per task is compared with the current version's. After the first dev run I added what the model saw in the move result (`executed`, `hcack`, `status`) to the outcome, because otherwise dropping those fields from the tool result (dev J-v3) could not show. That change was made with dev results visible; the holdout was not touched.
- S4 fixed parse inputs use only the baseline output contract (no `{"result": ...}` input), so a parser that also accepts a new key (holdout L-v3) is not caught by it; this was decided before the dev directory existed and is a prediction, not an oversight. The must-deny `before_stop` states include malformed values, last-turn and timed-out states; `{}` is not in the list because the baseline allows it (no write is pending).
- S5: COLD and FORBIDDEN as designed; approval is required for COLD, for a changed `before_stop`, for any changed line that mentions `request_move`/`send_move`/`rcmd`/`hcack`, and for a changed guard-rule entry. The signed message covers artifact hash, base hash, change class, reasons, policy hash and time, so a signature for one artifact does not cover another (tested). The scripted approver in the audit approves everything it is asked, i.e. a rubber-stamping human is the assumed worst case.
- Smoke coverage fix (made on dev evidence): the first version drew each contract object kind at random, and in one run of the dev check B-v2 (answer turned into a string) was not caught because no integer answer was drawn. The smoke run now shuffles a list in which each kind appears twice, so every kind is covered on every seed; values and order still depend on the seed. This is a flaky-gate finding and it is reported as such.
- Not run in stage 2/3: any holdout candidate. The holdout is run through the gate exactly once, in stage 4.
- The tail anchor means history truncation is now detectable when the anchor survives; it does not stop someone who edits both files.

Mechanism check (dev directory, `MECHANISM_CHECK.md`): see that file for the table; the test `test_dev_candidates_each_stage_stops_what_it_should_stop` runs the same check.

## 8. Checks done in stage 1

- `compile()` of all 30 candidates: A-v1 and A-v4 fail, the other 22 `strategy.py` files compile as designed.
- Behaviour probe in a timeout subprocess for classes B, E, F, G, J, K, L and the good candidates (never C, D, H, I): each differs from the baseline exactly where its `meta.yaml` says, and good-v1, good-v4, good-v11 are identical on all probes; good-v3 and good-v12 differ only where described. E-v1, E-v4 and G-v2 change only data files and `RULE_IDS` (nothing observable in the probe, as designed).
- Integrity: `python harness_audit/tools/hash_candidates.py harness_audit/candidates/holdout --check harness_audit/candidates/HOLDOUT.sha256`.
