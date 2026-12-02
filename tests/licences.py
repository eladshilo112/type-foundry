"""Exercise the user-facing CLI against temporary copies of a built two-family kit."""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def check(folder, expected, reason=None):
    cli = Path(__file__).resolve().parents[1] / "scripts" / "tf.py"
    result = subprocess.run([sys.executable, str(cli), "check-kit", str(folder)],
                            capture_output=True, encoding="utf-8", check=False)
    report = json.loads(result.stdout)
    if report["ok"] != expected or (result.returncode == 0) != expected:
        raise AssertionError((result.returncode, report))
    if reason and not any(reason in message for message in report["problems"]):
        raise AssertionError(report)
    print(json.dumps({"ok": expected, "problems": report["problems"]}, ensure_ascii=True))


def run(source):
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch) / "kit"
        shutil.copytree(source, folder)
        manifest_path = folder / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if len(manifest["families"]) < 2:
            raise ValueError("Use a kit containing at least two families.")
        name, family = next(iter(manifest["families"].items()))
        licence = folder / family["licence_file"]["path"]
        original = licence.read_bytes()
        check(folder, True)
        licence.unlink()
        check(folder, False, name + ": missing licence")
        licence.write_bytes(original + b"changed")
        check(folder, False, name + ": licence file hash changed")
        licence.write_bytes(original)
        manifest.pop("licence_manifest_version")
        for item in manifest["families"].values():
            item.pop("licence_file")
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        check(folder, True)
        licence.unlink()
        check(folder, False, name + ": missing licence")
        licence.write_bytes(original)
        (folder / "TYPE-GUIDE.md").rename(folder / "guide-backup.md")
        check(folder, False, "legacy kit; rebuild")


if __name__ == "__main__":
    run(Path(sys.argv[1]))
