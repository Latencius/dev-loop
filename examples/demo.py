"""Replay a quantity bug and its fix with real tests in a disposable cart."""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
CLI = HERE.parent / "skills/dev-loop/scripts/devloop.py"


def main():
    with tempfile.TemporaryDirectory(prefix="cart-demo-") as tmp:
        root = Path(tmp) / "cart"
        shutil.copytree(HERE / "cart", root)
        store = Path(tmp) / "records"

        def run(label, expected, ran, reused, profile=False):
            selector = ["--profile", "cart-total"] if profile else ["--plan", root / "plan.json"]
            result = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    CLI,
                    "run",
                    "--root",
                    root,
                    "--store",
                    store,
                    "--json",
                    *selector,
                ],
                encoding="utf-8",
                stdout=subprocess.PIPE,
            )
            if result.returncode != expected:
                raise SystemExit(result.stdout or "Could not run the cart demo.")
            report = json.loads(result.stdout)
            if report["ran"] != ran or report["reused"] != reused:
                raise SystemExit("Unexpected execution order.\n" + result.stdout)
            cells = ["cached" if n["id"] in reused else n["status"] for n in report["nodes"]]
            print(f"{label:<15}" + "".join(f"{cell:<12}" for cell in cells).rstrip())
            return report

        price = root / "price.py"
        fixed = price.read_text(encoding="utf-8")
        price.write_text(fixed.replace("unit_cents * quantity", "unit_cents"), encoding="utf-8")
        print(f"{'Run':<15}{'Price':<12}{'Shipping':<12}Checkout")
        run("Bug", 1, ["price", "shipping"], [])
        # In a real task Codex would edit the implementation here.
        price.write_text(fixed, encoding="utf-8")
        repaired = run("Fix", 0, ["price", "checkout"], ["shipping"])
        if repaired["recoveries"] != ["price"] or repaired["passed"] != 4:
            raise SystemExit("Expected a recovery with all four tests passing.")
        run("New session", 0, [], ["price", "shipping", "checkout"], profile=True)
        print("\n4 tests passed. The price tests stayed unchanged.")


if __name__ == "__main__":
    main()
