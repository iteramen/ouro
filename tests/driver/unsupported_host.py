"""TEST ONLY: run bin/ouro as on a host whose caller validation is refused, as on Windows, for the cross-host hand-off rows."""
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "bin"))
from ouro import cli, sh, validation  # noqa: E402


def refused():
    raise sh.DriverError("validation process lifecycle accounting unavailable on Windows")


if __name__ == "__main__":
    validation.check_platform = refused
    raise SystemExit(cli.main(sys.argv[1:]))
