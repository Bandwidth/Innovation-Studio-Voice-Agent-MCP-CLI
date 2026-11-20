# Manual live agent creation

These scripts create real resources in the selected Harmony profile. Their default
mode allocates a phone number. Each uses the fictional Example Services fixture:
a new agent, two Lead Qualification skills (Service Callback and Discount Program
Enrollment), a new knowledge base with 30 FAQs, and explicit go-live followed by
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
- `fixtures/complete-agent.json` supplies the fictional company, 30 authored FAQs
  and two narrow three-question lead paths for both runner modes. No website is
  crawled and no real-business contact information is used.

Login stays explicit. The scripts reuse an existing session and permitted
refresh; they do not open a login browser or accept token flags.

`--timeout SECONDS` sets each projection deadline (default 90). Optional
`--output-dir PATH` changes the journal root. A unique run directory under
`tests/live-tests/runs/` is created by default; that directory is gitignored.
Use fictional business details in committed fixtures. Keep journals out of source
archives and public refs, including stash refs and copies of local Git storage.

Results are saved after each response, with dispatch intent recorded beforehand.
The journal contains resource IDs, operation results, fixture content, observations,
and the final agent. Stdout prints a final JSON summary with the phone number;
progress and the journal location go to stderr. Shared and CLI runners exit 0
on success, 1 when stopped, and 130 on interruption.

If any step fails or has an unknown outcome, inspect its saved IDs and current
backend state. Use ordinary get/update/add commands to finish accepted work.
Writes are not retried, rolled back, or resumed by these scripts. A phone number
may already be allocated if the final readiness observation times out.

Successful completion verifies all 30 FAQ chunks are readable, both skill IDs
are attached, the knowledge base is linked, and the agent is fully configured
and ready for calls with an assigned endpoint. Verify it in the web app and
place a call manually; the scripts do not place calls.

These are explicit Python entry points, not automated pytest cases. Importing
them performs no work, and the normal offline suite remains scoped to
`tests/unit`.

## Complete-definition acceptance

Use `--complete` on either existing runner to submit one complete-definition
creation request instead of composing primitive creation calls:

```bash
python tests/live-tests/test_cli_interface.py \
  --profile development --name CompleteCLI123 --complete

python tests/live-tests/test_shared_interface.py \
  --profile development --name CompleteShared123 --complete
```

Choose a configured profile and sign in explicitly using `harmony setup` first.
Use distinct names. This mode creates real resources but **does not allocate a
number or activate the agent**. The legacy default mode continues to do both.

The same `fixtures/complete-agent.json` fixture drives primitive and complete
creation, plus offline CLI/MCP acceptance tests. It requires no website crawling. The runner saves the
named document as `definition.json` beside its existing journal, checks for a
duplicate name, submits once, and retains partial results/known IDs before stopping
on failure. There is no automatic recovery or cleanup.

After full acceptance, the runner observes both skill configurations and exact
FAQ questions/answers by returned IDs, then checks the agent name and attachments.
Readback polling uses `--timeout` (90 seconds by default). Complete creation itself
has a five-minute shared workflow deadline; the CLI subprocess permits six minutes
to return the structured result. A timeout does not authorize repeating creation.

The final JSON reports configuration acceptance, IDs, 30 FAQs, and
`activation_requested: false`. Inspect the agent in the web app. Call testing
requires a separate explicit go-live request.

For MCP host acceptance and ordinary-tool follow-up after partial results, see
[Complete creation acceptance](agent-creation-acceptance.md).
