import hashlib
import importlib
import importlib.util
import os
import subprocess
import sys
from pathlib import Path


def ensure_project_venv() -> None:
    skip_requested = (
        "--skip-venv" in sys.argv[1:]
        or os.environ.get("LABMANAGER_SKIP_VENV") == "1"
    )
    sys.argv[:] = [argument for argument in sys.argv if argument != "--skip-venv"]
    if skip_requested or sys.prefix != sys.base_prefix:
        return

    application_dir = Path(__file__).resolve().parent.parent
    requirements_file = application_dir / "requirements.txt"
    project_file = application_dir / "pyproject.toml"
    if not requirements_file.is_file() or not project_file.is_file():
        print(
            "Project files were not found; virtual environment setup is skipped.",
            flush=True,
        )
        return

    project_dir = application_dir.parent
    environment_dir = project_dir / ".venv"
    interpreter = (
        environment_dir / "Scripts" / "python.exe"
        if os.name == "nt"
        else environment_dir / "bin" / "python"
    )
    repaired_environment = not interpreter.is_file()
    if repaired_environment:
        message = (
            "Creating the project virtual environment..."
            if not environment_dir.exists()
            else "Repairing the incomplete project virtual environment..."
        )
        print(message, flush=True)
        try:
            result = subprocess.run(
                [sys.executable, "-m", "venv", str(environment_dir)],
                check=False,
            )
        except OSError as error:
            raise RuntimeError(
                f"Could not create {environment_dir}. Install Python with "
                "virtual environment support or launch with --skip-venv."
            ) from error
        if result.returncode:
            raise RuntimeError(
                f"Could not create {environment_dir}; "
                "launch with --skip-venv to use the current interpreter."
            )

    if not interpreter.is_file():
        raise RuntimeError(
            f"The project virtual environment at {environment_dir} is "
            "incomplete or belongs to another operating system. Remove that "
            "environment and relaunch, or use --skip-venv."
        )

    try:
        version_check = subprocess.run(
            [
                str(interpreter),
                "-c",
                "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')",
            ],
            capture_output=True,
            check=False,
            text=True,
        )
    except OSError as error:
        raise RuntimeError(
            f"Could not run the Python interpreter in {environment_dir}; "
            "recreate it or launch with --skip-venv."
        ) from error
    expected_version = f"{sys.version_info.major}.{sys.version_info.minor}"
    if (
        version_check.returncode
        or version_check.stdout.strip() != expected_version
    ):
        raise RuntimeError(
            f"The project virtual environment at {environment_dir} does not "
            f"use Python {expected_version}. Recreate it or launch with "
            "--skip-venv."
        )

    requirements_hash = hashlib.sha256()
    for requirement_file in (requirements_file, project_file):
        requirements_hash.update(requirement_file.name.encode("utf-8"))
        requirements_hash.update(requirement_file.read_bytes())
    fingerprint = requirements_hash.hexdigest()
    fingerprint_file = environment_dir / ".labmanager-requirements.sha256"
    try:
        installed_fingerprint = fingerprint_file.read_text(
            encoding="ascii"
        ).strip()
    except FileNotFoundError:
        installed_fingerprint = ""
    except OSError as error:
        raise RuntimeError(
            f"Could not check the dependency state in {environment_dir}."
        ) from error

    if repaired_environment or installed_fingerprint != fingerprint:
        print(
            "Checking and installing project requirements in .venv...",
            flush=True,
        )
        try:
            result = subprocess.run(
                [
                    str(interpreter),
                    "-m",
                    "pip",
                    "install",
                    "-r",
                    str(requirements_file),
                    "-e",
                    str(application_dir),
                ],
                cwd=application_dir,
                check=False,
            )
        except OSError as error:
            raise RuntimeError(
                "Could not install application requirements in .venv."
            ) from error
        if result.returncode:
            raise RuntimeError(
                "Installing application requirements failed. Check the pip "
                "output, internet access, and available disk space."
            )
        try:
            fingerprint_file.write_text(fingerprint, encoding="ascii")
        except OSError as error:
            raise RuntimeError(
                f"Dependencies were installed, but their state could not be "
                f"saved in {environment_dir}."
            ) from error

    print("Starting LabManager from the project virtual environment.", flush=True)
    try:
        result = subprocess.run(
            [
                str(interpreter),
                "-m",
                "lab_manager.app",
                *sys.argv[1:],
            ],
            cwd=Path.cwd(),
            check=False,
        )
    except OSError as error:
        raise RuntimeError(
            "Could not relaunch LabManager from the project virtual environment."
        ) from error
    raise SystemExit(result.returncode)


def ensure_dependencies() -> None:
    ensure_modules(
        {"PySide6": "PySide6", "keyring": "keyring"},
        "requirements.txt",
        "PySide6 and keyring",
    )


def ensure_server_dependencies() -> None:
    ensure_modules(
        {
            "argon2": "argon2-cffi",
            "fastapi": "fastapi",
            "httpx2": "httpx2",
            "uvicorn": "uvicorn",
        },
        "requirements.txt",
        "argon2-cffi, fastapi, httpx2, and uvicorn",
    )


def ensure_modules(modules: dict[str, str], requirements_name: str, display_names: str) -> None:
    missing = [
        module for module in modules
        if importlib.util.find_spec(module) is None
    ]
    if not missing:
        return

    requirements_file = Path(__file__).resolve().parent.parent / requirements_name
    if requirements_file.is_file():
        install_command = [
            sys.executable, "-m", "pip", "install", "-r", str(requirements_file),
        ]
    else:
        install_command = [
            sys.executable, "-m", "pip", "install",
            *(modules[module] for module in missing),
        ]

    print(
        f"Missing application dependencies ({display_names}); installing them with pip.",
        flush=True,
    )
    try:
        result = subprocess.run(install_command, check=False)
    except OSError as error:
        raise RuntimeError(
            f"Could not start pip to install {display_names}. Install them with "
            f"'python -m pip install -r {requirements_name}'."
        ) from error
    if result.returncode != 0:
        raise RuntimeError(
            "Automatic dependency installation failed. Install requirements "
            f"manually with 'python -m pip install -r {requirements_name}'."
        )

    importlib.invalidate_caches()
    still_missing = [
        module for module in modules
        if importlib.util.find_spec(module) is None
    ]
    if still_missing:
        raise RuntimeError(
            f"pip completed but {', '.join(still_missing)} is still unavailable "
            "to this Python interpreter. Check the installation output and active environment."
        )
