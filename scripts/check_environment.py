"""Check an installed development environment against the repository lock files."""
import json
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

try:
    from packaging.requirements import Requirement
except ImportError:
    sys.exit("Install backend/requirements.txt and pytest in the current Python environment.")

root = Path(__file__).resolve().parents[1]
frontend = root / "frontend"
errors = []
if sys.version_info[:2] != (3, 13):
    errors.append("Use Python 3.13 to match the image.")
requirements = (root / "backend/requirements.txt").read_text().splitlines()
for line in [*requirements, "pytest"]:
    line = line.partition("#")[0].strip()
    if not line:
        continue
    req = Requirement(line)
    if req.marker and not req.marker.evaluate():
        continue
    try:
        installed = metadata.version(req.name)
    except metadata.PackageNotFoundError:
        errors.append(f"Missing {req}")
    else:
        if installed not in req.specifier:
            errors.append(f"Found {installed}, expected {req}")
if not shutil.which("node") or not shutil.which("npm"):
    errors.append("Install Node.js 24 and npm.")
else:
    version = subprocess.check_output(["node", "-p", "process.versions.node"], text=True).strip()
    if tuple(map(int, version.split(".")[:2])) < (22, 18):
        errors.append("Node.js 22.18 or later required for TypeScript tests.")
    package = json.loads((frontend / "package.json").read_text())
    locked = json.loads((frontend / "package-lock.json").read_text())["packages"]
    for group in ("dependencies", "devDependencies"):
        if package[group] != locked[""][group]:
            errors.append(f"{group} differs between package.json and package-lock.json")
        for name in package[group]:
            path = f"node_modules/{name}"
            manifest = frontend / path / "package.json"
            if not manifest.exists() or json.loads(manifest.read_text())["version"] != locked.get(path, {}).get("version"):
                errors.append(f"Run npm ci in frontend to install the locked {name}.")
if errors:
    sys.exit("\n".join(errors))
print("Backend requirements and direct frontend dependencies match the lock files.")
