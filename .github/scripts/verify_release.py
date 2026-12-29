"""Exercise a public SIOps release from a separate Python environment."""

import argparse
import json
import os
import platform
import re
import subprocess
import sys
from collections.abc import Callable
from hashlib import file_digest
from pathlib import Path
from shutil import copyfile, copyfileobj
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

RELEASES = "https://github.com/twilightt1/siops/releases/download"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def download(url: str, destination: Path) -> None:
    with urlopen(url, timeout=60) as response, destination.open("xb") as output:
        copyfileobj(response, output)


def wheel_payload(path: Path) -> dict[str, bytes]:
    # Compare the installed files, including project metadata and entry points.
    # The build backend writes the wheel header and file index for each build.
    with ZipFile(path) as archive:
        return {
            member.filename: archive.read(member)
            for member in archive.infolist()
            if not member.is_dir()
            and not member.filename.endswith((".dist-info/WHEEL", ".dist-info/RECORD"))
        }


def verify_benchmark(run: Callable[..., str], destination: Path) -> None:
    run("benchmark", "prepare-triage", "prepared", "received")
    evaluator = destination / "evaluator"
    (destination / "prepared/evaluator").rename(evaluator)
    mapping = json.loads((evaluator / "case-map.json").read_text(encoding="utf-8"))
    require(len(mapping["cases"]) == 1, "Expected a single packaged demo incident")
    run(
        "benchmark",
        "predict",
        "prepared/benchmark.json",
        "prepared/bundles",
        "benchmark-run",
    )

    case_id = mapping["cases"][0]["id"]
    labels = {"cases": [{"id": case_id, "services": [{"name": "inventory"}]}]}
    (evaluator / "labels.json").write_text(json.dumps(labels), encoding="utf-8")
    scores = run(
        "benchmark",
        "score",
        "benchmark-run/predictions.json",
        "evaluator/labels.json",
    )
    summaries = json.loads(scores)["summaries"]
    arms_and_conditions = {(row["arm"], row["condition"]) for row in summaries}
    require(
        len(summaries) == 4
        and arms_and_conditions
        == {
            ("fixed", "full"),
            ("adaptive", "full"),
            ("fixed", "mask30"),
            ("adaptive", "mask30"),
        },
        "Expected both policies under full telemetry and the demo mask",
    )
    require(
        all(
            row["top1"] == row["mrr"] == 1 and row["queries"] == 5
            for row in summaries
            if row["condition"] == "full"
        ),
        "The full-telemetry demo did not reproduce the known inventory result",
    )
    (destination / "scores.json").write_text(scores, encoding="utf-8")
    run("benchmark", "report", "scores.json", "benchmark.html")
    report = (destination / "benchmark.html").read_text(encoding="utf-8")
    require(
        "Operational Top-1" in report and 'id="condition-mask30"' in report,
        "The portable benchmark report lacks its quality or masked replay section",
    )


def verify_release(
    tag: str, destination: Path, *, distribution: Path | None = None
) -> None:
    version = tag.removeprefix("v")
    wheel = f"siops-{version}-py3-none-any.whl"
    source = f"siops-{version}.tar.gz"
    if distribution is None:
        base_url = f"{RELEASES}/{tag}"
        for name in ("SHA256SUMS", wheel, source):
            download(f"{base_url}/{name}", destination / name)
    else:
        for name in ("SHA256SUMS", wheel, source):
            copyfile(distribution / name, destination / name)
    checksums = {
        name: digest
        for digest, name in (
            line.split(maxsplit=1)
            for line in (destination / "SHA256SUMS")
            .read_text(encoding="utf-8")
            .splitlines()
        )
    }
    for name in (wheel, source):
        artifact = destination / name
        with artifact.open("rb") as stream:
            digest = file_digest(stream, "sha256").hexdigest()
        require(digest == checksums.get(name), f"Checksum mismatch for {name}")

    # Use a new venv and work outside the source checkout.
    environment = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONPATH", "PYTHONHOME"}
    }
    environment["PYTHONNOUSERSITE"] = "1"
    environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    venv = destination / "env"
    subprocess.run(
        [sys.executable, "-m", "venv", str(venv)],
        cwd=destination,
        env=environment,
        check=True,
    )
    if os.name == "nt":
        python, cli = venv / "Scripts/python.exe", venv / "Scripts/siops.exe"
    else:
        python, cli = venv / "bin/python", venv / "bin/siops"
    rebuilt = destination / "rebuilt"
    subprocess.run(
        [
            str(python),
            "-m",
            "pip",
            "wheel",
            "--no-deps",
            "--wheel-dir",
            str(rebuilt),
            str(destination / source),
        ],
        cwd=destination,
        env=environment,
        check=True,
    )
    published_payload = wheel_payload(destination / wheel)
    rebuilt_payload = wheel_payload(rebuilt / wheel)
    differences = [
        name
        for name in sorted(published_payload.keys() | rebuilt_payload.keys())
        if published_payload.get(name) != rebuilt_payload.get(name)
    ]
    require(
        not differences,
        f"Wheel rebuilt from the source archive differs in: {', '.join(differences)}",
    )

    subprocess.run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            f"siops[telemetry] @ {(destination / wheel).as_uri()}",
        ],
        cwd=destination,
        env=environment,
        check=True,
    )

    def run(*args: str) -> str:
        return subprocess.check_output(
            [str(cli), *args], cwd=destination, env=environment, text=True
        )

    require(
        run("--version").strip() == version, "The installed CLI has the wrong version"
    )
    run("demo", "siops-demo")
    run("unpack", "siops-demo/incident.zip", "received")
    evidence = json.loads(run("verify", "received"))
    require(
        evidence["status"] == "verified"
        and evidence["queries"] == evidence["verified_queries"] == 5,
        "The received incident did not verify all five queries",
    )
    replay = json.loads(run("replay", "received", "alert-0001", "replayed"))
    require(
        replay["status"] == "matched"
        and replay["investigation"]["candidates"][0]["service"]["name"] == "inventory",
        "The exported demo did not reproduce its inventory diagnosis",
    )
    report = (destination / "received/report.html").read_text(encoding="utf-8")
    require(
        "All observed edges (1)" in report,
        "The exported report has no trace edge table",
    )
    run("report", "received", "received-report.html")
    regenerated = (destination / "received-report.html").read_text(encoding="utf-8")
    require(
        "All observed edges (1)" in regenerated
        and "inventory" in regenerated
        and 'href="#alert-0001-call-' in regenerated
        and "Verified" in regenerated,
        "The regenerated report lacks the inventory evidence or trace dependencies",
    )
    verify_benchmark(run, destination)
    print(
        f"{tag} on {platform.system()} {platform.machine()}, Python {platform.python_version()}"
    )
    wheel_label = "published" if distribution is None else "local"
    print(
        "Wheel and sdist checksums matched. The rebuilt wheel has the same package "
        f"files and project metadata. The {wheel_label} wheel reproduced all five demo "
        "queries, regenerated the incident report, and ran the offline benchmark."
    )


def main() -> None:
    actual = f"{sys.version_info.major}.{sys.version_info.minor}"
    expected = os.environ.get("SIOPS_PYTHON_VERSION", actual)
    require(actual == expected, f"Expected Python {expected}, running {actual}")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="SIOps release tag, for example v0.1.0a41.")
    parser.add_argument(
        "--dist-dir",
        type=Path,
        help="Check a local wheel, sdist and SHA256SUMS before publishing.",
    )
    arguments = parser.parse_args()
    tag = arguments.tag
    if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?", tag) is None:
        parser.error("expected a SIOps version tag")
    with TemporaryDirectory(prefix="siops-release-") as work:
        verify_release(tag, Path(work), distribution=arguments.dist_dir)


if __name__ == "__main__":
    main()
