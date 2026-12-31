# dev-loop

[![Platform checks](https://github.com/Latencius/dev-loop/actions/workflows/platforms.yml/badge.svg?branch=main)](https://github.com/Latencius/dev-loop/actions/workflows/platforms.yml?query=branch%3Amain)

**Reproduce a bug, fix it, and rerun only the affected checks.**

`$dev-loop` is a Codex skill for **Windows, Linux, and macOS**. Codex writes or selects a regression test, reproduces the failure, and edits the implementation. A local Python runner tracks which checks depend on which files. When you start a new session, it can reuse results for unchanged inputs.

The runner supports Python `unittest`, the built-in Node.js test runner, and Jest. [Try the cart demo](#try-the-cart-demo) to see what gets rerun after a fix.

## Install in Codex

Check the [requirements](#requirements) for your OS, then paste this into Codex.

```text
Use $skill-installer to install https://github.com/Latencius/dev-loop/tree/main/skills/dev-loop
```

The installer places [the skill](skills/dev-loop) in `~/.codex/skills/dev-loop` by default. In PowerShell, that is `$HOME\.codex\skills\dev-loop`. If you set `CODEX_HOME`, the installer uses its `skills` directory. The installer stops if the directory already exists. Preserve local changes when updating an existing copy.

On your next turn, give Codex a specific bug in a trusted project.

```text
Use $dev-loop to reproduce the bug where three items cost the same as one.
Fix the subtotal, keep the regression test, and tell me which checks ran
and which results you reused.
```

## Requirements

Use **Python 3.9+**. The runner and cart demo need no third-party Python packages. JavaScript checks also require Node.js, and Jest checks use the project's own Jest installation.

| Platform | What you need |
| --- | --- |
| **Windows** | Standard CPython, a local NTFS checkout and temporary directory, AppContainer, Job Objects, and `icacls.exe`. Use native Node.js 24 for JavaScript checks. No WSL is required. |
| **Linux** | `libseccomp.so.2` and either Landlock ABI 3+ or Bubblewrap with unprivileged user namespaces. On Debian or Ubuntu, install `libseccomp2` and `bubblewrap`. |
| **macOS** | The system utility `/usr/bin/sandbox-exec`. |

Only run trusted tests. Each platform restricts network access and writes to the checkout. Tests may still read local files. If isolation is unavailable, the runner reports `blocked`. Windows stages a read-only copy of the project, dependencies, and runtime. See [platform details](skills/dev-loop/references/plan.md#platform-details) for disk space, workspace links, and sandbox requirements.

## Try the cart demo

The [demo](examples/demo.py) reproduces a quantity bug in a temporary copy of the cart, fixes it, and starts a fresh session. You can run it without Codex, Node.js, or an API key. It leaves your checkout untouched.

**Linux or macOS**

```sh
git clone https://github.com/Latencius/dev-loop.git
cd dev-loop
python3 examples/demo.py
```

**Windows PowerShell**

```powershell
git clone https://github.com/Latencius/dev-loop.git
cd dev-loop
py -3 examples/demo.py
```

If the Windows Python launcher is unavailable, use `python` in place of `py -3` with Python 3 on your PATH.

```text
Run            Price       Shipping    Checkout
Bug            failed      passed      waiting
Fix            passed      cached      passed
New session    cached      cached      cached

4 tests passed. The price tests stayed unchanged.
```

The [cart plan](examples/cart/plan.json) makes checkout depend on both pricing and shipping.

```mermaid
flowchart LR
    price[Price] --> checkout[Checkout]
    shipping[Shipping] --> checkout
```

When pricing fails, shipping can still run. Changing `price.py` makes the runner check pricing and checkout again. Shipping keeps its earlier result. On the third run, a new process loads the saved plan and reuses all three results.

## Run a plan directly

From the repository root, preview the cart plan, run it, list saved profiles, and reuse the passing plan by its ID.

**Linux or macOS**

```sh
LOOP=skills/dev-loop/scripts/devloop.py
ROOT=examples/cart
python3 "$LOOP" plan --root "$ROOT" --plan "$ROOT/plan.json"
python3 "$LOOP" run --root "$ROOT" --plan "$ROOT/plan.json"
python3 "$LOOP" list --root "$ROOT"
python3 "$LOOP" run --root "$ROOT" --profile cart-total --json
```

**Windows PowerShell**

```powershell
$Loop = 'skills/dev-loop/scripts/devloop.py'
$Root = 'examples/cart'
$Plan = Join-Path $Root 'plan.json'
py -3 $Loop plan --root $Root --plan $Plan
py -3 $Loop run --root $Root --plan $Plan
py -3 $Loop list --root $Root
py -3 $Loop run --root $Root --profile cart-total --json
```

- **Declare every input that matters.** Include imported code, fixtures, configuration, and lockfiles. Missing dependencies can leave a stale result. Use `/` in plan paths on every OS.
- **Review changed tests.** Unchanged failures stay cached. Three failed attempts exhaust a check by default. Editing a failing test pauses the run for review.
- **Keep results local.** The runner stores each project's history under `$CODEX_HOME/dev-loop/v1/`, defaulting to `~/.codex/dev-loop/v1/`. Reports omit raw test output. The `lessons` command shows previous failures that passed with the same tests.

See the [plan guide](skills/dev-loop/references/plan.md) for test selection, dependencies, recovery flags, and exit codes. The [skill instructions](skills/dev-loop/SKILL.md) describe how Codex handles a repair.

## Test the runner

[GitHub Actions](https://github.com/Latencius/dev-loop/actions/workflows/platforms.yml) runs the unit tests, CLI and sandbox tests, and cart demo on Windows Server 2025 x64, Windows 11 ARM64, Ubuntu 24.04, and macOS. The workflow includes a real Jest installation.

To run the suites locally, use Node.js 24 and the requirements above. In PowerShell, replace `python3` with `py -3`.

```sh
python3 -B -m unittest discover -s tests/unit
python3 -B tests/test_acceptance.py
```

For the Jest integration test, set `DEV_LOOP_JEST_MODULES` to a disposable `node_modules` directory containing Jest. The suite skips that test if the variable is unset.

## License

[MIT](LICENSE) © 2026 Latencius
