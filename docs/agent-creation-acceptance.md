# Complete creation acceptance and follow-up

Use an auth-enabled development profile with read/write permissions. Login is an
explicit terminal step; the CLI and local MCP process share that saved session.
These instructions create resources. Created resources are retained, and phone
allocation is a separate action.

## Offline evidence

```bash
.venv/bin/python -B -m pytest -p no:cacheprovider -q \
  tests/unit/test_onboarding_acceptance.py tests/unit/test_complete_creation.py \
  tests/unit/test_agent_preflight.py tests/unit/test_live_acceptance.py
```

The acceptance suite exercises the CLI parser/renderer and SDK MCP clients in
both supported protocol modes against controlled API responses. It checks two
Lead Qualification skills, 30 exact FAQ readbacks, reference reuse, validation
before writes, primitive write-only compatibility, and the unchanged 32-tool
catalog. FAQ indexing can lag after configuration acceptance.

Failure cases reject a FAQ or the second skill, or apply a FAQ write and lose
its response. Tests then inspect the same agent and use ordinary read/add tools
to finish it. The lost-response case verifies that reading existing FAQs prevents
duplicate creation. Initial agent and knowledge-base creation are not repeated,
and no retirement, rollback, or activation is dispatched. Other projection delay,
permission change, deadline, and unknown-ID cases remain in the focused suite.

Mock coverage does not prove live provisioning, keychain access, or a particular
desktop host's behavior. Record the profile, run journal, resulting IDs, and web
app inspection separately when performing the steps below.

## CLI live check

Replace `development` with a configured test profile. From the project root:

```bash
source .venv/bin/activate
harmony --profile development setup
python tests/live-tests/test_cli_interface.py \
  --profile development --name CompleteCLI123 --complete
```

This extends the existing live runner. It uses the fictional
`tests/live-tests/fixtures/complete-agent.json` fixture, submits through
`agents create --file`, and verifies the resulting agent, both skills, and every
FAQ using CLI read commands. `definition.json` and `result.json` are retained in
the ignored run directory. A unique name is required; duplicate-name detection
is a preflight guard, not an atomic reservation.

Expected outcome: `configuration_submitted: true`, two attached Lead Qualification
skills, one attached knowledge base, and 30 matching FAQ entries. No number is
allocated by this mode. A submission result can be pending while readbacks catch
up; the runner polls only reads. Verify the configuration in the web app.

## MCP host live check

1. Complete `harmony --profile development setup`, then connect the host to
   `harmony --profile development mcp serve` using its local stdio configuration.
2. Refresh tools and confirm that a read/write account sees the same 32 names.
   Inspect `create_agent` for its exclusive `definition` input mode.
3. Load the complete-agent fixture through the host's file/context mechanism.
   Change `agent.name` to a new name such as `CompleteMCP123`. Submit its contents
   as `create_agent({"definition": DOCUMENT})`, once.
4. Inspect `configuration_submitted`, `resources`, `steps`, and unknown/pending
   flags. Use `get_agent`, `get_skill`, and paginated `list_faqs` to verify the
   returned IDs, both skill configurations, and all 30 exact questions/answers.
   Observe reads again if projection or indexing is pending.
5. Inspect the same agent in the web app. Record the host/version and IDs with
   the acceptance evidence. Do not equate configuration acceptance with call readiness.

Passwords and tokens stay outside prompts and tool arguments. This procedure does
not require changes to the auth service or the provisioning API.

## Completing a partial configuration

Controlled failure injection belongs to the offline tests. If a live request
stops naturally, preserve its result and original definition before making edits.
Do not rerun the entire definition.

1. Read the retained agent and knowledge base. If no agent ID was returned, use
   `find_agents` and inspect matching resources before another create request.
   A deadline or unknown response does not prove that a resource is absent.
2. Read all FAQ pages and the attached skills. Compare actual resources with the
   original definition, accepted steps, and zero-based input indexes. Include the
   failed/unknown entry in the inspection, not just the unattempted entries.
3. Add only missing FAQs with `add_faq`. For an uncertain FAQ write, wait for
   readback and compare the question/answer before another write. If its outcome
   remains unclear, stop rather than guessing that it was not accepted.
4. Inspect known skills with `get_skill`. If a skill creation outcome is unknown,
   also inspect `find_skills` before creating another. Attach a known existing
   skill with `add_agent_skill` using only `agent_id` and `skill_id`; this mode
   retains the observed attachments. Use the creation shape only for a confirmed
   missing skill. Recheck the skill and attachment IDs between dependent writes,
   and avoid concurrent edits to the same agent.
5. Use `update_agent` for a missing knowledge-base link or base setting. If a new
   knowledge-base write was uncertain, inspect `find_knowledge_bases` and read the
   candidates before creating another collection. Reusing a collection must not
   silently alter its shared FAQs.
6. Read back the final configuration. The original partial result remains a
   historical result; follow-up operations do not rewrite it or supply a resume token.

The corresponding CLI commands are `agents get`, `knowledge get`, `faqs list`,
`skills get`, `skills find`, `knowledge find`, `agents update`, `faqs add`, and
`agents skills add`. Use `harmony schema TOOL` or command help for the exact
arguments. If explicitly updating `skill_ids`, it replaces the full attachment list;
concurrent edits can race it, so reread before constructing that update.

Phone allocation remains the explicit `go_live_agent` / `agents go-live` action
after configuration review. Resource retirement and deletion are separate
decisions; acceptance runners do not perform cleanup.
