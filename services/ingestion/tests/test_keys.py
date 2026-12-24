import json
import sys

import pytest

from argus_ingestion.keys import hash_key, main


def test_cli_prints_a_config_entry_that_matches_the_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["argus-ingestion-keys", "acme"])

    main()

    key_line, entry_line = capsys.readouterr().out.splitlines()
    key = key_line.rsplit(" ", 1)[1]
    entry = json.loads(entry_line.split(": ", 1)[1])
    assert key.startswith("argus_")
    assert entry == {hash_key(key): "acme"}
