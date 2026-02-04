# mergeready

**Pre-Merge Readiness Checker** — catch the stuff that wastes reviewer time before it gets to code review.

Zero dependencies. Single file. Python 3.9+.

## Why?

Code review is the #1 bottleneck in software development. Every reviewer has seen it: PRs with `console.log()` left in, missing tests, TODO markers, leaked secrets, and no changelog update despite a version bump.

With AI/vibe coding generating PRs at scale, these issues multiply. **mergeready** catches them automatically — before the PR is opened.

Different from:
- **patchaudit** — focuses on *security* of changes (auth removal, dangerous patterns)
- **changescope** — focuses on *scope/size* of changes (split suggestions)
- **mergeready** — focuses on *quality/completeness* of changes (ready to review?)

## Quick Start

```bash
# Check staged changes (default)
python mergeready.py

# Compare against main branch
python mergeready.py --branch main

# Check last 3 commits
python mergeready.py --from HEAD~3

# Verbose with fix suggestions
python mergeready.py -v --branch main

# CI mode — fail if below B
python mergeready.py --check B --branch main

# JSON output
python mergeready.py --json --branch main
```

## Example Output

```
mergeready — Pre-Merge Readiness Check

Files: +1 new, ~1 modified (26 lines added)
Languages: Python
Source: 2  Tests: 0  Docs: 0

app.py
    ERROR  MR04  Potential GitHub PAT in code:13
  WARNING  MR01  Debug statement: breakpoint():10
  WARNING  MR01  Debug statement: print() statement:9
     INFO  MR02  New TODO marker: add input validation:11
     INFO  MR07  Public function 'process_data' missing docstring:8
     INFO  MR11  Block of 4 lines of commented-out code:16

utils.py
  WARNING  MR03  New source file without test
     INFO  MR06  Function 'format_output' missing return type annotation:2

Grade: D (63/100)
Issues: 1 error, 4 warnings, 15 infos

✗ Not ready to merge — resolve errors first
```

## Rules (12)

| Rule | Severity | Description |
|------|----------|-------------|
| MR01 | WARNING | Debug statements: `print()`, `breakpoint()`, `console.log()`, `debugger`, `pdb`, `binding.pry`, `dbg!()`, etc. |
| MR02 | INFO | New `TODO`/`FIXME`/`HACK`/`XXX` markers in added code |
| MR03 | WARN/INFO | Source files without corresponding test files |
| MR04 | ERROR | Secrets/credentials: GitHub PATs, OpenAI keys, AWS keys, Slack tokens, private keys, passwords |
| MR05 | INFO | Large new files (>500 lines) or large changes (>300 lines) |
| MR06 | INFO | New public Python functions missing type annotations |
| MR07 | INFO | New public Python functions/classes missing docstrings |
| MR08 | WARNING | Version bumped but CHANGELOG not updated |
| MR09 | INFO/WARN | CI/CD configuration changes that need review |
| MR10 | ERROR | Unresolved merge conflict markers (`<<<<<<<`, `=======`, `>>>>>>>`) |
| MR11 | INFO | Blocks of commented-out code (3+ consecutive lines) |
| MR12 | WARN/INFO | Binary/compiled or generated files committed |

## Language Support

Debug statement detection works across:
- **Python**: `print()`, `breakpoint()`, `pdb.set_trace()`, `ipdb`
- **JavaScript/TypeScript**: `console.log()`, `console.debug()`, `debugger`, `alert()`
- **Go**: `fmt.Print()`, `spew.Dump()`
- **Ruby**: `binding.pry`, `byebug`, `puts`, `pp`
- **Rust**: `dbg!()`, debug `println!`

Test file detection works across Python, JS/TS, Go, and Ruby naming conventions.

## CLI Options

```
Options:
  --branch, -b BRANCH  Compare against branch (e.g., main)
  --from REF           Compare from ref (e.g., HEAD~3, v1.0.0)
  --staged             Check only staged changes (default if no branch/from)
  --check GRADE        CI mode: exit 1 if below GRADE (A+/A/B/C/D/F)
  --json               JSON output
  -v, --verbose        Show fix suggestions
  --severity LEVEL     Minimum severity (error/warning/info)
  --ignore RULES       Comma-separated rules to skip (e.g., MR06,MR07)
  --list-rules         List all rules
```

## CI Integration

```yaml
# GitHub Actions — check PRs
- name: Merge Readiness Check
  run: python mergeready.py --check B --branch ${{ github.base_ref }}

# Pre-commit hook
- repo: local
  hooks:
    - id: mergeready
      name: mergeready
      entry: python mergeready.py --staged --check C
      language: python
      pass_filenames: false
```

## License

MIT
