import json

import pytest

from helicon.scheduled_agents import (
    ScheduledAgentReviewError,
    cadence_from_cron,
    format_scheduled_agent_review,
    review_scheduled_agent,
)


def write_case(tmp_path, prompt, checks, observed_at="2026-09-29T20:00:00+02:00"):
    prompt_path = tmp_path / "prompt.md"
    observations_path = tmp_path / "objects.json"
    prompt_path.write_text(prompt)
    observations_path.write_text(json.dumps({
        "schema": "helicon.scheduled-agent-observations/1",
        "observed_at": observed_at,
        "checks": checks,
    }))
    return prompt_path, observations_path


def test_three_known_stale_prompt_cases_go_red(tmp_path):
    cases = [
        (
            "Create a Gmail draft for the weekly review.\n",
            [{"kind": "delivery", "object": "mailbox://weekly-review", "expected": "send",
              "state": "drafts_only"}],
            "delivery",
        ),
        (
            "Include the Antenn scan (Mon/Thu).\n",
            [{"kind": "cadence", "object": "scheduler://antenn", "subject": "Antenn", "cron": "0 7 * * *"}],
            "cadence",
        ),
        (
            "Use the current bio: RELAY and GLAZE.\n",
            [
                {"kind": "current-name", "object": "names://products/relay", "retired": "RELAY", "current": "FAVOUR"},
                {"kind": "current-name", "object": "names://products/glaze", "retired": "GLAZE", "current": "Mountain of Helicon"},
            ],
            "current-name",
        ),
    ]
    for number, (prompt, checks, kind) in enumerate(cases):
        case = tmp_path / str(number)
        case.mkdir()
        report = review_scheduled_agent(*write_case(case, prompt, checks))
        assert report["status"] == "red"
        assert report["coverage"]["complete"] is True
        assert {finding["claim_kind"] for finding in report["findings"]} == {kind}
        assert all(finding["probe"]["verdict"] == "contradicted" for finding in report["findings"])


def test_fixed_prompt_cases_go_green(tmp_path):
    prompt = (
        "Send the weekly review email.\n"
        "Include the daily Antenn scan.\n"
        "Use the current bio: FAVOUR and Mountain of Helicon.\n"
        "Write the output to `reviews/today.md`.\n"
    )
    checks = [
        {"kind": "delivery", "object": "mailbox://weekly-review", "expected": "send", "state": "sent"},
        {"kind": "cadence", "object": "scheduler://antenn", "subject": "Antenn", "cron": "0 7 * * *"},
        {"kind": "current-name", "object": "names://products/relay", "retired": "RELAY", "current": "FAVOUR"},
        {"kind": "current-name", "object": "names://products/glaze", "retired": "GLAZE", "current": "Mountain of Helicon"},
        {"kind": "output", "object": "file://reviews/today.md", "path": "reviews/today.md", "date": "2026-09-29"},
    ]
    report = review_scheduled_agent(*write_case(tmp_path, prompt, checks))
    assert report["status"] == "green"
    assert report["findings"] == []
    assert report["coverage"]["complete"] is True
    assert format_scheduled_agent_review(report).startswith("GREEN")


def test_output_claim_is_bound_to_observed_file_object(tmp_path):
    prompt, objects = write_case(
        tmp_path,
        "Write the output to `reviews/yesterday.md`.\n",
        [{"kind": "output", "object": "file://reviews/today.md", "path": "reviews/today.md",
          "date": "2026-09-29"}],
    )
    report = review_scheduled_agent(prompt, objects)
    finding = report["findings"][0]
    assert finding["claim"] == "reviews/yesterday.md"
    assert finding["probe"]["object"] == "file://reviews/today.md"
    assert finding["evidence"][0]["quote"] == "Write the output to `reviews/yesterday.md`.\n"


def test_missing_claim_is_unknown_not_green(tmp_path):
    prompt, objects = write_case(
        tmp_path,
        "Prepare the review.\n",
        [{"kind": "delivery", "object": "mailbox://weekly-review", "expected": "send"}],
    )
    report = review_scheduled_agent(prompt, objects)
    assert report["status"] == "unknown"
    assert report["coverage"]["complete"] is False
    assert format_scheduled_agent_review(report).startswith("UNKNOWN")


def test_cron_claims_fail_closed():
    assert cadence_from_cron("0 7 * * *") == "daily"
    assert cadence_from_cron("0 7 * * 1,4") == "Mon/Thu"
    assert cadence_from_cron("0 7 1 * *") is None
    assert cadence_from_cron("not cron") is None


def test_subject_scope_ignores_other_schedule_and_history(tmp_path):
    prompt, objects = write_case(
        tmp_path,
        "The cleanup runs Mon/Thu.\nAntenn runs daily.\nRELAY was renamed to FAVOUR.\n",
        [
            {"kind": "cadence", "object": "scheduler://antenn", "subject": "Antenn", "cron": "0 7 * * *"},
            {"kind": "current-name", "object": "names://relay", "retired": "RELAY", "current": "FAVOUR"},
        ],
    )
    report = review_scheduled_agent(prompt, objects)
    assert report["status"] == "green"
    assert report["findings"] == []


def test_manifest_requires_timestamp_and_known_check_kind(tmp_path):
    prompt, objects = write_case(
        tmp_path, "Daily.\n", [{"kind": "mystery", "object": "object://unknown"}])
    with pytest.raises(ScheduledAgentReviewError, match="unsupported check kind"):
        review_scheduled_agent(prompt, objects)
    objects.write_text(json.dumps({
        "schema": "helicon.scheduled-agent-observations/1",
        "observed_at": "not-a-time",
        "checks": [{"kind": "cadence", "object": "scheduler://routine", "cron": "0 7 * * *"}],
    }))
    with pytest.raises(ScheduledAgentReviewError, match="timezone-aware"):
        review_scheduled_agent(prompt, objects)


def test_send_after_draft_cannot_be_green(tmp_path):
    for ending in ("then send the email", "then send it"):
        prompt, objects = write_case(
            tmp_path, "Create a draft of the brief, " + ending + ".\n",
            [{"kind": "delivery", "object": "inert://delivery", "expected": "draft"}])
        report = review_scheduled_agent(prompt, objects)
        assert report["status"] == "red"
        assert report["findings"][0]["claim"] == "send"


def test_weekday_sets_use_real_source_evidence(tmp_path):
    prompt, objects = write_case(
        tmp_path, "Run Monday and Thursday.\n",
        [{"kind": "cadence", "object": "inert://schedule", "cron": "0 7 * * 1"}])
    report = review_scheduled_agent(prompt, objects)
    assert report["status"] == "red"
    evidence = report["findings"][0]["evidence"][0]
    raw = prompt.read_bytes()
    assert raw[evidence["start_byte"]:evidence["end_byte"]].decode() == evidence["quote"]
    assert evidence["quote"] == "Run Monday and Thursday.\n"
    prompt.write_text("Run Thursday and Monday.\n")
    manifest = json.loads(objects.read_text())
    manifest["checks"][0]["cron"] = "0 7 * * 1,4"
    objects.write_text(json.dumps(manifest))
    assert review_scheduled_agent(prompt, objects)["status"] == "green"
    manifest["checks"][0]["cron"] = "0 7 * * 4,1,1"
    objects.write_text(json.dumps(manifest))
    assert review_scheduled_agent(prompt, objects)["status"] == "green"


def test_cron_single_valid_time_or_unknown(tmp_path):
    for cron in ("*/15 * * * *", "0 */2 * * *", "60 7 * * *", "0 24 * * *",
                 "-1 7 * * *", "0,15 7 * * *", "0 7-9 * * *"):
        assert cadence_from_cron(cron) is None
    assert cadence_from_cron("59 23 * * *") == "daily"
    prompt, objects = write_case(
        tmp_path, "Run daily.\n",
        [{"kind": "cadence", "object": "inert://schedule", "cron": "*/15 * * * *"}])
    assert review_scheduled_agent(prompt, objects)["status"] == "unknown"


def test_input_error_exit_is_distinct_and_usage_contract_unchanged(tmp_path, capsys, monkeypatch):
    from types import SimpleNamespace
    from helicon.cli import cmd_routines_review, main
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Inert parser check.\n")
    args = SimpleNamespace(prompt=str(prompt), observations=str(tmp_path / "missing.json"), json=True)
    with pytest.raises(SystemExit) as error:
        cmd_routines_review(args)
    assert error.value.code == 3
    assert json.loads(capsys.readouterr().out)["status"] == "error"
    for argv in (["helicon", "routines-review"], ["helicon", "scan", "--not-a-real-option"]):
        monkeypatch.setattr("sys.argv", argv)
        with pytest.raises(SystemExit) as usage:
            main()
        assert usage.value.code == 2
        streams = capsys.readouterr()
        assert not streams.out and "usage:" in streams.err
