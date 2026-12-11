# v0 deployment verification

## 0.2.0rc1 installed candidate, 2026-12-11

Linux / Python 3.12 / bubblewrap passed 126 regressions, 14 isolation checks, 17 native checks, 21 business-workflow checks, 9 supervisor and 9 continuation checks. All 16 update checks passed. Copy migration preserved 34 scientific records and four previously eligible proofs from the published v0 fixture.

The workbench was exercised through the installed CLI, including attaching an exact assessment from the SDK history archive. Private historical replay matched nine prior dispositions. A controlled withdrawal of margin evidence changed seven cases and the case history was retained. All verification used zero provider calls and no field execution. The macOS matching candidate remains pending CI. [Verification summary](verification/v0.2.0rc1.json).

v0 is verified locally on Linux with bubblewrap and Python3.12. This receipt covers local Linux; use the matching-commit CI results for macOS. All engineering checks use local fixtures and zero external model calls.

| Check | Count |
|---|---:|
| Regression tests | 76 |
| Linux isolation | 14 |
| Two-stage acceptance | 17 |
| Business workflow | 21 |
| Continuous supervisor | 9 |
| Continuation | 9 |
| Cross-layer update compatibility | 11 |

The 76 regression cases comprise 74 passes and 2 optional historical-bundle skips; mandatory synthetic migration coverage passed.

The installed wheel additionally passes CLI/preflight, dependency checks and the actual two-stage fixture outside its source directory. Source archives are checked for fixed-engine integrity, necessary deployment files, version consistency and excluded private/runtime files. Machine-readable results are recorded in [verification/v0.json](verification/v0.json).

To reproduce, install the tested requirements and package in a new Python3.12 environment, then run the commands in [CONTRIBUTING.md](CONTRIBUTING.md). Output directories must not already exist. An actual deployment upgrade additionally requires a drained predecessor, explicit copy migration and the deployment-copy mode of tests/update_compatibility.py before a changed paid run.

These checks establish their engineering coverage. They do not certify the correctness of business mechanisms or completion of a continuous 24-hour experiment. See [evaluation scope](docs/EVALUATION.md).
