"""Integrity checks for the supplied review-case bundles."""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CASES_DIR = ROOT / "cases"
BASELINE_DIR = ROOT / "tests" / "fixtures" / "pilot-base"
BASELINE_COMMIT = "9b5ac64ab0d3ba414c5edec1e64fcdf8b3b19a1a"
BASELINE_SHA256 = {
    "reports.py": "01954b974c9709183cbbd64a244349dea1e28e695e19da2e8034e177bef1222b",
    "migrations/001_initial.sql": "0edd124582434e9c3e9d243acbd1e11fe278b0c84f9962e7bf9a61cf575cda60",
}
EXPECTED_CASES = {f"{number:02d}" for number in range(1, 9)}
REQUIRED_FILES = {"title.txt", "body.md", "change.patch"}
EVIDENCE_CASES = {"04", "05", "06"}


class CaseValidationError(Exception):
    """Raised when a case bundle or patch is invalid."""


def _validate_baseline(baseline_root: Path) -> list[str]:
    errors = []
    expected_files = set(BASELINE_SHA256)
    expected_directories = {""}
    for relative_path in expected_files:
        expected_directories.update(str(parent) for parent in Path(relative_path).parents if str(parent) != ".")

    if baseline_root.is_symlink():
        return ["baseline fixture root must not be a symlink"]
    if not baseline_root.is_dir():
        return ["baseline fixture root is missing or is not a directory"]

    actual_files = set()
    actual_directories = {""}
    for path in baseline_root.rglob("*"):
        relative_path = path.relative_to(baseline_root).as_posix()
        if path.is_symlink():
            errors.append(f"baseline fixture contains symlink {relative_path}")
        elif path.is_dir():
            actual_directories.add(relative_path)
        elif path.is_file():
            actual_files.add(relative_path)
        else:
            errors.append(f"baseline fixture contains unsupported entry {relative_path}")

    for relative_path in sorted(expected_directories - actual_directories):
        errors.append(f"baseline fixture is missing directory {relative_path}")
    for relative_path in sorted(actual_directories - expected_directories):
        errors.append(f"baseline fixture contains unexpected directory {relative_path}")
    for relative_path in sorted(expected_files - actual_files):
        errors.append(f"baseline fixture is missing {relative_path}")
    for relative_path in sorted(actual_files - expected_files):
        errors.append(f"baseline fixture contains unexpected file {relative_path}")

    for relative_path, expected_digest in BASELINE_SHA256.items():
        path = baseline_root / relative_path
        if path.is_symlink() or not path.is_file():
            continue
        actual_digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual_digest != expected_digest:
            errors.append(
                f"baseline fixture {relative_path} checksum mismatch: "
                f"expected {expected_digest}, got {actual_digest}"
            )
    return errors


def apply_case_patch(case_id: str, patch_path: Path, baseline_root: Path) -> None:
    """Apply one patch to a disposable copy of the pinned baseline."""
    errors = _validate_baseline(baseline_root)
    if errors:
        raise CaseValidationError("Invalid baseline fixture:\n- " + "\n- ".join(errors))

    with tempfile.TemporaryDirectory(prefix=f"case-{case_id}-") as temporary:
        working_tree = Path(temporary)
        for relative_path in sorted(BASELINE_SHA256):
            source = baseline_root / relative_path
            destination = working_tree / relative_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, destination)
        result = subprocess.run(
            ["git", "apply", "-p0", "--check", str(patch_path.resolve())],
            cwd=working_tree,
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode:
            reason = (result.stderr or result.stdout).strip() or "git apply --check failed"
            raise CaseValidationError(f"case {case_id}: patch does not apply to pinned baseline: {reason}")


def validate_cases(case_root: Path = CASES_DIR, baseline_root: Path = BASELINE_DIR) -> None:
    """Validate case structure, baseline integrity, and patch applicability."""
    errors = _validate_baseline(baseline_root)
    case_dirs = {path.name: path for path in case_root.iterdir() if path.is_dir()} if case_root.is_dir() else {}

    for case_id in sorted(case_dirs.keys() - EXPECTED_CASES):
        errors.append(f"unexpected case directory: {case_id}")
    for case_id in sorted(EXPECTED_CASES - case_dirs.keys()):
        errors.append(f"missing case directory: {case_id}")

    patches = []
    for case_id in sorted(EXPECTED_CASES & case_dirs.keys()):
        case_dir = case_dirs[case_id]
        required = REQUIRED_FILES | ({"evidence.md"} if case_id in EVIDENCE_CASES else set())
        for filename in sorted(required):
            if not (case_dir / filename).is_file():
                errors.append(f"case {case_id}: missing required file {filename}")
        patch_path = case_dir / "change.patch"
        if patch_path.is_file():
            patches.append((case_id, patch_path))

    if not _validate_baseline(baseline_root):
        for case_id, patch_path in patches:
            try:
                apply_case_patch(case_id, patch_path, baseline_root)
            except CaseValidationError as error:
                errors.append(str(error))

    if errors:
        raise CaseValidationError("Case integrity validation failed:\n- " + "\n- ".join(errors))


class CaseIntegrityTests(unittest.TestCase):
    def test_repository_cases_and_patches_validate(self) -> None:
        validate_cases()

    def test_missing_required_file_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            case_root = Path(temporary) / "cases"
            shutil.copytree(CASES_DIR, case_root)
            (case_root / "01" / "title.txt").unlink()

            with self.assertRaisesRegex(CaseValidationError, r"case 01: missing required file title\.txt"):
                validate_cases(case_root, BASELINE_DIR)

    def test_baseline_checksum_mismatch_identifies_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            temp_root = Path(temporary)
            case_root = temp_root / "cases"
            baseline_root = temp_root / "baseline"
            shutil.copytree(CASES_DIR, case_root)
            shutil.copytree(BASELINE_DIR, baseline_root)
            changed_file = baseline_root / "reports.py"
            changed_file.write_bytes(changed_file.read_bytes() + b"\n# altered fixture\n")

            with self.assertRaisesRegex(
                CaseValidationError,
                r"baseline fixture reports\.py checksum mismatch",
            ):
                validate_cases(case_root, baseline_root)

    def test_missing_baseline_file_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            baseline_root = Path(temporary) / "baseline"
            shutil.copytree(BASELINE_DIR, baseline_root)
            (baseline_root / "reports.py").unlink()

            self.assertIn("baseline fixture is missing reports.py", _validate_baseline(baseline_root))

    def test_unexpected_baseline_file_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            baseline_root = Path(temporary) / "baseline"
            shutil.copytree(BASELINE_DIR, baseline_root)
            (baseline_root / "unexpected.txt").write_text("unexpected\n", encoding="utf-8")

            self.assertIn("baseline fixture contains unexpected file unexpected.txt", _validate_baseline(baseline_root))

    def test_unexpected_baseline_directory_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            baseline_root = Path(temporary) / "baseline"
            shutil.copytree(BASELINE_DIR, baseline_root)
            (baseline_root / "unexpected").mkdir()

            self.assertIn("baseline fixture contains unexpected directory unexpected", _validate_baseline(baseline_root))

    def test_baseline_symlink_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            baseline_root = Path(temporary) / "baseline"
            shutil.copytree(BASELINE_DIR, baseline_root)
            (baseline_root / "unexpected-link").symlink_to(baseline_root / "reports.py")

            self.assertIn("baseline fixture contains symlink unexpected-link", _validate_baseline(baseline_root))

    def test_patch_validation_copies_only_verified_baseline_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            baseline_root = Path(temporary) / "baseline"
            shutil.copytree(BASELINE_DIR, baseline_root)
            (baseline_root / "unexpected.txt").write_text("unexpected\n", encoding="utf-8")

            with self.assertRaisesRegex(CaseValidationError, "unexpected file unexpected.txt"):
                apply_case_patch("01", CASES_DIR / "01" / "change.patch", baseline_root)

    def test_autocrlf_checkout_keeps_baseline_lf_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            repository = Path(temporary) / "checkout"
            repository.mkdir()
            subprocess.run(["git", "init", str(repository)], check=True, capture_output=True, text=True)
            shutil.copy2(ROOT / ".gitattributes", repository / ".gitattributes")
            shutil.copytree(BASELINE_DIR, repository / "tests" / "fixtures" / "pilot-base")
            subprocess.run(["git", "-C", str(repository), "add", "."], check=True, capture_output=True, text=True)
            subprocess.run(
                ["git", "-C", str(repository), "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "fixture"],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "-C", str(repository), "config", "core.autocrlf", "true"],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                ["git", "-C", str(repository), "checkout", "HEAD", "--", "tests/fixtures/pilot-base"],
                check=True,
                capture_output=True,
                text=True,
            )

            checked_out_baseline = repository / "tests" / "fixtures" / "pilot-base"
            for relative_path in BASELINE_SHA256:
                content = (checked_out_baseline / relative_path).read_bytes()
                self.assertNotIn(b"\r\n", content, relative_path)
                self.assertIn(b"\n", content, relative_path)
            self.assertEqual([], _validate_baseline(checked_out_baseline))

    def test_unexpected_case_directory_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            case_root = Path(temporary) / "cases"
            shutil.copytree(CASES_DIR, case_root)
            (case_root / "09").mkdir()

            with self.assertRaisesRegex(CaseValidationError, "unexpected case directory: 09"):
                validate_cases(case_root, BASELINE_DIR)

    def test_missing_evidence_is_reported_for_cases_04_05_06(self) -> None:
        for case_id in sorted(EVIDENCE_CASES):
            with self.subTest(case_id=case_id), tempfile.TemporaryDirectory() as temporary:
                case_root = Path(temporary) / "cases"
                shutil.copytree(CASES_DIR, case_root)
                (case_root / case_id / "evidence.md").unlink()

                with self.assertRaisesRegex(
                    CaseValidationError,
                    rf"case {case_id}: missing required file evidence\.md",
                ):
                    validate_cases(case_root, BASELINE_DIR)

    def test_valid_patch_applies_to_temporary_baseline(self) -> None:
        apply_case_patch("01", CASES_DIR / "01" / "change.patch", BASELINE_DIR)

    def test_patch_failure_names_case_and_reason(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            patch_path = Path(temporary) / "change.patch"
            patch_path.write_text(
                "diff --git a/reports.py b/reports.py\n"
                "--- a/reports.py\n+++ b/reports.py\n"
                "@@ -1000,1 +1000,1 @@\n-this line is absent\n+replacement\n",
                encoding="utf-8",
            )

            with self.assertRaisesRegex(CaseValidationError, "case 77: patch does not apply to pinned baseline"):
                apply_case_patch("77", patch_path, BASELINE_DIR)


if __name__ == "__main__":
    unittest.main()
