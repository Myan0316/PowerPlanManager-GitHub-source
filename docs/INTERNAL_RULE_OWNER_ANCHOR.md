# Local rule ownership anchor (internal, unwired)

The read-only port does not run on startup and is not connected to the desktop UI, CLI or MCP. It never creates a registry key, opens a write handle, flushes the registry, edits a journal or enables a writer. Its classifications are evidence only.

## Anchor and scope

- The reserved value is `HKCU\Software\PowerPlanManager\RuleJournalOwnershipV2\Record`. The port opens the key with `KEY_QUERY_VALUE` only and reads at most 512 bytes into a fixed buffer. Only a key-open “not found” means missing; an existing key without the expected value is invalid. Errors such as access denied or a deleted key during the query are unavailable, not missing.
- The proposed version 2 schema is a UTF-8 JSON object stored as `REG_BINARY`: version, phase, opaque owner ID, opaque profile binding and exact genesis revision. Provisioning has no genesis revision yet. Identifiers, paths and raw registry data are not part of the classification result.
- A future trusted desktop adapter must resolve the real current user's native LocalAppData known folder, open the fixed app directory, verify the final local path and acceptable directory type, and bind that directory to the authenticated Windows user. It must not derive that binding from a supplied path, environment string, sample ID, or a hash read back from the anchor itself. Tests use explicit injected evidence, not a real profile.
- Registry, marker and journal agreement would protect against accidental file removal, unrelated-profile copies and torn local changes. This is not an authenticity guarantee against the same Windows user, administrator, full-profile rollback or outside power writers.

## Classifications

| Evidence | Classification |
| --- | --- |
| Anchor and both artifacts read successfully as absent | Ordinary legacy default; no proof of first installation and no multi-rule authority |
| History exists without its independent anchor, including v1 | Unowned history; no import, replacement or acknowledgment |
| Profile unavailable, foreign ownership, corrupt or contradictory state | Evidence unavailable or conflicting; no recovery authority |
| Durable provisioning reservation, before or after either file appears | Incomplete provisioning; never finalize implicitly |
| Enrolled, still unarmed, marker matches and exact original genesis journal is present | Owned unarmed genesis; a future startup policy may retain ordinary legacy defaults |
| Enrolled anchor survives loss of either or both files | Owned history missing; never infer virgin history |
| Ever eligible with matched artifacts | Explicit review required, even if a historical target equals the live plan; never report success or release another gate |

If the independent anchor and both files are all removed, those absences are indistinguishable from ordinary defaults. This is not a recovery route.

Future enrollment would be separate, explicitly approved and still unarmed: durable reservation, create-only marker and genesis, exact read-back, then durable enrolled state. A later, separately approved feature would commit ever-eligible before any possible rule write. A future local acknowledgment may record the current baseline without changing the Windows plan, replaying an old intent, or starting automation. None of those operations are provided here.
