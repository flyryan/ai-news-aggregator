"""How the panel's re-runs sit next to every other run of the daily workflow.

A re-run asked for in the panel publishes nothing, so it must neither cancel
another run nor be cancelled by one. Every other run behaves as it always did.

  python3 -m unittest tests.rerun_workflow_test -v
"""

import re
import unittest
from pathlib import Path

import yaml

from admin_service.reruns import PIPELINE_STEP
from admin_service.runs import asked_for

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
DAILY = yaml.safe_load((WORKFLOWS / "daily-pipeline.yml").read_text())
INPUTS = DAILY[True]["workflow_dispatch"]["inputs"]  # YAML reads "on" as true
STEPS = {step["name"]: step for step in DAILY["jobs"]["daily-pipeline"]["steps"]}


class _Context(dict):
    __getattr__ = dict.get


def evaluate(text, event="workflow_dispatch", run_id=1, env=None, **given):
    """A workflow expression, with the few operators this file uses.

    GitHub's && and || return an operand and treat '' and null as false, as
    Python does. Its == turns null and false both into 0, so `inputs.x == false`
    would hold for a scheduled run; that form is refused here.
    """
    inputs = _Context()
    if event == "workflow_dispatch":  # GitHub fills in the defaults
        inputs.update({name: spec.get("default", "") for name, spec in INPUTS.items()})
        inputs.update(given)
    names = {
        "github": _Context(event_name=event, run_id=run_id, ref="refs/heads/main"),
        "inputs": inputs, "env": _Context(env or {}), "format": lambda form, *a: form.format(*a),
        "steps": _Context(schedule_gate=_Context(outputs=_Context(should_run="true"))),
    }

    def value(match):
        code = match[1].strip()
        assert "== false" not in code and "== true" not in code, code
        code = code.replace("&&", " and ").replace("||", " or ")
        code = re.sub(r"!(?!=)", " not ", code)
        return eval(code, {"__builtins__": {}}, names)  # noqa: S307 - this repository's own file

    whole = re.fullmatch(r"\$\{\{(.*)\}\}", text, re.S)
    return value(whole) if whole else re.sub(r"\$\{\{(.*?)\}\}", lambda m: str(value(m)), text)


def group(**given):
    return evaluate(DAILY["concurrency"]["group"], **given)


def cancels(**given):
    return bool(evaluate(DAILY["concurrency"]["cancel-in-progress"], **given))


RERUN = {"target_date": "2026-12-29", "commit_outputs": False, "supersede": False,
         "requested_by": "panel 7"}


class ConcurrencyTest(unittest.TestCase):
    def test_a_panel_rerun_shares_its_group_with_nothing(self):
        mine = group(run_id=5, **RERUN)
        others = [group(event="schedule", run_id=6), group(run_id=6), group(run_id=6, **RERUN)]
        self.assertNotIn(mine, others)
        self.assertFalse(cancels(**RERUN))

    def test_every_other_run_behaves_as_before(self):
        usual = "daily-pipeline-refs/heads/main"
        self.assertEqual((usual, False), (group(event="schedule"), cancels(event="schedule")))
        self.assertEqual((usual, True), (group(), cancels()))
        self.assertEqual((usual, True), (group(commit_outputs=False), cancels(commit_outputs=False)))

    def test_a_run_that_publishes_never_leaves_the_common_group(self):
        self.assertEqual("daily-pipeline-refs/heads/main", group(supersede=False))
        self.assertFalse(cancels(supersede=False), "it waits its turn instead")


class NameTest(unittest.TestCase):
    """The run's name is how the panel knows its date and who asked for it."""

    def name(self, **given):
        return {"display_title": evaluate(DAILY["run-name"], **given),
                "event": given.get("event", "workflow_dispatch"),
                "created_at": "2026-12-30T08:00:05Z"}

    def test_names(self):
        self.assertEqual(("2026-12-29", "panel 7"), asked_for(self.name(**RERUN)))
        self.assertEqual(("2026-12-30", "schedule"), asked_for(self.name(event="schedule")))
        self.assertEqual(("2026-12-28", None), asked_for(self.name(target_date="2026-12-28")))
        self.assertEqual(("2026-12-30", None), asked_for(self.name()))

    def test_the_watchdog_says_that_it_asked(self):
        text = (WORKFLOWS / "pipeline-watchdog.yml").read_text()
        [dispatch] = re.findall(r"gh workflow run .*?\n\s+echo", text, re.S)
        given = dict(re.findall(r"-f (\w+)=\"?([^\s\"]+)", dispatch))
        self.assertEqual("watchdog", given["requested_by"])
        self.assertNotIn("supersede", given)
        self.assertLessEqual(set(given), set(INPUTS))

    def test_a_rerun_does_not_keep_the_watchdog_from_repairing_today(self):
        text = (WORKFLOWS / "pipeline-watchdog.yml").read_text()
        for status in ("queued", "in_progress"):
            [query] = re.findall(rf"--status {status} .*?\|\| echo 0", text, re.S)
            self.assertIn("displayTitle", query)
            self.assertIn('startswith("Daily Pipeline · ")', query)
            self.assertIn('contains(" · panel ")', query)


class ArtifactTest(unittest.TestCase):
    def runs(self, name, **given):
        commits = given.get("commit_outputs", True)
        return bool(evaluate("${{ " + STEPS[name]["if"] + " }}",
                             env={"COMMIT_OUTPUTS": str(commits).lower()}, **given))

    def test_a_rerun_uploads_only_the_report_it_made(self):
        step = STEPS["Upload the report for review"]
        self.assertTrue(self.runs(step["name"], **RERUN))
        self.assertFalse(self.runs("Upload generated outputs without committing", **RERUN))
        self.assertEqual("report-for-review", step["with"]["name"])
        self.assertEqual("error", step["with"]["if-no-files-found"])
        self.assertEqual(["web/data/2026-12-29", "config/model_releases.yaml"],
                         evaluate(step["with"]["path"], **RERUN).split())

    def test_other_runs_upload_what_they_did_before(self):
        full = "Upload generated outputs without committing"
        self.assertTrue(self.runs(full, commit_outputs=False))
        self.assertFalse(self.runs(full))
        for given in ({}, {"event": "schedule"}, {"commit_outputs": False}, {"supersede": False}):
            with self.subTest(given):
                self.assertFalse(self.runs("Upload the report for review", **given))

    def test_the_panel_knows_the_pipelines_step_by_its_name(self):
        self.assertIn(PIPELINE_STEP, STEPS)

    def test_it_is_uploaded_only_after_the_report_passed_its_check(self):
        names = list(STEPS)
        self.assertLess(names.index("Validate generated report (publish gate)"),
                        names.index("Upload the report for review"))
        self.assertNotIn("always()", STEPS["Upload the report for review"]["if"])


if __name__ == "__main__":
    unittest.main()
