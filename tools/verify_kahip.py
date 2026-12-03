"""Verify the installed KaHIP extension and repair an incompatible Linux wheel."""
from importlib.metadata import version
from pathlib import Path
import signal
import subprocess
import sys


KAHIP_VERSION = "3.30"


def check_partition():
    if version("kahip") != KAHIP_VERSION:
        raise RuntimeError(f"expected kahip=={KAHIP_VERSION}")
    import kahip

    # Partition a four-vertex cycle and count the cut from the returned labels.
    cut, labels = kahip.kaffpa(
        [1] * 4, [0, 2, 4, 6, 8], [1] * 8, [1, 3, 0, 2, 1, 3, 0, 2],
        2, 0.03, True, 1, kahip.FAST,
    )
    if len(labels) != 4 or set(labels) != {0, 1}:
        raise RuntimeError(f"invalid KaHIP partition: {labels}")
    if cut != sum(labels[i] != labels[(i + 1) % 4] for i in range(4)):
        raise RuntimeError(f"incorrect KaHIP cut {cut} for {labels}")


def main():
    # A native loader SIGILL must not kill the process that can repair it.
    probe = [sys.executable, "-c", "from verify_kahip import check_partition; check_partition()"]
    directory = Path(__file__).resolve().parent
    result = subprocess.run(probe, cwd=directory)
    if sys.platform == "linux" and result.returncode == -signal.SIGILL:
        print(f"Rebuilding KaHIP {KAHIP_VERSION} from source after the wheel used an unsupported CPU instruction.", flush=True)
        subprocess.run([
            sys.executable, "-m", "pip", "install", "--force-reinstall", "--no-deps",
            "--no-cache-dir", "--no-binary=kahip",
            "--config-settings=cmake.define.NONATIVEOPTIMIZATIONS=ON", f"kahip=={KAHIP_VERSION}",
        ], check=True)
        result = subprocess.run(probe, cwd=directory)
    result.check_returncode()
    print(f"KaHIP {KAHIP_VERSION} native partition check passed.")


if __name__ == "__main__":
    main()
