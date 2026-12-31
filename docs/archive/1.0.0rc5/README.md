# Agent Recovery Bench 1.0.0rc5

This is the archive of one release of Agent Recovery Bench, an offline benchmark of how an agent recovers after a missing tool reply or an interrupted session. Its cases are synthetic.

| | |
|---|---|
| Release | [1.0.0rc5](https://github.com/ankitgoelcmu/agent-recovery-bench/releases/tag/v1.0.0rc5), published 2026-12-30 |
| Tag | `v1.0.0rc5` |
| Commit | `711c83a432b4686d9dfd46ca99f649b8cf8931dd` |
| Author | Ankit Goel |
| License | Apache License 2.0, in `LICENSE` of the source and of both distributions |

## Cite this version as 1.0.0rc5

The `CITATION.cff` inside the source and the source distribution says `1.0.0rc4`. That is a mistake in the release: **this archive is 1.0.0rc5**. The released files are kept as they were published, so the mistake is still in them. Use the version and the DOI on the page of this archive.

## Files

| File | Contents |
|---|---|
| `agent-recovery-bench-1.0.0rc5-source.tar` | Every file of the commit, from `git archive` |
| `agent_recovery_bench-1.0.0rc5-py3-none-any.whl` | The released wheel, unchanged |
| `agent_recovery_bench-1.0.0rc5.tar.gz` | The released source distribution, unchanged |
| `SHA256SUMS` | The checksum of every other file |

Nothing that was added to the project after this commit is here.

## Versions inside the release

The suites and report formats have versions of their own, which did not change with this release.

| Part | Version | Cases |
|---|---|---|
| Simulator | implementation 1.0.0rc3, dataset 1.0.0, scoring 1.0.0, report schema 1.0.0 | 240 |
| Recovery Lab, reimbursements | `arb-lab/0.1` | 30 |
| Recovery Lab, checkout and rollback | `arb-workflows/1` | 15 and 6 |
| Paired suite of those 51 Lab cases | `arb-pairs/0.1` | 40 pairs and 11 exceptions |
| Retained agent pair | `arb-agent/0.1` | 2 |

`arb capabilities --json` prints the versions that `arb gate` reads.

## Verify the files

In the folder with the downloaded files:

```sh
sha256sum --check --strict SHA256SUMS
```

On macOS use `shasum -a 256 --check --strict SHA256SUMS`. Each line has to end with `OK`. A changed file is reported as `FAILED`, and the command does not exit with 0.

The commit is also written into the source archive:

```sh
git get-tar-commit-id < agent-recovery-bench-1.0.0rc5-source.tar
```

## Run it offline

Python 3.12 or later is needed, and no other package:

```sh
python -m pip install --no-index agent_recovery_bench-1.0.0rc5-py3-none-any.whl
arb demo
python -I -m arb_recovery_lab.conformance
```

## Earlier archive

Version 1.0.0rc2 has a record of its own, [10.5281/zenodo.25587041](https://doi.org/10.5281/zenodo.25587041). It stays the one to cite for runs of that version.
