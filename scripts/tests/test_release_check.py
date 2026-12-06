"""Release-check private-string regressions for host-derived identifiers."""

from pathlib import Path

import rl_release


def test_windows_profile_name_is_detected_from_the_host_pattern(tmp_path: Path) -> None:
    (tmp_path / "docs").mkdir()
    leak = "C:" + "\\" + "Users" + "\\ExampleProfile\\private\\notes.txt\n"
    (tmp_path / "docs" / "leak.md").write_text(leak, encoding="utf-8")
    problems = rl_release.check_private_strings(
        ["docs/leak.md"], tmp_path, profile="ExampleProfile"
    )
    assert "docs/leak.md: private pattern windows-profile" in problems
    assert "docs/leak.md: private pattern users-path" in problems


def test_configured_guest_account_is_detected_from_ignored_env_local(
    tmp_path: Path,
) -> None:
    (tmp_path / ".env.local").write_text(
        "QNX_SSH_USER=FixtureGuest\n", encoding="utf-8"
    )
    (tmp_path / "notes.md").write_text(
        "The FixtureGuest account is local.\n", encoding="utf-8"
    )
    problems = rl_release.check_private_strings(
        ["notes.md"], tmp_path, profile=""
    )
    assert "notes.md: private pattern qnx-account" in problems


def test_profile_pattern_does_not_match_a_longer_identifier(tmp_path: Path) -> None:
    (tmp_path / "notes.md").write_text(
        "The ExampleProfileX service is unrelated.\n", encoding="utf-8"
    )
    problems = rl_release.check_private_strings(
        ["notes.md"], tmp_path, profile="ExampleProfile"
    )
    assert problems == []
