# 4. A plain append-only log, without a hash chain

Accepted, 2026-12-24.

**Problem.** Should the record of decisions be tamper-evident?

**Alternatives.** A hash chain, signed receipts, a database, a remote log.

**Solution.** One JSON Lines file per run, appended under a lock before the call runs, readable by its owner only. If the line cannot be written, the call is denied.

**Evidence.** Whoever can edit the file runs as the same user, so they can recompute an unkeyed chain, or read a key stored beside it. The chain would show accidents only. In the latency test 1,000 of 1,000 calls were recorded, at 711 bytes each.

**Trade-offs.** The log is a record, not proof against someone with access to the account.

**Impact.** `RunStore.append`.

**Migration.** Every line has `"v": 1`.

**Rollback.** If proof is ever needed, send lines to a machine the agent cannot write to. That adds a reader and changes nothing here.
