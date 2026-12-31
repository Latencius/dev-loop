# dev-loop

**Reproduce the bug. Fix it. Keep the check.**

`$dev-loop` is a Codex skill that turns a bug report into a repeatable set of local tests. Codex reproduces the bug, edits the implementation, and checks the fix. A small Python runner records what passed, so the next session can pick up where the last one stopped.

Use Python 3.9+ on Windows, Linux or macOS. The runner uses the Python standard library. JavaScript checks need Node.js with the built-in test runner. Jest checks also need the project's local Jest installation.

| Host | Test isolation |
| --- | --- |
| Windows 10/11 | Windows AppContainer, Job Objects and `icacls.exe`. Use a local NTFS temporary directory, a standard CPython installation and native Node.js 24 for JavaScript. No WSL is needed. |
| Linux | `libseccomp.so.2` and either Landlock ABI 3+ or Bubblewrap with user namespaces enabled. On Debian or Ubuntu, install `libseccomp2` and `bubblewrap`. |
| macOS | The system `/usr/bin/sandbox-exec` utility. |

Only run trusted tests. If isolation is unavailable, the check is blocked. See [platform details](skills/dev-loop/references/plan.md#platform-details) for filesystem access and troubleshooting.

## Try it without Codex

A customer orders three items and gets charged for one. Can you fix the subtotal without rerunning the shipping tests?

From the repository root, run `python3 examples/demo.py` on Linux or macOS. In Windows PowerShell use `py -3 examples/demo.py` or `python examples/demo.py` with Python 3 on PATH.

```text
Run            Price       Shipping    Checkout
Bug            failed      passed      waiting
Fix            passed      cached      passed
New session    cached      cached      cached

4 tests passed. The price tests stayed unchanged.
```

The [demo](examples/demo.py) introduces the bug in a temporary copy of a cart, runs real tests, then restores the correct implementation. It needs no API key and leaves your checkout untouched.

The [cart plan](examples/cart/plan.json) has three checks. Pricing and shipping can run independently. Checkout needs both to pass.

```mermaid
flowchart LR
    price[Price] --> checkout[Checkout]
    shipping[Shipping] --> checkout
```

Changing `price.py` invalidates the price result and the checkout result that depends on it. The shipping inputs stay the same, so the runner reuses that result. On the third run it loads the saved plan in a new process.

## Install in Codex

From a checkout of the version you want, ask Codex to install the [skill folder](skills/dev-loop). Use this prompt.

```text
Install the local skills/dev-loop folder into my Codex skills directory.
Preserve any existing customizations.
```

The default destination is `~/.codex/skills/dev-loop` or `$HOME\.codex\skills\dev-loop` in PowerShell. A custom `CODEX_HOME` replaces the `.codex` directory.

On your next turn, try a request like this in a trusted project.

```text
Use $dev-loop to reproduce the cart bug where three items cost the same as one.
Fix it, keep the regression test, and tell me which checks ran and which were reused.
```

Codex can start with one existing test. It adds dependencies when a later check requires an earlier result. The runner executes the checks in sequence. All edits happen in your current Codex session. The runner starts no other agents or background jobs.

## Run a plan directly

From the cloned repository, preview the cart plan, run it, and look up the saved profile.

```sh
LOOP=skills/dev-loop/scripts/devloop.py
ROOT=examples/cart
python3 "$LOOP" plan --root "$ROOT" --plan "$ROOT/plan.json"
python3 "$LOOP" run --root "$ROOT" --plan "$ROOT/plan.json"
python3 "$LOOP" list --root "$ROOT"
python3 "$LOOP" run --root "$ROOT" --profile cart-total --json
```

In PowerShell, the same commands work with Windows paths.

```powershell
$Loop = 'skills/dev-loop/scripts/devloop.py'
$Root = 'examples/cart'
$Plan = Join-Path $Root 'plan.json'
py -3 $Loop plan --root $Root --plan $Plan
py -3 $Loop run --root $Root --plan $Plan
py -3 $Loop list --root $Root
py -3 $Loop run --root $Root --profile cart-total --json
```

- **Reuse depends on the inputs you declare.** Include imported code, fixtures, configuration, and lockfiles. Missing dependencies can leave a stale result.
- **Failures have a stopping point.** Unchanged failures stay cached. Three failed attempts exhaust a check by default. Editing a failing test pauses the run for review.
- **History stays local.** Each project has its own state under `${CODEX_HOME:-$HOME/.codex}/dev-loop/v1/`. The `lessons` command shows previous failures that passed with the same tests. Reports omit raw test output.
- **Use trusted tests.** Test processes receive `TZ=UTC`, a temporary home and a reduced environment. Each platform restricts network access and prevents tests from editing the checkout. Tests can still read local files.

See the [plan guide](skills/dev-loop/references/plan.md) for Python `unittest`, Node.js, Jest, recovery flags, and exit codes. Read the [skill instructions](skills/dev-loop/SKILL.md) to see what Codex does during a repair.

## Test the runner

Use the prerequisites above. The suite runs with Node.js 24 on Windows and Node.js 22 or 24 on Linux and macOS. In PowerShell replace `python3` with `py -3`. To include the Jest integration test, set `DEV_LOOP_JEST_MODULES` to a disposable `node_modules` directory containing Jest. The suite skips that test if the variable is unset.

```sh
python3 -B -m unittest discover -s tests/unit
python3 -B tests/test_acceptance.py
```

## License

[MIT](LICENSE) © 2026 Latencius
