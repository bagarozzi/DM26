"""Deterministic Neuro-Symbolic Policy Gate and output budgeter.

Every operational MCP tool validates its arguments through ``PolicyGate`` before
reaching any ``OpsProvider`` and passes its output through ``sanitize_and_budget``
before returning text to the LLM.
"""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path

from chores.mcp.config import DEFAULT_REPO_ROOT, PolicyConfig


class PolicyViolation(Exception):
    """Raised when a tool invocation violates a rule in ``config/policy.yaml``."""


class PolicyGate:
    """Enforces read-only allowlists, path jails, query caps, and output budgets."""

    def __init__(self, config: PolicyConfig, *, repo_root: Path = DEFAULT_REPO_ROOT) -> None:
        self.config = config
        self.repo_root = repo_root.resolve()
        self._resolved_roots: tuple[Path, ...] = tuple(
            (root if root.is_absolute() else self.repo_root / root).resolve()
            for root in config.filesystem.allowed_roots
        )
        self._redaction_regexes: tuple[re.Pattern[str], ...] = tuple(
            re.compile(pattern) for pattern in config.redaction.patterns
        )

    @property
    def allowed_roots(self) -> tuple[Path, ...]:
        return self._resolved_roots

    def _matches_denied_glob(self, candidate: Path) -> str | None:
        posix_lower = candidate.as_posix().lower()
        name_lower = candidate.name.lower()
        parts_lower = [part.lower() for part in candidate.parts]

        for pattern in self.config.filesystem.denied_globs:
            pat_lower = pattern.lower()
            stripped = pat_lower.removeprefix("**/")
            if fnmatch.fnmatchcase(posix_lower, pat_lower):
                return pattern
            if fnmatch.fnmatchcase(name_lower, stripped):
                return pattern
            if any(fnmatch.fnmatchcase(part, stripped) for part in parts_lower):
                return pattern
        return None

    def validate_wiki_path(self, page_path: str, wiki_root: Path) -> Path:
        """Validate a relative path inside ``knowledge/wiki/`` (no traversal, ``.md`` only)."""
        cleaned = page_path.strip()
        if not cleaned:
            raise PolicyViolation("page_path must not be empty. Start with 'index.md'.")

        raw = Path(cleaned)
        if raw.is_absolute():
            raise PolicyViolation(
                f"page_path '{page_path}' must be relative to the wiki root (e.g. 'index.md')."
            )

        resolved_root = wiki_root.resolve()
        resolved_target = (resolved_root / raw).resolve()
        if not resolved_target.is_relative_to(resolved_root):
            raise PolicyViolation(
                f"Path traversal blocked: '{page_path}' escapes the wiki directory."
            )
        if resolved_target.suffix.lower() != ".md":
            raise PolicyViolation(
                f"Only Markdown ('.md') wiki pages may be read; got '{page_path}'."
            )
        return resolved_target

    def validate_homelab_path(self, raw_path: str) -> Path:
        """Resolve a host path and verify it sits inside ``allowed_roots`` and isn't denied."""
        cleaned = raw_path.strip()
        if not cleaned:
            allowed_str = ", ".join(str(r) for r in self._resolved_roots)
            raise PolicyViolation(f"path must not be empty. Allowed roots: [{allowed_str}]")

        candidate = Path(cleaned).expanduser()
        if not candidate.is_absolute():
            candidate = self.repo_root / candidate
        resolved = candidate.resolve()

        if not any(resolved.is_relative_to(root) for root in self._resolved_roots):
            allowed_str = ", ".join(str(r) for r in self._resolved_roots)
            raise PolicyViolation(
                f"Path '{raw_path}' is outside allowed_roots: [{allowed_str}]."
            )

        if matched := self._matches_denied_glob(resolved):
            raise PolicyViolation(
                f"Access denied: '{resolved.name}' matches blocked secret pattern '{matched}'."
            )

        return resolved

    def validate_file_lines(self, max_lines: int) -> int:
        cap = self.config.filesystem.max_file_lines
        if max_lines < 1 or max_lines > cap:
            raise PolicyViolation(
                f"max_lines={max_lines} out of bounds. Retry with 1 <= max_lines <= {cap}."
            )
        return max_lines

    def filter_dir_entries(self, entries: list[Path]) -> tuple[list[str], int]:
        """Strip denied secret entries and cap directory listings to ``max_dir_entries``."""
        visible: list[str] = []
        for entry in sorted(entries, key=lambda p: p.name.lower()):
            if self._matches_denied_glob(entry.resolve()) is not None:
                continue
            suffix = "/" if entry.is_dir() else ""
            visible.append(f"{entry.name}{suffix}")

        cap = self.config.filesystem.max_dir_entries
        omitted = max(0, len(visible) - cap)
        return visible[:cap], omitted

    def validate_service(self, service: str) -> str:
        """Verify ``service`` is allowlisted and return its mapped systemd unit name."""
        allowed = self.config.services.allowed
        if service not in allowed:
            raise PolicyViolation(
                f"Service '{service}' is not allowlisted. Allowed services: {list(allowed)}."
            )
        return self.config.services.systemd_units.get(service, f"{service}.service")

    def _check_forbidden_query(self, value: str, field_name: str) -> None:
        for pattern in self.config.telemetry.forbidden_query_patterns:
            if pattern in value:
                raise PolicyViolation(
                    f"Forbidden token {pattern!r} detected in {field_name}. "
                    "Remove shell/control characters and retry."
                )

    def validate_loki_query(self, service: str, logql_filter: str, minutes: int) -> None:
        self.validate_service(service)
        max_minutes = self.config.telemetry.max_loki_minutes
        if minutes < 1 or minutes > max_minutes:
            raise PolicyViolation(
                f"minutes={minutes} exceeds allowed window. "
                f"Retry with 1 <= minutes <= {max_minutes}."
            )
        if len(logql_filter) > 512:
            raise PolicyViolation("logql_filter exceeds 512 characters. Narrow the filter.")
        self._check_forbidden_query(logql_filter, "logql_filter")

    def validate_promql(self, promql: str) -> str:
        cleaned = promql.strip()
        if not cleaned:
            raise PolicyViolation("promql query must not be empty.")
        if len(cleaned) > 512:
            raise PolicyViolation("promql query exceeds 512 characters. Simplify the expression.")
        self._check_forbidden_query(cleaned, "promql")
        return cleaned

    def validate_zfs_pool(self, pool: str) -> str:
        cleaned = pool.strip()
        allowed = self.config.zfs.allowed_pools
        if cleaned not in allowed:
            raise PolicyViolation(
                f"ZFS pool '{pool}' is not allowlisted. Allowed pools: {list(allowed)}."
            )
        return cleaned

    def validate_rag_top_k(self, top_k: int) -> int:
        cap = self.config.telemetry.max_rag_top_k
        if top_k < 1 or top_k > cap:
            raise PolicyViolation(
                f"top_k={top_k} out of bounds. Retry with 1 <= top_k <= {cap}."
            )
        return top_k

    def sanitize_and_budget(self, text: str) -> str:
        """Redact secrets, collapse duplicate consecutive lines, and cap character budget."""
        redacted = text
        for regex in self._redaction_regexes:
            redacted = regex.sub("<REDACTED>", redacted)

        # Collapse consecutive identical lines (common in crash-looping Loki traces)
        deduped_lines: list[str] = []
        prev_line: str | None = None
        repeat_count = 0
        for line in redacted.splitlines():
            if line == prev_line:
                repeat_count += 1
                continue
            if repeat_count > 0:
                deduped_lines.append(f"... [previous line repeated {repeat_count} more times]")
                repeat_count = 0
            deduped_lines.append(line)
            prev_line = line
        if repeat_count > 0:
            deduped_lines.append(f"... [previous line repeated {repeat_count} more times]")

        result = "\n".join(deduped_lines)
        budget = self.config.telemetry.max_output_chars
        if len(result) > budget:
            omitted = len(result) - budget
            marker = f"\n... [truncated {omitted} chars to fit {budget}-char output budget]"
            keep = max(0, budget - len(marker))
            result = result[:keep].rstrip() + marker
        return result
