"""Rerun a failed workflow run when only setup steps failed.

A job that fails in a setup step (GitHub provisioning the runner, the
checkout, a package install, setting up uv, an artifact upload) failed
because of the runner or the network, and the same commit passes on a
fresh runner. A job that fails in any other step failed because of the
code under test: rerunning it would at best fail again and at worst turn
a flaky test green. `varintdev rerun RUN_ID` therefore reruns a run's
failed jobs only when every failure is a setup failure, and only for the
run's first attempt. The rerun-setup-failures workflow calls it whenever
a CI or nightly run fails.

Setup steps are recognized by name. GitHub names its own steps "Set up
job", "Complete job" and "Post <step>"; the workflows name their setup
steps "Checkout ...", "Install ...", "Set up ..." and "Upload ...", and
no build, test or analysis step starts with those words. A job that
failed with no failed step lost its runner. A cancelled or timed-out job
may be a hung test, so it counts as a check failure. A workflow that
names an action version that does not exist also fails at "Set up job",
but GitHub annotates the job "Unable to resolve action", and it fails
the same way on every runner. The summary jobs' "Fail if any job did not
succeed" step restates the other jobs' results, so a job whose only
failure is that step is not reported.
"""

from dataclasses import dataclass
from enum import StrEnum

from varintdev import github

SETUP_STEP_PREFIXES = (
    "Set up ",
    "Checkout ",
    "Install ",
    "Upload ",
    "Post ",
    "Complete job",
)
SUMMARY_STEP = "Fail if any job did not succeed"
WORKFLOW_ERRORS = ("Unable to resolve action",)

_PASSED = frozenset({"success", "skipped", "neutral"})


class Cause(StrEnum):
    # The runner or the network failed; a fresh runner can pass the job.
    SETUP = "setup"
    # A build, test or analysis step failed; only a code change fixes it.
    CHECK = "check"
    # The workflow file is invalid; only a workflow change fixes it.
    WORKFLOW = "workflow"


LEGEND = (
    "setup: runner or network, a rerun can pass; "
    "check: build, test or analysis; workflow: invalid workflow file"
)


def is_setup_step(name: str) -> bool:
    return name.startswith(SETUP_STEP_PREFIXES)


@dataclass(frozen=True, slots=True)
class Failure:
    job: github.Job
    cause: Cause
    steps: tuple[str, ...]

    def describe(self) -> str:
        if self.steps:
            where = ", ".join(self.steps)
        elif self.job.conclusion == "failure":
            where = "no step failed (the runner was lost)"
        else:
            where = f"job {self.job.conclusion}"
        return f"{self.cause:<8}  {self.job.name}: {where}"


def _unpassed(job: github.Job) -> bool:
    return job.conclusion is not None and job.conclusion not in _PASSED


def _cause(job: github.Job, steps: tuple[str, ...], invalid: set[str]) -> Cause:
    if job.name in invalid:
        return Cause.WORKFLOW
    if job.conclusion == "failure" and all(map(is_setup_step, steps)):
        return Cause.SETUP
    return Cause.CHECK


def failures(
    jobs: list[github.Job], annotations: list[github.Annotation]
) -> list[Failure]:
    """Every completed job that did not pass, and why; summary gates excluded."""
    invalid = {
        a.job
        for a in annotations
        if a.level == "failure" and a.message.startswith(WORKFLOW_ERRORS)
    }
    found: list[Failure] = []
    for job in filter(_unpassed, jobs):
        steps = tuple(s.name for s in job.failed_steps)
        if steps and all(name == SUMMARY_STEP for name in steps):
            continue
        found.append(Failure(job, _cause(job, steps, invalid), steps))
    return found


def rerun(run_id: int, *, dry_run: bool = False) -> int:
    """Rerun the run's failed jobs if only setup steps failed; 0 unless gh fails."""
    run = github.get_run(run_id)
    print(f"Run {run.id}, attempt {run.attempt}: {run.title}")
    print(f"  {run.url}")
    print(f"  {run.status} {run.conclusion or ''}")
    if run.status != "completed" or run.conclusion != "failure":
        print("Not rerun: the run did not fail.")
        return 0

    jobs = github.jobs(run.id)
    notes = [a for job in filter(_unpassed, jobs) for a in github.annotations(job)]
    found = failures(jobs, notes)
    print(f"Failed jobs ({LEGEND}):")
    print("\n".join(f"  {f.describe()}" for f in found) or "  none")
    causes = {f.cause for f in found}
    if not found:
        print("Not rerun: no failed job to rerun.")
    elif Cause.WORKFLOW in causes:
        print("Not rerun: the workflow is invalid; fix the workflow file.")
    elif Cause.CHECK in causes:
        print("Not rerun: a build, test or analysis step failed.")
    elif run.attempt > 1:
        print("Not rerun: this attempt is already a rerun.")
    elif dry_run:
        print("Would rerun the failed jobs on fresh runners.")
    else:
        github.rerun_failed_jobs(run.id)
        print("Reran the failed jobs on fresh runners.")
    return 0
