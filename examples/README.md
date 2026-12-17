# Examples

| File | Shows | Calls a model? |
| --- | --- | --- |
| [minimal_host.py](minimal_host.py) | One turn with a stand-in model. Shows help and pre-run questions locally. | No |
| [soulacp_host.py](soulacp_host.py) | One turn through an optional SoulACP session. The conversation ID is both SoulRun's `session_id` and the session's `user_id`. | Yes, for a model turn; charges may apply |

## Try the local example first

Install SoulRun in the interpreter that will run the script. The scripts are in the source checkout, not
installed as console commands. From the repository root, set the examples path **before** changing to an
isolated agent folder. Replace the placeholder with a folder containing a trusted `aiap/` or `aisp/` program.
Use a private UTF-8 `message.txt` with a synthetic request. Do not enter sensitive text in the shell.

Bash:

```bash
EXAMPLES="$PWD/examples"
cd "<agent-folder>" || exit 1
python -m soulrun --doctor
```

PowerShell:

```powershell
$examples = (Resolve-Path -LiteralPath .\examples -ErrorAction Stop).Path
Set-Location -LiteralPath "<agent-folder>" -ErrorAction Stop
python -m soulrun --doctor
```

Resolve failures and review warnings first. In either shell, run the first command for help and the second
to prepare one test turn. The stand-in does not execute the program to completion.

```bash
python "$EXAMPLES/minimal_host.py"
python "$EXAMPLES/minimal_host.py" message.txt
```

Bash also accepts `python "$EXAMPLES/minimal_host.py" - < message.txt` as an alternative to the file
argument. Do not run both forms to retry a turn.

## Optional: connect a model

This separate example needs SoulACP, a configured model CLI, and permission to use it. Choose an available
model in your own environment. Use a distinct conversation so the local example's run is not resumed.

```bash
python "$EXAMPLES/soulacp_host.py" --provider claude --model claude-acp/sonnet --conversation demo-acp message.txt
```

## Display and answer a question

Blank input prints local help without querying a model. Both examples print the expanded reply and flush stdout
**before** `host.after_turn` can mark a menu delivered. They pass `response_persisted=False` because neither
saves a transcript. These small examples reserve `⟦engine:` for engine references: if the marker remains
after expansion they stop rather than claim delivery. A real UI must await its own delivery result;
writing to stdout is not a browser receipt.

For a model reply, the host sends the opening instruction, the turn text and the user's words to the model.
A pre-run question (`ctx.doubt`) is different: display it locally and follow the selected option's action.
For a gate **inside a run**, wait for the person's answer to this specific question. A missing receipt
leaves a free-text question pending. Do not auto-resubmit a rejected reply or reuse it as confirmation.

For a host-owned preview and a versioned question, `minimal_host.show_bound_menu` illustrates a
separate path. Use it **instead of** recording a model reply for the same menu. Serialize the
turn, supply the current pause's run directory, question ID and immutable public reference,
and rebuild the entire preview and terms from trusted records on each call. Confirm output
only after the terminal has actually shown that page. If either observation is unavailable,
stop; never infer delivery from an answer, a model claim, a pipe or an exit code.
This example uses bundled engine internals, not a new SDK or CLI interface.

For example, if step 1 has passed, step 2 asks for confirmation and step 3 depends on it,
pause with `done: ["step1"]` and `remaining: ["step2", "step3"]`. Asking is not an answer.
Do not take the success skeleton's default list of completed steps as evidence.

The scripts read the file themselves and pass text to the SDK. They do not move the file as the
SoulRun CLI normally does. If a gate is waiting, put the human's actual answer in a private file
and use the same agent directory and conversation ID. Never treat the ID as authentication.

- `minimal_host.py` uses the fixed ID `example` on the command line. Use a separate agent directory
  for an unrelated demo.
- `soulacp_host.py` defaults to the same ID. The example above uses `--conversation demo-acp`
  to avoid resuming the other example's work. Nonblank input opens a SoulACP session. A pre-run
  question is displayed locally; a model query may consume quota. SoulACP is optional and not
  installed by SoulRun.
- Neither example reports sub-agents through the sub-agent doors of `soulrun.host` (see the README's
  [For Hosts](../README.md#for-hosts)), so both tell the engine that their model starts none
  (`host_tools={"agent": False}`), whatever the provider. Inline execution is possible only where allowed;
  a native AISP entry requiring an agent can be refused. This flag is not a sandbox preventing a
  model CLI's own tools. A host managing sub-agents reports their real events; those reports remain diagnostic
  and do not prove original-child identity or replace explicit human authorization.
- `tests/test_examples.py` runs `minimal_host.py` as a program and drives `soulacp_host.one_turn` with a stand-in
  session, and `soulacp_host`'s program entry with a stand-in for SoulACP; no test calls a model.

How SoulBot's agents and host are wired to SoulRun is described in
[docs/guide/02-soulbot-integration.md](../docs/guide/02-soulbot-integration.md).

The model name above is an example identifier, not evidence of availability or qualification. Use a provider's
actual installed model list, normal authentication and explicitly approved permissions. Do not copy authentication
files into the agent or source tree. Input files, run data and provider logs can contain private text; protect them
and use synthetic material for public examples. Shell commands used to create input can retain their contents in
history even though SoulRun itself reads a file. See [SECURITY.md](../SECURITY.md).

The example commands marked `bash` use Bash input redirection; on PowerShell prefer the message-file argument
rather than `<`, and use `&` before a quoted executable path. See [INSTALL.md](../INSTALL.md#31-powershell与解释器选择).
These example hosts are not a claim that a production framework or every provider has passed real-model acceptance.
