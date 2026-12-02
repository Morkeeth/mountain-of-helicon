"""Check scheduled-agent instructions against the objects they describe.

The prompt and observation manifest are inert input.  This module never runs a
prompt, opens a mailbox, reads a scheduler, or edits either object.  A caller
captures those observations separately and names their source in the manifest.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .context_history import HistoryError, read_source_bytes


SCHEMA = "helicon.scheduled-agent-review/1"
OBSERVATIONS_SCHEMA = "helicon.scheduled-agent-observations/1"
MAX_BYTES = 2_000_000


class ScheduledAgentReviewError(ValueError):
    """The requested review cannot make a supported claim."""


def _stable_read(path: Path) -> tuple[bytes, object]:
    try:
        before = path.lstat()
        data = read_source_bytes(path, limit=MAX_BYTES)
        after = path.lstat()
    except FileNotFoundError as exc:
        raise ScheduledAgentReviewError(f"missing input: {path}") from exc
    except (HistoryError, OSError) as exc:
        raise ScheduledAgentReviewError(f"cannot safely read input: {path}") from exc
    if len(data) > MAX_BYTES:
        raise ScheduledAgentReviewError(f"input exceeds {MAX_BYTES} bytes: {path}")
    if (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size) != (
            after.st_dev, after.st_ino, after.st_mtime_ns, after.st_size):
        raise ScheduledAgentReviewError(f"input changed while it was read: {path}")
    try:
        data.decode("utf-8")
    except UnicodeError as exc:
        raise ScheduledAgentReviewError(f"input is not UTF-8 text: {path}") from exc
    return data, after


def _fingerprint(*parts: object) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:24]


def _line_span(path: Path, data: bytes, needle: str) -> dict:
    text = data.decode("utf-8")
    match = re.search(re.escape(needle), text, re.IGNORECASE)
    if match is None:
        raise ScheduledAgentReviewError(f"internal error: claim not found in {path}")
    start = len(text[:match.start()].encode("utf-8"))
    line_start = text.count("\n", 0, match.start()) + 1
    line_end = text.count("\n", 0, match.end()) + 1
    line_lo = text.rfind("\n", 0, match.start()) + 1
    line_hi = text.find("\n", match.end())
    line_hi = len(text) if line_hi == -1 else line_hi + 1
    quote = text[line_lo:line_hi]
    quote_start = len(text[:line_lo].encode("utf-8"))
    return {
        "path": str(path),
        "sha256": hashlib.sha256(data).hexdigest(),
        "line_start": line_start,
        "line_end": line_end,
        "start_byte": quote_start,
        "end_byte": quote_start + len(quote.encode("utf-8")),
        "quote": quote,
    }


def _weekday_name(token: str) -> str | None:
    names = {
        "0": "Sun", "7": "Sun", "1": "Mon", "2": "Tue", "3": "Wed",
        "4": "Thu", "5": "Fri", "6": "Sat",
    }
    return names.get(token)


def cadence_from_cron(cron: str) -> str | None:
    """Return the cadence asserted by a five-field cron expression.

    This intentionally handles only claims the checker can state exactly.  An
    unsupported cron is unknown, never silently treated as daily.
    """
    fields = cron.split()
    if len(fields) != 5:
        return None
    minute, hour, day, month, weekday = fields
    if (not re.fullmatch(r"[0-9]+", minute) or not re.fullmatch(r"[0-9]+", hour)
            or not 0 <= int(minute) <= 59 or not 0 <= int(hour) <= 23
            or day != "*" or month != "*"):
        return None
    if weekday == "*":
        return "daily"
    days = [_weekday_name(part) for part in weekday.split(",")]
    if days and all(days):
        return "/".join(sorted(set(days), key=("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun").index))
    return None


def _prompt_cadence(text: str) -> tuple[str, str] | None:
    lowered = text.lower()
    if re.search(r"\bevery day\b|\bdaily\b", lowered):
        found = re.search(r"\bevery day\b|\bdaily\b", text, re.IGNORECASE)
        return "daily", found.group(0)
    weekdays = re.findall(
        r"\b(mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b",
        text, re.IGNORECASE)
    if not weekdays:
        return None
    normalized = []
    for raw in weekdays:
        day = raw[:3].title()
        if day not in normalized:
            normalized.append(day)
    claim = "/".join(sorted(normalized, key=("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun").index))
    phrase = weekdays[0]
    return claim, phrase


def _delivery_claim(text: str) -> tuple[str, str] | None:
    draft = re.search(r"\b(?:create|save|write|leave)(?:\s+(?:a|the))?\s+(?:gmail\s+|email\s+)?draft\b", text, re.IGNORECASE)
    # Any send mention prevents a draft-only GREEN; negated sends remain a known
    # conservative false-positive limit, not permission to execute the text.
    send = re.search(r"\bsend\b", text, re.IGNORECASE)
    if send:
        return "send", send.group(0)
    if draft:
        return "draft", draft.group(0)
    return None


def _output_claim(text: str) -> tuple[str, str] | None:
    match = re.search(
        r"\b(?:write|save|produce|render)(?:\s+(?:(?:the|an?)\s+)?output)?\s+(?:to|at)\s+`([^`]+)`",
        text, re.IGNORECASE)
    return (match.group(1), match.group(0)) if match else None


def _scoped_text(text: str, item: dict) -> str:
    """Limit a probe to lines naming its subject when the manifest supplies one."""
    subject = item.get("subject")
    if not isinstance(subject, str) or not subject.strip():
        return text
    return "".join(line for line in text.splitlines(keepends=True)
                   if subject.casefold() in line.casefold())


def _current_name_match(text: str, retired: str):
    pattern = re.compile(rf"(?<![\w-]){re.escape(retired)}(?![\w-])", re.IGNORECASE)
    historical = re.compile(
        r"\b(?:formerly|previously|renamed|retired|old name|historical|history|do not use|never use)\b",
        re.IGNORECASE)
    for line in text.splitlines():
        match = pattern.search(line)
        if match and not historical.search(line):
            return match
    return None


def _load_manifest(path: Path) -> tuple[dict, bytes]:
    data, _ = _stable_read(path)
    try:
        manifest = json.loads(data)
    except json.JSONDecodeError as exc:
        raise ScheduledAgentReviewError(f"invalid JSON observations: {path}: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("schema") != OBSERVATIONS_SCHEMA:
        raise ScheduledAgentReviewError(
            f"observations must use schema {OBSERVATIONS_SCHEMA}")
    checks = manifest.get("checks")
    if not isinstance(checks, list) or not checks:
        raise ScheduledAgentReviewError("observations.checks must be a non-empty list")
    return manifest, data


def review_scheduled_agent(prompt_path: str | Path, observations_path: str | Path) -> dict:
    """Return contradicted prompt claims and exact object-backed probes."""
    prompt_path = Path(prompt_path).resolve()
    observations_path = Path(observations_path).resolve()
    prompt_data, _ = _stable_read(prompt_path)
    manifest, observations_data = _load_manifest(observations_path)
    text = prompt_data.decode("utf-8")
    observed_at = manifest.get("observed_at")
    try:
        stamp = datetime.fromisoformat(str(observed_at).replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            raise ValueError
    except (TypeError, ValueError, AttributeError) as exc:
        raise ScheduledAgentReviewError("observed_at must be a timezone-aware ISO timestamp") from exc

    findings = []
    checks = []
    manifest_sha = hashlib.sha256(observations_data).hexdigest()

    def add_finding(kind: str, claim: str, evidence_needle: str, item: dict,
                    observed: object, action: str) -> None:
        evidence = _line_span(prompt_path, prompt_data, evidence_needle)
        obj = item["object"]
        finding_id = _fingerprint(kind, str(prompt_path), claim, obj)
        findings.append({
            "id": finding_id,
            "kind": "scheduled-agent-instruction-drift",
            "claim_kind": kind,
            "title": f"Scheduled-agent {kind} claim is stale",
            "subject": str(prompt_path),
            "predicate": kind,
            "claim": claim,
            "consequence": "The scheduled agent can follow an instruction that no longer matches its operating object.",
            "action": action,
            "evidence": [evidence],
            "probe": {
                "object": obj,
                "operation": item.get("operation", "read-only supplied observation"),
                "observed_at": observed_at,
                "verdict": "contradicted",
                "output": observed,
                "source_path": str(observations_path),
                "source_sha256": manifest_sha,
            },
        })

    for index, item in enumerate(manifest["checks"]):
        if not isinstance(item, dict) or not isinstance(item.get("kind"), str) or not isinstance(item.get("object"), str):
            raise ScheduledAgentReviewError(f"check {index} requires string kind and object")
        kind = item["kind"]
        scoped_text = _scoped_text(text, item)
        check = {"id": f"scheduled-agent:{index}:{kind}", "kind": kind,
                 "object": item["object"], "status": "success"}
        if kind == "delivery":
            expected = item.get("expected")
            if expected not in ("draft", "send"):
                raise ScheduledAgentReviewError(f"check {index} delivery expected must be draft or send")
            prompt_claim = _delivery_claim(scoped_text)
            if prompt_claim is None:
                check["status"] = "unknown"
            elif prompt_claim[0] != expected:
                add_finding(kind, prompt_claim[0], prompt_claim[1], item,
                            {"expected": expected, "prompt_claim": prompt_claim[0],
                             "state": item.get("state")},
                            f"Change the delivery instruction to {expected}; then observe a real run at {item['object']}.")
        elif kind == "cadence":
            cron = item.get("cron")
            actual = cadence_from_cron(cron) if isinstance(cron, str) else None
            prompt_claim = _prompt_cadence(scoped_text)
            if actual is None or prompt_claim is None:
                check["status"] = "unknown"
            elif prompt_claim[0] != actual:
                add_finding(kind, prompt_claim[0], prompt_claim[1], item,
                            {"cron": cron, "cadence": actual, "prompt_claim": prompt_claim[0]},
                            f"Change the cadence claim to {actual}, or change the scheduler object deliberately.")
        elif kind == "current-name":
            retired, current = item.get("retired"), item.get("current")
            if not all(isinstance(v, str) and v for v in (retired, current)):
                raise ScheduledAgentReviewError(f"check {index} current-name requires retired and current")
            match = _current_name_match(scoped_text, retired)
            if match:
                add_finding(kind, match.group(0), match.group(0), item,
                            {"retired": retired, "current": current},
                            f"Replace the current claim {retired!r} with {current!r}; keep history explicitly labelled as history.")
        elif kind == "output":
            actual_path = item.get("path")
            if not isinstance(actual_path, str) or not actual_path:
                raise ScheduledAgentReviewError(f"check {index} output requires path")
            prompt_claim = _output_claim(scoped_text)
            if prompt_claim is None:
                check["status"] = "unknown"
            elif prompt_claim[0] != actual_path:
                add_finding(kind, prompt_claim[0], prompt_claim[1], item,
                            {"path": actual_path, "prompt_claim": prompt_claim[0],
                             "date": item.get("date")},
                            f"Change the promised output path to {actual_path}, or restore the producer deliberately.")
        else:
            raise ScheduledAgentReviewError(f"unsupported check kind: {kind}")
        checks.append(check)

    return {
        "schema": SCHEMA,
        "prompt": {"path": str(prompt_path), "sha256": hashlib.sha256(prompt_data).hexdigest()},
        "observations": {"path": str(observations_path), "sha256": manifest_sha,
                         "observed_at": observed_at},
        "status": "red" if findings else ("unknown" if any(c["status"] == "unknown" for c in checks) else "green"),
        "findings": findings,
        "coverage": {"checks": checks,
                     "complete": all(c["status"] == "success" for c in checks)},
    }


def format_scheduled_agent_review(report: dict) -> str:
    if report["status"] == "green":
        return "GREEN no contradicted scheduled-agent instruction claims"
    if report["status"] == "unknown" and not report["findings"]:
        unknown = [c for c in report["coverage"]["checks"] if c["status"] == "unknown"]
        return "UNKNOWN " + ", ".join(f"{c['kind']} at {c['object']}" for c in unknown)
    lines = []
    for item in report["findings"]:
        probe = item["probe"]
        lines.append(
            f"RED [{item['claim_kind']}] claim={item['claim']!r} "
            f"object={probe['object']} observed={json.dumps(probe['output'], ensure_ascii=False, sort_keys=True)}")
    return "\n".join(lines)
