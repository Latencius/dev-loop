# Writing a verification plan

Start with one observable behavior and the smallest test that exercises it. Inspect the imports, fixtures, setup, and configuration that can change the result. Save the plan as JSON outside the target project unless the user wants it checked in.

## A minimal plan

For a Node.js project with `src/price.js` and `test/price.test.js`, a single node is enough.

```json
{
  "id": "cart-subtotal",
  "goal": "Multiply the unit price by the quantity",
  "nodes": [
    {
      "id": "price",
      "label": "Line subtotal",
      "kind": "node",
      "inputs": ["src/price.js"],
      "tests": ["test/price.test.js"],
      "hint": "Check the subtotal for quantities greater than one."
    }
  ]
}
```

Set `ROOT` to the project directory, `LOOP` to the installed `scripts/devloop.py`, and `PLAN` to your JSON file. Previewing a plan reads inputs without running tests or saving state.

```sh
python3 "$LOOP" plan --root "$ROOT" --plan "$PLAN"
python3 "$LOOP" run --root "$ROOT" --plan "$PLAN" --json
python3 "$LOOP" list --root "$ROOT"
python3 "$LOOP" lessons --root "$ROOT" --profile cart-subtotal
```

A fully passing run saves the plan as a profile for that project path. To try an edited plan, use `--plan` again. A saved `--profile` refers to the last version that passed. Check the current results before relying on earlier reports.

Use UTF-8 JSON, with or without a byte order mark. Use `/` in relative paths on every OS. Keep drive letters, UNC paths, device names, `..` and Windows alternate data streams out of plan entries. CLI arguments such as `--root`, `--plan` and `--store` accept native paths. In PowerShell replace `python3` with `py -3`.

## Adding dependencies

Each node needs an `id`, `label`, `kind`, `inputs`, `tests`, and a `hint` that points to the likely place to investigate. Node and plan IDs start with a lowercase letter and use up to 48 lowercase letters, digits, and hyphens. Give a different goal its own plan ID.

- `inputs` lists implementation files or directories relative to `ROOT`. Include imported code and test helpers. Put configuration or lockfiles that affect every node in the plan's `shared` array. An optional node `exclude` lists specific root-relative files to omit when walking input directories.
- `tests` is relative to the node's `cwd`, which defaults to the project root. Use one directory containing `test*.py` for `unittest`. For `node` and `jest`, list test files such as `price.test.js` or `cart.spec.tsx`. Jest also supports `required`, an array of substrings that must appear in passing test names. Select files the installed runtime can actually load.
- `needs` lists the IDs that must pass first. For example, `"needs": ["price", "shipping"]` makes checkout wait for both branches. Nodes run sequentially in dependency order. Independent branches can still run after a failure. The runner rejects cycles, missing dependencies, and plans with more than 60 nodes.
- `outside` is a plan-level list of unverified areas, such as live payments. The report displays these limits.

**A missing input can leave a stale pass.** The runner fingerprints declared files, test code, the node definition, upstream fingerprints, and selected runtime metadata. It does not infer imports or track every environment change. Hidden files, installed packages, and bytecode are excluded from directory scans. Include non-Python fixtures explicitly for `unittest`. If the environment changed outside these inputs, verify with a fresh `--store` outside the project. For routine edits, keep the same store.

## Recovering a run

The `run` command returns 0 for a pass, 1 for failed tests, 2 for a blocked check or invalid plan, and 3 for an exhausted node. Empty suites, skipped tests, timeouts, and changes to declared inputs during a run cannot produce a pass. The report includes cached results in its test totals. Inspect `ran` and `reused` to distinguish them.

| Situation | Next action |
| --- | --- |
| A check failed | Inspect the failure, change the relevant implementation, then repeat the same command. Unchanged failures are cached. |
| The environment was repaired | Use `--retry ID` for an unsuccessful node when its inputs are unchanged. |
| Tests changed after failure | Inspect the diff against the original requirement. Use `--reviewed ID` only if the change preserves the check. Changed tests cannot establish a same-test recovery. |
| A node hit its attempt limit | Reassess the cause and change inputs before using `--resume ID`. Set `limit` (1–10 failures, default 3) and `timeout` (1–900 seconds, default 90) at the top level of the plan. Each node gets its own budget. |
| The installed build matters | Put `"expected": "android/2.0.0/42"` in the plan and pass `--observed android/2.0.0/42` only after confirming the actual value. A missing or mismatched observation blocks the run. `--expected` applies to a single invocation. Build information is supplied manually. |

## Local state and trust

The default directory is `${CODEX_HOME:-$HOME/.codex}/dev-loop/v1/<plan-id>-<project-hash>/`. Use the same `--store` with all commands if overriding it. State includes `report.md`, `last.json`, `state.json` with up to 60 run summaries and 12 recoveries per node, and `verified.json` after a successful plan. Stored plans and reports contain labels, paths, and hints. Keep secrets out of those fields. Raw test output is excluded from the saved records. `--verbose` can print up to 3,000 characters from a failing process to stderr.

## Platform details

Run trusted projects only. The runner accepts fixed test adapters and never installs dependencies or runs tests without isolation. Tests receive a temporary home, a reduced environment and `TZ=UTC`. Some Windows libraries use the system time zone regardless of this variable. Tests may read local files. Use the project's normal authorized verification separately for checks that need more access.

- **Windows** uses a temporary [AppContainer](https://learn.microsoft.com/windows/win32/secauthz/appcontainer-isolation) without network capabilities and a Job Object for process cleanup. Use a local NTFS project and temporary folder. Allow space for a read-only copy of the checkout, installed dependencies and the selected runtime. Temporary ACLs apply only to disposable files. Use a standard CPython installation and native Node.js 24 (`node.exe`). If AppContainer or `icacls.exe` is restricted by policy, run the Linux instructions inside a configured WSL2 distribution with that distribution's Python, Node.js and dependencies.
  - One CLI run shares its read-only copies across checks. Each test process gets a fresh writable temporary directory. The copy excludes VCS metadata, `.venv`, `.pytest_cache` and `__pycache__`. For a virtual environment, start the runner with its Python interpreter.
  - Top-level npm workspace links to packages inside the project are copied as ordinary directories. Other symlinks and junctions in the copied tree block the run, as do external package links. Use a local checkout and dependencies that meet these constraints.
  - The built-in Node.js adapter starts a separate process for each file under the same timeout. Jest runs in band. For Jest, a preload handles Windows access errors when `graceful-fs` resolves paths inside the read-only copy.
- **Linux** uses [Landlock](https://docs.kernel.org/userspace-api/landlock.html) ABI 3+ with seccomp, or [Bubblewrap](https://github.com/containers/bubblewrap) with seccomp on systems without that ABI. Install a recent `libseccomp.so.2`. If Bubblewrap is needed, its `bwrap` executable must be in `/usr/bin`, `/bin` or `/usr/local/bin` and the host must permit unprivileged namespaces. Some containers and CI hosts disable them. Do not disable host protections to run a check.
- **macOS** uses `/usr/bin/sandbox-exec` to restrict networking and writes to the project. It allows scratch files and denies reads of common credential paths.

After repairing a blocked environment, use `--retry ID` for that node. A failed sandbox launch never starts an unrestricted test process.
