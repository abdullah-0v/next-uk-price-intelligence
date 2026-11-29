import subprocess
import sys


def build() -> None:
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--console",
        "--name",
        "main",
        "--hidden-import=_cffi_backend",
        "--collect-all",
        "patchright",
        "--collect-all",
        "curl_cffi",
        "--collect-all",
        "rich",
        "main.py",
    ]
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, check=True)
    print("\nBuild complete! Copy dist/main.exe alongside queries.txt for distribution.")


if __name__ == "__main__":
    build()