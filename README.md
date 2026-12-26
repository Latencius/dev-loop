# dev-loop

**Reproduce the bug. Fix it. Keep the check.**

`$dev-loop` is a Codex skill that turns a bug report into a repeatable set of local tests. Codex reproduces the bug, edits the implementation, and checks the fix. A small Python runner records what passed, so the next session can pick up where the last one stopped.

**Requirements** · macOS with `/usr/bin/sandbox-exec` and Python 3.9+. The runner uses the Python standard library. JavaScript checks also need Node.js and, for Jest, a local Jest installation.

## Try it without Codex

A customer orders three items and gets charged for one. Can you fix the subtotal without rerunning the shipping tests?

```sh
git clone https://github.com/Latencius/dev-loop.git
cd dev-loop
python3 examples/demo.py
```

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

Paste this into Codex.

```text
Use $skill-installer to install https://github.com/Latencius/dev-loop/tree/main/skills/dev-loop
```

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

- **Reuse depends on the inputs you declare.** Include imported code, fixtures, configuration, and lockfiles. Missing dependencies can leave a stale result.
- **Failures have a stopping point.** Unchanged failures stay cached. Three failed attempts exhaust a check by default. Editing a failing test pauses the run for review.
- **History stays local.** Each project has its own state under `${CODEX_HOME:-$HOME/.codex}/dev-loop/v1/`. The `lessons` command shows previous failures that passed with the same tests. Reports omit raw test output.
- **Use trusted tests.** Test processes run in UTC with network and file writes restricted by the macOS sandbox. They can still read local files. The runner has no unsandboxed fallback.

See the [plan guide](skills/dev-loop/references/plan.md) for Python `unittest`, Node.js, Jest, recovery flags, and exit codes. Read the [skill instructions](skills/dev-loop/SKILL.md) to see what Codex does during a repair.

## Test the runner

For the full test suite, use the macOS prerequisites above and Node.js with the built-in test runner. The JavaScript integration tests were exercised with Node.js 24.

```sh
python3 -B -m unittest discover -s tests/unit
python3 -B tests/test_acceptance.py
```

## License

[MIT](LICENSE) © 2026 Latencius
