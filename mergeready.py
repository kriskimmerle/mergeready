#!/usr/bin/env python3
"""mergeready - Pre-Merge Readiness Checker.

Scans a git branch or staged changes for common quality issues that
waste reviewer time: missing tests, debug statements, TODO markers,
secrets, missing docs, and more.

Zero dependencies. Python 3.9+.

Usage:
    python mergeready.py                    # Check staged changes
    python mergeready.py --branch main      # Compare against main
    python mergeready.py --from HEAD~3      # Check last 3 commits
    python mergeready.py --check B .        # CI mode
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional


__version__ = "0.1.0"


# ---------------------------------------------------------------------------
# Data types
# ---------------------------------------------------------------------------

class Severity(Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"

    @property
    def weight(self) -> int:
        return {Severity.ERROR: 10, Severity.WARNING: 3, Severity.INFO: 1}[self]


@dataclass
class Finding:
    rule: str
    severity: Severity
    message: str
    file: str = ""
    line: int = 0
    fix: str = ""


@dataclass
class DiffFile:
    path: str
    status: str  # A=added, M=modified, D=deleted, R=renamed
    added_lines: list[tuple[int, str]] = field(default_factory=list)
    is_new: bool = False

    @property
    def ext(self) -> str:
        return os.path.splitext(self.path)[1].lower()

    @property
    def basename(self) -> str:
        return os.path.basename(self.path).lower()

    @property
    def is_python(self) -> bool:
        return self.ext == ".py"

    @property
    def is_source(self) -> bool:
        return self.ext in (".py", ".js", ".ts", ".jsx", ".tsx", ".go",
                            ".rs", ".rb", ".java", ".kt", ".swift", ".c",
                            ".cpp", ".cs", ".php")

    @property
    def is_test(self) -> bool:
        name = self.basename
        parts = self.path.lower().split("/")
        return (name.startswith("test_") or name.endswith("_test.py") or
                name.endswith(".test.js") or name.endswith(".test.ts") or
                name.endswith(".spec.js") or name.endswith(".spec.ts") or
                name.endswith("_test.go") or name.endswith("_test.rb") or
                "tests/" in self.path.lower() + "/" or
                "test/" in self.path.lower() + "/" or
                "__tests__/" in self.path.lower() + "/" or
                "spec/" in self.path.lower() + "/")

    @property
    def is_doc(self) -> bool:
        name = self.basename
        return (name in ("readme.md", "readme.rst", "readme.txt",
                         "changelog.md", "changelog.rst", "changes.md",
                         "history.md", "contributing.md") or
                name.endswith(".md") and "doc" in self.path.lower() or
                "docs/" in self.path.lower() + "/")

    @property
    def is_config(self) -> bool:
        name = self.basename
        return (name in ("pyproject.toml", "setup.py", "setup.cfg",
                         "package.json", "cargo.toml", "go.mod",
                         "docker-compose.yml", "dockerfile",
                         ".github/workflows/") or
                self.path.startswith(".github/"))


# ---------------------------------------------------------------------------
# Git diff parser
# ---------------------------------------------------------------------------

def run_git(*args: str) -> Optional[str]:
    """Run a git command and return stdout."""
    try:
        result = subprocess.run(
            ["git"] + list(args),
            capture_output=True, text=True, timeout=30
        )
        if result.returncode == 0:
            return result.stdout
        return None
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None


def get_diff_files(branch: str = "", from_ref: str = "",
                   staged: bool = False) -> list[DiffFile]:
    """Get list of changed files with their added lines."""
    # Determine diff command
    if staged:
        diff_args = ["diff", "--cached", "-U0", "--diff-filter=ACMR"]
        stat_args = ["diff", "--cached", "--name-status"]
    elif branch:
        merge_base = run_git("merge-base", branch, "HEAD")
        if merge_base:
            base = merge_base.strip()
        else:
            base = branch
        diff_args = ["diff", base, "HEAD", "-U0", "--diff-filter=ACMR"]
        stat_args = ["diff", base, "HEAD", "--name-status"]
    elif from_ref:
        diff_args = ["diff", from_ref, "HEAD", "-U0", "--diff-filter=ACMR"]
        stat_args = ["diff", from_ref, "HEAD", "--name-status"]
    else:
        # Default: staged changes, fall back to uncommitted
        diff_args = ["diff", "--cached", "-U0", "--diff-filter=ACMR"]
        stat_args = ["diff", "--cached", "--name-status"]

    # Get file statuses
    stat_output = run_git(*stat_args)
    if not stat_output:
        return []

    files_map: dict[str, DiffFile] = {}
    for line in stat_output.strip().split("\n"):
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) >= 2:
            status = parts[0][0]  # First char: A, M, D, R
            filepath = parts[-1]  # Last element (handles renames)
            files_map[filepath] = DiffFile(
                path=filepath,
                status=status,
                is_new=(status == "A"),
            )

    # Parse unified diff to get added lines
    diff_output = run_git(*diff_args)
    if diff_output:
        current_file = ""
        for line in diff_output.split("\n"):
            if line.startswith("+++ b/"):
                current_file = line[6:]
            elif line.startswith("@@ "):
                # Parse @@ -old,count +new,count @@
                hunk_match = re.search(r'\+(\d+)(?:,(\d+))?', line)
                if hunk_match:
                    start_line = int(hunk_match.group(1))
                    current_line = start_line
            elif line.startswith("+") and not line.startswith("+++"):
                if current_file in files_map:
                    files_map[current_file].added_lines.append(
                        (current_line, line[1:])
                    )
                current_line += 1

    return list(files_map.values())


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

def check_debug_statements(files: list[DiffFile]) -> list[Finding]:
    """MR01: Debug statements in new code."""
    findings = []
    debug_patterns = {
        ".py": [
            (r'\bbreakpoint\(\)', "breakpoint()"),
            (r'\bpdb\.set_trace\(\)', "pdb.set_trace()"),
            (r'\bipdb\.set_trace\(\)', "ipdb.set_trace()"),
            (r'^\s*print\(', "print() statement"),
            (r'\bimport\s+pdb\b', "import pdb"),
            (r'\bimport\s+ipdb\b', "import ipdb"),
            (r'\blogger\.debug\(.*["\']DEBUG', "debug logging with DEBUG prefix"),
        ],
        ".js": [
            (r'\bconsole\.log\(', "console.log()"),
            (r'\bconsole\.debug\(', "console.debug()"),
            (r'\bconsole\.dir\(', "console.dir()"),
            (r'\bdebugger\b', "debugger statement"),
            (r'\balert\(', "alert()"),
        ],
        ".ts": [
            (r'\bconsole\.log\(', "console.log()"),
            (r'\bconsole\.debug\(', "console.debug()"),
            (r'\bdebugger\b', "debugger statement"),
        ],
        ".go": [
            (r'\bfmt\.Print(?:ln|f)?\(', "fmt.Print()"),
            (r'\bspew\.Dump\(', "spew.Dump()"),
        ],
        ".rb": [
            (r'\bbinding\.pry\b', "binding.pry"),
            (r'\bbyebug\b', "byebug"),
            (r'\bputs\s+', "puts statement"),
            (r'\bpp\s+', "pp statement"),
        ],
        ".rs": [
            (r'\bdbg!\(', "dbg!() macro"),
            (r'\bprintln!\(.*"DEBUG', "debug println"),
        ],
    }

    for f in files:
        if f.status == "D" or not f.is_source:
            continue
        patterns = debug_patterns.get(f.ext, [])
        # Also check .jsx/.tsx with JS patterns
        if f.ext in (".jsx", ".tsx"):
            patterns = debug_patterns.get(".js", [])

        for lineno, line in f.added_lines:
            stripped = line.strip()
            # Skip comments
            if stripped.startswith("#") or stripped.startswith("//"):
                continue
            for pattern, name in patterns:
                if re.search(pattern, line):
                    # Skip print() in test files and CLI tools
                    if "print(" in name and (f.is_test or
                            any(s in f.path.lower() for s in ["cli", "__main__", "script"])):
                        continue
                    findings.append(Finding(
                        rule="MR01", severity=Severity.WARNING,
                        message=f"Debug statement: {name}",
                        file=f.path, line=lineno,
                        fix=f"Remove {name} before merging",
                    ))
                    break  # One finding per line

    return findings


def check_todo_markers(files: list[DiffFile]) -> list[Finding]:
    """MR02: New TODO/FIXME/HACK/XXX markers."""
    findings = []
    pattern = re.compile(r'\b(TODO|FIXME|HACK|XXX)\b', re.IGNORECASE)

    for f in files:
        if f.status == "D":
            continue
        for lineno, line in f.added_lines:
            match = pattern.search(line)
            if match:
                tag = match.group(1).upper()
                # Extract the rest of the comment
                rest = line[match.end():].strip().lstrip(":").strip()[:60]
                msg = f"New {tag} marker"
                if rest:
                    msg += f": {rest}"
                findings.append(Finding(
                    rule="MR02", severity=Severity.INFO,
                    message=msg,
                    file=f.path, line=lineno,
                    fix=f"Resolve or create an issue for this {tag}",
                ))

    return findings


def check_missing_tests(files: list[DiffFile]) -> list[Finding]:
    """MR03: New/modified source files without corresponding test files."""
    findings = []

    # Collect source files and test files
    source_files = [f for f in files if f.is_source and not f.is_test
                    and f.status in ("A", "M") and not f.is_config]
    test_files = {f.path.lower() for f in files if f.is_test}

    # Also check what test files exist on disk
    existing_tests = set()
    for root, dirs, fnames in os.walk("."):
        dirs[:] = [d for d in dirs if d not in {".git", "node_modules",
                   "__pycache__", ".venv", "venv", "dist", "build"}]
        for fname in fnames:
            fpath = os.path.join(root, fname).lower()
            if any(fpath.endswith(s) for s in
                   ["_test.py", "_test.go", "_test.rb",
                    ".test.js", ".test.ts", ".spec.js", ".spec.ts"]) or \
               fname.lower().startswith("test_"):
                existing_tests.add(fpath)

    for f in source_files:
        # Skip __init__.py, conftest.py, setup.py, etc.
        if f.basename in ("__init__.py", "conftest.py", "setup.py",
                          "manage.py", "__main__.py"):
            continue
        # Skip small changes (< 5 added lines)
        if len(f.added_lines) < 5 and not f.is_new:
            continue

        # Generate expected test file names
        name_no_ext = os.path.splitext(f.basename)[0]
        expected_tests = [
            f"test_{name_no_ext}.py",
            f"{name_no_ext}_test.py",
            f"{name_no_ext}.test.js",
            f"{name_no_ext}.test.ts",
            f"{name_no_ext}_test.go",
            f"{name_no_ext}.spec.js",
            f"{name_no_ext}.spec.ts",
        ]

        # Check if any matching test file is in the diff or on disk
        has_test = False
        for test_name in expected_tests:
            if any(test_name in t for t in test_files):
                has_test = True
                break
            if any(test_name in t for t in existing_tests):
                has_test = True
                break

        if not has_test:
            sev = Severity.WARNING if f.is_new else Severity.INFO
            msg = f"{'New' if f.is_new else 'Modified'} source file without test"
            findings.append(Finding(
                rule="MR03", severity=sev,
                message=msg,
                file=f.path,
                fix=f"Add tests: test_{name_no_ext}.py or {name_no_ext}_test.py",
            ))

    return findings


def check_secrets(files: list[DiffFile]) -> list[Finding]:
    """MR04: Potential secrets in added lines."""
    findings = []
    secret_patterns = [
        (r'ghp_[a-zA-Z0-9]{36}', "GitHub PAT"),
        (r'github_pat_[a-zA-Z0-9_]{22,}', "GitHub fine-grained PAT"),
        (r'sk-[a-zA-Z0-9]{48}', "OpenAI API key"),
        (r'sk-proj-[a-zA-Z0-9_-]+', "OpenAI project key"),
        (r'sk-ant-[a-zA-Z0-9_-]+', "Anthropic API key"),
        (r'AKIA[0-9A-Z]{16}', "AWS access key"),
        (r'xox[bpsar]-[a-zA-Z0-9-]+', "Slack token"),
        (r'sk_live_[a-zA-Z0-9]{24,}', "Stripe secret key"),
        (r'-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----', "Private key"),
        (r'password\s*[:=]\s*["\'][^"\']{8,}["\']', "Hardcoded password"),
    ]

    for f in files:
        if f.status == "D":
            continue
        # Skip test files and example files
        if f.is_test or "example" in f.path.lower() or "fixture" in f.path.lower():
            continue
        for lineno, line in f.added_lines:
            # Skip comments
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith("//"):
                continue
            for pattern, name in secret_patterns:
                if re.search(pattern, line):
                    findings.append(Finding(
                        rule="MR04", severity=Severity.ERROR,
                        message=f"Potential {name} in code",
                        file=f.path, line=lineno,
                        fix="Use environment variables or a secrets manager",
                    ))
                    break

    return findings


def check_large_files(files: list[DiffFile]) -> list[Finding]:
    """MR05: Large new files or very large changes."""
    findings = []

    for f in files:
        if f.status == "D":
            continue
        added = len(f.added_lines)

        # Large new file
        if f.is_new and added > 500:
            findings.append(Finding(
                rule="MR05", severity=Severity.INFO,
                message=f"Large new file ({added} lines) — consider splitting",
                file=f.path,
                fix="Break into smaller, focused modules",
            ))
        elif added > 300 and not f.is_new:
            findings.append(Finding(
                rule="MR05", severity=Severity.INFO,
                message=f"Large change ({added} added lines) — may need careful review",
                file=f.path,
                fix="Consider splitting into smaller PRs if changes are independent",
            ))

    return findings


def check_type_hints(files: list[DiffFile]) -> list[Finding]:
    """MR06: New Python functions missing type hints."""
    findings = []

    for f in files:
        if not f.is_python or f.status == "D" or f.is_test:
            continue

        # Try to parse the full file for AST analysis
        try:
            source = Path(f.path).read_text(encoding="utf-8", errors="ignore")
            tree = ast.parse(source, filename=f.path)
        except (SyntaxError, OSError):
            continue

        # Get line numbers of added lines
        added_linenos = {lineno for lineno, _ in f.added_lines}

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # Only check functions in added lines
                if node.lineno not in added_linenos:
                    continue
                # Skip private/dunder methods
                if node.name.startswith("_"):
                    continue
                # Check return annotation
                if node.returns is None:
                    findings.append(Finding(
                        rule="MR06", severity=Severity.INFO,
                        message=f"Function '{node.name}' missing return type annotation",
                        file=f.path, line=node.lineno,
                        fix=f"Add return type: def {node.name}(...) -> ReturnType:",
                    ))
                # Check parameter annotations (skip self/cls)
                for arg in node.args.args:
                    if arg.arg in ("self", "cls"):
                        continue
                    if arg.annotation is None:
                        findings.append(Finding(
                            rule="MR06", severity=Severity.INFO,
                            message=f"Parameter '{arg.arg}' in '{node.name}' missing type annotation",
                            file=f.path, line=node.lineno,
                            fix=f"Add type: def {node.name}({arg.arg}: Type, ...)",
                        ))
                        break  # One finding per function for params

    return findings


def check_docstrings(files: list[DiffFile]) -> list[Finding]:
    """MR07: New public Python functions/classes missing docstrings."""
    findings = []

    for f in files:
        if not f.is_python or f.status == "D" or f.is_test:
            continue

        try:
            source = Path(f.path).read_text(encoding="utf-8", errors="ignore")
            tree = ast.parse(source, filename=f.path)
        except (SyntaxError, OSError):
            continue

        added_linenos = {lineno for lineno, _ in f.added_lines}

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.lineno not in added_linenos:
                    continue
                # Skip private
                if node.name.startswith("_") and not node.name.startswith("__"):
                    continue
                # Check docstring
                docstring = ast.get_docstring(node)
                if not docstring:
                    kind = "class" if isinstance(node, ast.ClassDef) else "function"
                    findings.append(Finding(
                        rule="MR07", severity=Severity.INFO,
                        message=f"Public {kind} '{node.name}' missing docstring",
                        file=f.path, line=node.lineno,
                        fix=f'Add docstring: """Description of {node.name}."""',
                    ))

    return findings


def check_changelog(files: list[DiffFile]) -> list[Finding]:
    """MR08: Version bumped but CHANGELOG not updated."""
    findings = []

    # Check if version was bumped
    version_bumped = False
    version_files = [f for f in files if f.basename in
                     ("pyproject.toml", "setup.py", "setup.cfg",
                      "package.json", "cargo.toml", "version.py",
                      "__init__.py", "__version__.py")]

    for f in version_files:
        for _, line in f.added_lines:
            if re.search(r'version\s*[:=]\s*["\'][\d]', line, re.IGNORECASE):
                version_bumped = True
                break

    if version_bumped:
        changelog_updated = any(
            f.basename in ("changelog.md", "changelog.rst", "changes.md",
                          "history.md", "news.md", "release_notes.md")
            for f in files if f.status != "D"
        )
        if not changelog_updated:
            findings.append(Finding(
                rule="MR08", severity=Severity.WARNING,
                message="Version was bumped but CHANGELOG not updated",
                file="",
                fix="Update CHANGELOG.md with changes for this version",
            ))

    return findings


def check_ci_config(files: list[DiffFile]) -> list[Finding]:
    """MR09: CI/CD config changes that need review."""
    findings = []

    ci_files = [f for f in files if
                f.path.startswith(".github/") or
                f.basename in ("dockerfile", ".gitlab-ci.yml",
                              "jenkinsfile", ".circleci", ".travis.yml")]

    for f in ci_files:
        if f.status == "A":
            findings.append(Finding(
                rule="MR09", severity=Severity.INFO,
                message="New CI/CD configuration file — needs careful review",
                file=f.path,
                fix="Verify CI config follows security best practices",
            ))
        elif f.status == "M":
            # Check for dangerous patterns in added lines
            for lineno, line in f.added_lines:
                if re.search(r'permissions\s*:\s*write-all', line):
                    findings.append(Finding(
                        rule="MR09", severity=Severity.WARNING,
                        message="Overly permissive CI permissions: write-all",
                        file=f.path, line=lineno,
                        fix="Use minimum required permissions",
                    ))

    return findings


def check_merge_conflicts(files: list[DiffFile]) -> list[Finding]:
    """MR10: Unresolved merge conflict markers."""
    findings = []
    conflict_pattern = re.compile(r'^[<>=]{7}\s')

    for f in files:
        if f.status == "D":
            continue
        for lineno, line in f.added_lines:
            if conflict_pattern.match(line):
                findings.append(Finding(
                    rule="MR10", severity=Severity.ERROR,
                    message="Unresolved merge conflict marker",
                    file=f.path, line=lineno,
                    fix="Resolve merge conflict before merging",
                ))

    return findings


def check_commented_code(files: list[DiffFile]) -> list[Finding]:
    """MR11: Blocks of commented-out code."""
    findings = []

    for f in files:
        if not f.is_source or f.status == "D":
            continue

        consecutive_comments = 0
        block_start = 0

        for lineno, line in f.added_lines:
            stripped = line.strip()
            is_commented_code = False

            if f.is_python:
                # Python: lines starting with # that look like code
                if stripped.startswith("#") and len(stripped) > 2:
                    code_part = stripped[1:].strip()
                    if any(code_part.startswith(k) for k in
                           ["def ", "class ", "if ", "for ", "while ",
                            "return ", "import ", "from ", "try:", "except",
                            "with ", "yield ", "raise "]):
                        is_commented_code = True
            elif f.ext in (".js", ".ts", ".jsx", ".tsx", ".java", ".go",
                           ".rs", ".c", ".cpp", ".cs"):
                if stripped.startswith("//") and len(stripped) > 3:
                    code_part = stripped[2:].strip()
                    if any(code_part.startswith(k) for k in
                           ["function ", "const ", "let ", "var ", "if ",
                            "for ", "while ", "return ", "import ",
                            "class ", "pub ", "fn ", "struct "]):
                        is_commented_code = True

            if is_commented_code:
                if consecutive_comments == 0:
                    block_start = lineno
                consecutive_comments += 1
            else:
                if consecutive_comments >= 3:
                    findings.append(Finding(
                        rule="MR11", severity=Severity.INFO,
                        message=f"Block of {consecutive_comments} lines of commented-out code",
                        file=f.path, line=block_start,
                        fix="Remove dead code — it's in git history if needed",
                    ))
                consecutive_comments = 0

        # Check final block
        if consecutive_comments >= 3:
            findings.append(Finding(
                rule="MR11", severity=Severity.INFO,
                message=f"Block of {consecutive_comments} lines of commented-out code",
                file=f.path, line=block_start,
                fix="Remove dead code — it's in git history if needed",
            ))

    return findings


def check_file_headers(files: list[DiffFile]) -> list[Finding]:
    """MR12: Binary or generated files that shouldn't be committed."""
    findings = []
    binary_exts = {".pyc", ".pyo", ".class", ".o", ".obj", ".dll", ".so",
                   ".dylib", ".exe", ".bin", ".dat", ".db", ".sqlite",
                   ".sqlite3", ".whl", ".egg", ".tar.gz", ".zip"}
    generated_patterns = ["package-lock.json", "yarn.lock",
                         "dist/", "build/", "node_modules/",
                         ".min.js", ".min.css", ".map"]

    for f in files:
        if f.status == "D":
            continue
        if f.ext in binary_exts:
            findings.append(Finding(
                rule="MR12", severity=Severity.WARNING,
                message=f"Binary/compiled file committed",
                file=f.path,
                fix=f"Add '{f.ext}' files to .gitignore",
            ))
        for pattern in generated_patterns:
            if pattern in f.path:
                if f.basename not in ("package-lock.json", "yarn.lock"):
                    findings.append(Finding(
                        rule="MR12", severity=Severity.INFO,
                        message="Possibly generated/vendored file",
                        file=f.path,
                        fix="Consider adding to .gitignore if generated",
                    ))
                break

    return findings


# ---------------------------------------------------------------------------
# Summary stats
# ---------------------------------------------------------------------------

@dataclass
class DiffStats:
    total_files: int = 0
    added_files: int = 0
    modified_files: int = 0
    deleted_files: int = 0
    source_files: int = 0
    test_files: int = 0
    doc_files: int = 0
    total_added_lines: int = 0
    languages: set = field(default_factory=set)

    def from_files(self, files: list[DiffFile]):
        self.total_files = len(files)
        self.added_files = sum(1 for f in files if f.status == "A")
        self.modified_files = sum(1 for f in files if f.status == "M")
        self.deleted_files = sum(1 for f in files if f.status == "D")
        self.source_files = sum(1 for f in files if f.is_source and not f.is_test)
        self.test_files = sum(1 for f in files if f.is_test)
        self.doc_files = sum(1 for f in files if f.is_doc)
        self.total_added_lines = sum(len(f.added_lines) for f in files)

        ext_lang = {".py": "Python", ".js": "JavaScript", ".ts": "TypeScript",
                    ".go": "Go", ".rs": "Rust", ".rb": "Ruby", ".java": "Java",
                    ".kt": "Kotlin", ".swift": "Swift", ".c": "C", ".cpp": "C++",
                    ".cs": "C#", ".php": "PHP"}
        for f in files:
            if f.ext in ext_lang:
                self.languages.add(ext_lang[f.ext])


# ---------------------------------------------------------------------------
# Scoring and grading
# ---------------------------------------------------------------------------

def calculate_score(findings: list[Finding]) -> int:
    if not findings:
        return 100
    penalty = sum(f.severity.weight for f in findings)
    return max(0, 100 - penalty)


def calculate_grade(score: int) -> str:
    if score >= 95:
        return "A+"
    if score >= 90:
        return "A"
    if score >= 80:
        return "B"
    if score >= 70:
        return "C"
    if score >= 60:
        return "D"
    return "F"


GRADE_ORDER = {"A+": 6, "A": 5, "B": 4, "C": 3, "D": 2, "F": 1}


# ---------------------------------------------------------------------------
# Output formatters
# ---------------------------------------------------------------------------

BOLD = "\033[1m"
RESET = "\033[0m"
RED = "\033[91m"
YELLOW = "\033[93m"
BLUE = "\033[94m"
GREEN = "\033[92m"
DIM = "\033[2m"

SEV_COLOR = {
    Severity.ERROR: RED,
    Severity.WARNING: YELLOW,
    Severity.INFO: BLUE,
}


def format_text(findings: list[Finding], stats: DiffStats,
                verbose: bool = False) -> str:
    lines = []
    score = calculate_score(findings)
    grade = calculate_grade(score)

    lines.append(f"\n{BOLD}mergeready{RESET} — Pre-Merge Readiness Check\n")

    # Stats bar
    parts = []
    if stats.added_files:
        parts.append(f"{GREEN}+{stats.added_files} new{RESET}")
    if stats.modified_files:
        parts.append(f"{YELLOW}~{stats.modified_files} modified{RESET}")
    if stats.deleted_files:
        parts.append(f"{RED}-{stats.deleted_files} deleted{RESET}")
    if parts:
        lines.append(f"Files: {', '.join(parts)} ({stats.total_added_lines} lines added)")
    if stats.languages:
        lines.append(f"Languages: {', '.join(sorted(stats.languages))}")
    lines.append(f"Source: {stats.source_files}  Tests: {stats.test_files}  Docs: {stats.doc_files}")

    if not findings:
        lines.append(f"\n{GREEN}{BOLD}✓ Ready to merge!{RESET}  Grade: {grade} ({score}/100)\n")
        return "\n".join(lines)

    # Group by rule
    by_file: dict[str, list[Finding]] = {}
    for f in findings:
        key = f.file or "(project)"
        by_file.setdefault(key, []).append(f)

    for filepath, file_findings in sorted(by_file.items()):
        lines.append(f"\n{BOLD}{filepath}{RESET}")
        for f in sorted(file_findings, key=lambda x: (x.severity.value, x.line)):
            color = SEV_COLOR.get(f.severity, "")
            loc = f":{f.line}" if f.line else ""
            lines.append(f"  {color}{f.severity.value.upper():>7}{RESET}  {f.rule}  {f.message}{loc}")
            if verbose and f.fix:
                lines.append(f"           {DIM}→ {f.fix}{RESET}")

    errors = sum(1 for f in findings if f.severity == Severity.ERROR)
    warnings = sum(1 for f in findings if f.severity == Severity.WARNING)
    infos = sum(1 for f in findings if f.severity == Severity.INFO)

    grade_color = GREEN if score >= 80 else YELLOW if score >= 60 else RED
    lines.append(f"\n{BOLD}Grade: {grade_color}{grade}{RESET} ({score}/100)")
    parts = []
    if errors:
        parts.append(f"{RED}{errors} error{'s' if errors != 1 else ''}{RESET}")
    if warnings:
        parts.append(f"{YELLOW}{warnings} warning{'s' if warnings != 1 else ''}{RESET}")
    if infos:
        parts.append(f"{BLUE}{infos} info{'s' if infos != 1 else ''}{RESET}")
    lines.append(f"Issues: {', '.join(parts)}")

    if errors:
        lines.append(f"\n{RED}✗ Not ready to merge — resolve errors first{RESET}\n")
    elif warnings:
        lines.append(f"\n{YELLOW}⚠ Review warnings before merging{RESET}\n")
    else:
        lines.append(f"\n{GREEN}✓ Ready to merge (minor suggestions only){RESET}\n")

    return "\n".join(lines)


def format_json(findings: list[Finding], stats: DiffStats) -> str:
    score = calculate_score(findings)
    return json.dumps({
        "tool": "mergeready",
        "version": __version__,
        "score": score,
        "grade": calculate_grade(score),
        "ready": not any(f.severity == Severity.ERROR for f in findings),
        "stats": {
            "total_files": stats.total_files,
            "added_files": stats.added_files,
            "modified_files": stats.modified_files,
            "deleted_files": stats.deleted_files,
            "source_files": stats.source_files,
            "test_files": stats.test_files,
            "doc_files": stats.doc_files,
            "added_lines": stats.total_added_lines,
            "languages": sorted(stats.languages),
        },
        "findings": [
            {
                "rule": f.rule,
                "severity": f.severity.value,
                "message": f.message,
                "file": f.file,
                "line": f.line,
                "fix": f.fix,
            }
            for f in findings
        ],
        "summary": {
            "errors": sum(1 for f in findings if f.severity == Severity.ERROR),
            "warnings": sum(1 for f in findings if f.severity == Severity.WARNING),
            "infos": sum(1 for f in findings if f.severity == Severity.INFO),
        },
    }, indent=2)


# ---------------------------------------------------------------------------
# Rules listing
# ---------------------------------------------------------------------------

ALL_RULES = {
    "MR01": ("WARNING", "Debug statements (print, breakpoint, console.log, debugger, etc.)"),
    "MR02": ("INFO", "New TODO/FIXME/HACK/XXX markers"),
    "MR03": ("WARNING/INFO", "Source files without corresponding tests"),
    "MR04": ("ERROR", "Potential secrets/credentials in code"),
    "MR05": ("INFO", "Large new files or changes"),
    "MR06": ("INFO", "Missing type annotations on new public functions"),
    "MR07": ("INFO", "Missing docstrings on new public functions/classes"),
    "MR08": ("WARNING", "Version bumped but CHANGELOG not updated"),
    "MR09": ("INFO/WARN", "CI/CD configuration changes"),
    "MR10": ("ERROR", "Unresolved merge conflict markers"),
    "MR11": ("INFO", "Blocks of commented-out code"),
    "MR12": ("WARNING/INFO", "Binary/generated files committed"),
}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        prog="mergeready",
        description="Pre-Merge Readiness Checker",
    )
    parser.add_argument("paths", nargs="*", default=[],
                        help="Paths to check (default: git diff)")
    parser.add_argument("--branch", "-b", default="",
                        help="Compare against branch (e.g., main, develop)")
    parser.add_argument("--from", dest="from_ref", default="",
                        help="Compare from ref (e.g., HEAD~3, v1.0.0)")
    parser.add_argument("--staged", action="store_true",
                        help="Check only staged changes")
    parser.add_argument("--check", metavar="GRADE", default="",
                        help="CI mode: exit 1 if below GRADE")
    parser.add_argument("--json", action="store_true", help="JSON output")
    parser.add_argument("--verbose", "-v", action="store_true",
                        help="Show fix suggestions")
    parser.add_argument("--severity", choices=["error", "warning", "info"],
                        default="", help="Minimum severity")
    parser.add_argument("--ignore", default="",
                        help="Comma-separated rules to ignore")
    parser.add_argument("--list-rules", action="store_true",
                        help="List all rules")
    parser.add_argument("--version", action="version",
                        version=f"%(prog)s {__version__}")

    args = parser.parse_args()

    if args.list_rules:
        print(f"{'Rule':>6}  {'Severity':<15}  Description")
        print("-" * 70)
        for rid, (sev, desc) in sorted(ALL_RULES.items()):
            print(f"{rid:>6}  {sev:<15}  {desc}")
        return 0

    # Get diff
    files = get_diff_files(
        branch=args.branch,
        from_ref=args.from_ref,
        staged=args.staged or (not args.branch and not args.from_ref),
    )

    if not files:
        if not args.json:
            print(f"\n{BOLD}mergeready{RESET} — No changes detected.\n")
            print("Use --branch main, --from HEAD~3, or --staged to specify what to check.")
        return 0

    # Compute stats
    stats = DiffStats()
    stats.from_files(files)

    # Run all checks
    findings: list[Finding] = []
    findings.extend(check_debug_statements(files))
    findings.extend(check_todo_markers(files))
    findings.extend(check_missing_tests(files))
    findings.extend(check_secrets(files))
    findings.extend(check_large_files(files))
    findings.extend(check_type_hints(files))
    findings.extend(check_docstrings(files))
    findings.extend(check_changelog(files))
    findings.extend(check_ci_config(files))
    findings.extend(check_merge_conflicts(files))
    findings.extend(check_commented_code(files))
    findings.extend(check_file_headers(files))

    # Filter by severity
    if args.severity:
        sev_order = {"error": 3, "warning": 2, "info": 1}
        min_sev = sev_order.get(args.severity, 0)
        findings = [f for f in findings
                     if sev_order.get(f.severity.value, 0) >= min_sev]

    # Filter by ignored rules
    if args.ignore:
        ignored = {r.strip().upper() for r in args.ignore.split(",")}
        findings = [f for f in findings if f.rule not in ignored]

    # Output
    if args.json:
        print(format_json(findings, stats))
    else:
        print(format_text(findings, stats, verbose=args.verbose))

    # CI check
    if args.check:
        score = calculate_score(findings)
        grade = calculate_grade(score)
        threshold = args.check.upper()
        if GRADE_ORDER.get(grade, 0) < GRADE_ORDER.get(threshold, 0):
            return 1

    return 1 if any(f.severity == Severity.ERROR for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
