# Test ownership

Run the offline suite from the repository root after installing development dependencies:

```sh
.venv/bin/python -m pytest tests/unit
```

Live account checks are opt-in scripts under [live-tests/](live-tests/README.md).
They are not collected by the default suite and require separate authorization
for account writes.

## Where checks belong

| Concern | Owning tests |
| --- | --- |
| Public provenance, private export records and reference-source drift | `test_contract_provenance.py` |
| HTTP status/transport failures, retries, mutation uncertainty | `test_api_client.py` |
| Projection predicates, timeouts, ordering | `test_polling.py` |
| OAuth browser/device login, client selection, callback, sessions, refresh, native credential stores | `test_auth.py`, `test_device_auth.py`, `test_login_modes.py`, `test_auth_cli.py`, `test_sessions.py`, `test_linux_keyring.py` |
| Fixed tool inventory, schemas, permissions, SDK and stdio behavior | `test_mcp_tools.py`, `test_mcp_security_boundaries.py` |
| All 32 CLI command mappings and argument forwarding | `test_cli_mappings.py` |
| Domain requests, composed workflows and their recovery paths | Operation/workflow suites, `test_complete_creation.py` |
| Complete user flows across CLI and MCP | `test_onboarding_acceptance.py` |
| Installation, wheel/source packaging, frozen runtime artifacts | First-install, runtime-build and runtime-archive suites; `scripts/check_package.py` |
| Plugin manifest resolution, download/cache failures, concurrency and process behavior | `test_plugin_bootstrap.py`; `scripts/check_plugin.py` checks the real native artifact |

Shared fixtures live in `unit/helpers.py` and `unit/auth_helpers.py`. Do not
import fixtures from another test module. Keep SDK imports local to shared
helpers when ordinary HTTP tests do not need them.

## Adding coverage

- Exercise business rules through the shared operation once. Add an adapter check
  when CLI parsing, MCP serialization, permission checks, or protocol behavior
  creates a distinct risk.
- Keep every command's forwarding check and every tool's catalog/schema check.
  Sample shared help rendering and schema-export plumbing rather than repeating
  the same assertions for all commands.
- Parameterize distinct branches and regression cases. Avoid multiplying
  independent dimensions such as every failure type by every adapter.
- Small static security input corpora may share a guard-focused test with a clear
  assertion label for each row. Keep distinct permission, token, concurrency,
  cancellation and native-store failure paths independently testable.
- Put regressions in the suite that owns the behavior rather than accumulating
  a separate audit-history suite.

Coverage comparisons help detect lost exercised code; unchanged line/branch
coverage does not prove that every removed assertion was redundant. Review the
behavior and assertions as well as the collected case count.


Claude ZIP packaging/promotion checks live in `test_runtime_archives.py` and
`test_release_delivery.py`. They cover per-platform root `.mcp.json`, native pins,
setup prompt sidecars, source/payload drift and exact reviewed publication. The
native workflow also runs the existing installer checker through the extracted
ZIP for cold install, cached restart and stdio. Manual app acceptance uses
`scripts/plugin-acceptance.md`; a packaging check does not prove browser login.
