# Manual live agent creation

These scripts create real resources and allocate a phone number in the selected
Harmony profile. Each runs the original Air Experts acceptance scenario: a new
agent, two Lead Qualification skills (General Intake and Comfort Club Discount
Program), a new knowledge base with 24 FAQs, and explicit go-live followed by
readiness verification. No resources are automatically removed.

Run from the project root after installing the locked development environment:

```bash
source .venv/bin/activate
harmony --profile production setup

python tests/live-tests/test_shared_interface.py \
  --profile production --name TestShared123

python tests/live-tests/test_cli_interface.py \
  --profile production --name TestCLI123
```

Use an appropriate development profile when available. Omitting `--profile`
uses the same profile selection as the CLI. An existing agent with the requested
name stops the run before new resources are created. Choose distinct names for
the two interfaces and for subsequent runs.

- `test_shared_interface.py` uses the saved `SessionManager`, `ProvisioningClient`,
  named shared operations, and the existing projection poller. It preserves the
  creation flow used before business CLI commands were added.
- `test_cli_interface.py` invokes `python -m harmony_client` in a subprocess for
  every API action, including auth verification and readiness reads. It sends
  operation arguments as JSON on stdin and reads `--json` result envelopes.
- `_agent_creation.py` shares the scenario and journaling, keeping both interfaces
  on the same configuration and resource creation order.
- `fixtures/air-experts.json` preserves the 24 FAQs and source URLs used in the
  original 2026-10-27 acceptance run. It is a reviewed static fixture; the scripts
  do not crawl the website or verify that membership benefits remain current.

Login stays explicit. The scripts reuse an existing session and permitted
refresh; they do not open a login browser or accept token flags.

`--timeout SECONDS` sets each projection deadline (default 90). Optional
`--output-dir PATH` changes the journal root. A unique run directory under
`tests/live-tests/runs/` is created by default; that directory is gitignored.

Results are saved after each response, with dispatch intent recorded beforehand.
The journal contains resource IDs, operation results, FAQ sources, observations,
and the final agent. Stdout prints a final JSON summary with the phone number;
progress and the journal location go to stderr. Shared and CLI runners exit 0
on success, 1 when stopped, and 130 on interruption.

If any step fails or has an unknown outcome, inspect its saved IDs and current
backend state. Use ordinary get/update/add commands to finish accepted work.
Writes are not retried, rolled back, or resumed by these scripts. A phone number
may already be allocated if the final readiness observation times out.

Successful completion verifies all 24 FAQ chunks are readable, both skill IDs
are attached, the knowledge base is linked, and the agent is fully configured
and ready for calls with an assigned endpoint. Verify it in the web app and
place a call manually; the scripts do not place calls.

These are explicit Python entry points, not automated pytest cases. Importing
them performs no work, and the normal offline suite remains scoped to
`tests/unit`.
