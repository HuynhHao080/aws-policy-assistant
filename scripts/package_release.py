"""Verify an accepted SAM build and package its shared Lambda code locally."""
import argparse
import base64
import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

import yaml

FUNCTIONS = {
    "PolicyAssistantFunction": "app.lambda_handler",
    "PolicyAssistantWorker": "app.worker_handler",
    "DocumentDispatcher": "app.dispatch_handler",
    "DocumentRecovery": "app.maintenance_handler",
    "SignupGuard": "signup.handler",
    "PdfParser": "pdf_parser.handler",
}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256")


def function_properties(template):
    functions = {name: value["Properties"] for name, value in template["Resources"].items()
                 if value["Type"] == "AWS::Serverless::Function"}
    if functions.keys() != FUNCTIONS.keys():
        raise ValueError("Expected exactly the six PolicyOS Lambda functions")
    defaults = template.get("Globals", {}).get("Function", {})
    for name, properties in functions.items():
        if (properties.get("Handler") != FUNCTIONS[name]
                or properties.get("Runtime", defaults.get("Runtime")) != "python3.12"
                or properties.get("Architectures", defaults.get("Architectures", ["x86_64"])) != ["x86_64"]
                or properties.get("PackageType", defaults.get("PackageType", "Zip")) != "Zip"):
            raise ValueError(f"Unexpected Lambda contract for {name}")
    return functions


def build_entries(root):
    if not root.is_dir():
        raise ValueError("Missing SAM function directory")
    entries = {}
    for path in root.rglob("*"):
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ValueError("Unexpected link in SAM build")
        if path.is_file():
            name = path.relative_to(root).as_posix()
            if "__pycache__" in path.parts or path.suffix.lower() == ".pyc":
                continue
            if path.suffix.lower() in {".so", ".pyd", ".dll", ".dylib", ".exe", ".whl"}:
                raise ValueError(f"Native artifact needs separate Linux compatibility review: {name}")
            with path.open("rb") as stream:
                if stream.read(4).startswith((b"MZ", b"\x7fELF")):
                    raise ValueError(f"Executable binary needs compatibility review: {name}")
            entries[name] = sha256(path).hexdigest()
    return dict(sorted(entries.items()))


def verify_archive(path, entries):
    with ZipFile(path) as archive:
        if sorted(archive.namelist()) != sorted(entries):
            raise ValueError("Deployment ZIP path list differs from SAM build")
        for entry in archive.infolist():
            mode = entry.external_attr >> 16
            if stat.S_ISLNK(mode) or entry.flag_bits & 1:
                raise ValueError("Deployment ZIP contains a link or encrypted entry")
            with archive.open(entry) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != entries[entry.filename]:
                    raise ValueError("Deployment ZIP bytes differ from SAM build")


def verify_imports(root):
    code = """
import importlib
import socket
import sys
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
with patch.object(socket.socket, "connect", side_effect=RuntimeError("Network disabled")):
    for handler in sys.argv[2:]:
        module, name = handler.rsplit(".", 1)
        if not callable(getattr(importlib.import_module(module), name)):
            raise ValueError("Handler is not callable")
"""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("AWS_")}
    env.update(AWS_ACCESS_KEY_ID="local-test", AWS_SECRET_ACCESS_KEY="local-test",
               AWS_DEFAULT_REGION="ap-southeast-1", AWS_EC2_METADATA_DISABLED="true",
               AWS_CONFIG_FILE=os.devnull, AWS_SHARED_CREDENTIALS_FILE=os.devnull)
    subprocess.run([sys.executable, "-I", "-B", "-S", "-c", code, str(root), *FUNCTIONS.values()],
                   env=env, check=True)


def package(source_zip, expected_sha, built_template, output_dir, candidates=()):
    if sys.version_info[:2] != (3, 12):
        raise ValueError("Run packaging with Python 3.12")
    if sha256(source_zip).hexdigest() != expected_sha:
        raise ValueError("Accepted source ZIP SHA-256 mismatch")
    template = yaml.safe_load(built_template.read_bytes())
    functions = function_properties(template)
    build_root = built_template.resolve().parent
    roots = {name: (build_root / properties["CodeUri"]).resolve() for name, properties in functions.items()}
    if len(set(roots.values())) != len(FUNCTIONS) or any(root.parent != build_root for root in roots.values()):
        raise ValueError("Unexpected SAM build paths")
    shared = roots["PolicyAssistantFunction"]
    entries = build_entries(shared)
    for name, root in roots.items():
        if root != shared and build_entries(root) != entries:
            raise ValueError(f"SAM build trees differ for {name}")
    with ZipFile(source_zip) as snapshot:
        records = json.loads(snapshot.read("SOURCE-MANIFEST.json"))["files"]
        application = {item["path"].split("/", 1)[1]: item["sha256"] for item in records
                       if item["path"].startswith("policy_assistant/")}
    if not application or any(entries.get(name) != digest for name, digest in application.items()):
        raise ValueError("SAM build source differs from the accepted source ZIP")
    wheels = sorted(shared.glob("*.dist-info/WHEEL"))
    if not wheels or any("Root-Is-Purelib: true" not in wheel.read_text(encoding="utf-8").splitlines()
                         or "Tag: py3-none-any" not in wheel.read_text(encoding="utf-8").splitlines()
                         for wheel in wheels):
        raise ValueError("Dependencies need separate Linux Python 3.12 compatibility review")
    verify_imports(shared)

    output_dir.mkdir(exist_ok=False)
    archive_path = output_dir / "lambda.zip"
    for candidate in candidates:
        try:
            verify_archive(candidate, entries)
        except (OSError, ValueError, BadZipFile):
            continue
        with candidate.open("rb") as source, archive_path.open("xb") as target:
            while chunk := source.read(1024 * 1024):
                target.write(chunk)
        reused = True
        break
    else:
        with ZipFile(archive_path, "x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
            for name in entries:
                info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, (shared / name).read_bytes(), compress_type=ZIP_DEFLATED, compresslevel=9)
        reused = False
    verify_archive(archive_path, entries)
    digest = sha256(archive_path)
    manifest = {
        "archive": archive_path.name, "sha256_hex": digest.hexdigest(),
        "sha256_b64": base64.b64encode(digest.digest()).decode("ascii"),
        "size": archive_path.stat().st_size, "reused": reused,
        "source_zip_sha256": expected_sha, "build_template_sha256": sha256(built_template).hexdigest(),
        "runtime": "python3.12", "architecture": "x86_64", "dependency_tags": ["py3-none-any"],
        "distributions": [wheel.parent.name for wheel in wheels], "functions": FUNCTIONS,
        "application_files": len(application), "files": entries,
    }
    (output_dir / "packaging-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in manifest.items() if key != "files"}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-zip", type=Path, required=True)
    parser.add_argument("--expected-source-sha256", required=True)
    parser.add_argument("--build-template", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--reuse", type=Path, action="append", default=[])
    args = parser.parse_args()
    package(args.source_zip, args.expected_source_sha256, args.build_template, args.output_dir, args.reuse)
