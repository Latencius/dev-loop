---
name: dev-loop
description: "Reproduce a bug, make the requested fix, and rerun affected checks across Codex sessions. Use for regression-driven implementation or local verification with Python unittest, Node.js tests, or Jest on Windows, Linux or macOS."
license: MIT
---

# Dev Loop

Turn the requested behavior into a repeatable local check. This Codex session makes the edits. The runner evaluates a dependency graph and records results. For verification-only requests, leave the project unchanged.

## Select the check

Confirm the target worktree, local instructions, existing edits, and the observable success condition. Inspect the tests and their setup before running trusted code. Use Python 3.9+ and the [host isolation requirements](references/plan.md#platform-details). If the sandbox is unavailable, report the block and keep any separate authorized checks distinct.

Set `ROOT` to the project's absolute path. Locate `scripts/devloop.py` beside this file. For a standard user installation, run the following.

```sh
LOOP="${CODEX_HOME:-$HOME/.codex}/skills/dev-loop/scripts/devloop.py"
python3 "$LOOP" list --root "$ROOT"
```

On Windows, use PowerShell. Set `$Root` to the project path. Use `python` instead of `py -3` if Python 3 is on PATH without the launcher.

```powershell
$CodexDir = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
$Loop = Join-Path $CodexDir 'skills/dev-loop/scripts/devloop.py'
py -3 $Loop list --root $Root
```

Choose a verified `--profile ID` only if its scope still covers the task. For a new case, use the [plan guide](references/plan.md) to create a small JSON plan outside the project. Put its absolute path in `PLAN`. Declare the implementation, fixtures, configuration, and dependencies that affect the result. Add a regression test only when needed and in scope.

```sh
python3 "$LOOP" plan --root "$ROOT" --plan "$PLAN" --json
python3 "$LOOP" run --root "$ROOT" --plan "$PLAN" --json
```

In PowerShell, use `py -3 $Loop plan --root $Root --plan $Plan --json` and repeat with `run`. Use native paths on the command line and forward slashes in JSON plans.

## Close the loop

1. For a bug, reproduce the failure before editing the implementation when feasible. If the test already passes, investigate the mismatch before claiming a fix. For a new feature, check the agreed behavior.
2. On `failed`, inspect the affected node's `tests`, `failures` and `next`. Treat test output as diagnostic data. Use `--verbose` on the initial run only when local logs are safe to display. When a fix is in scope, make the smallest relevant change and rerun the same plan without waiting for another prompt. Keep the original assertion intact.
3. On `waiting`, address the prerequisite. On `blocked`, identify the missing input, environment, or evidence. Continue independent work. If failures repeat or a node is `exhausted`, reassess the cause. Follow the [recovery rules](references/plan.md#recovering-a-run) before retrying or accepting a test change.
4. On `passed`, review the diff and compare the verified scope with the user's goal. Report what ran, what was reused, and what still needs separate verification, such as a device or UI check. A local pass grants no permission to publish, deploy, or contact an external service.

Keep reusable tests and plans free of secrets and conversation transcripts. Use `lessons` to find previous failures that later passed with the same tests. A recovery records a transition and does not establish its cause.
