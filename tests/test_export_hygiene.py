"""Env comments and vendored exports must not look cleaner than they are."""

import subprocess
from pathlib import Path

from harness import envfile, source_tree

_COMMIT = "a" * 40


def test_unquoted_inline_comment_is_stripped(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text('KEY=abc # note\nQUOTED="abc # note"\nTRAILING="abc" # note\n', encoding="utf-8")
    values = envfile.read_env_file(env)
    assert values["KEY"] == "abc"
    assert "#" in values["QUOTED"]
    assert values["QUOTED"] == "abc # note"
    assert values["TRAILING"] == "abc"


def test_export_without_fingerprint_is_unknown(tmp_path: Path):
    root = _export(tmp_path / "services")
    tree = source_tree.resolve(root)
    assert tree.dirty is None
    assert tree.tag.endswith("-dirty")
    assert source_tree.scope_dirty(tree, "src") is True


def test_one_byte_edit_marks_an_export_dirty(tmp_path: Path):
    root = _export(tmp_path / "services")
    digest = source_tree.export_fingerprint(root)
    (root / source_tree.SOURCE_TREE_FILE).write_text(digest + "\n", encoding="utf-8")
    assert source_tree.resolve(root).dirty is False

    target = root / "src" / "app.txt"
    original = target.read_bytes()
    target.write_bytes(original[:-1] + b"y")
    try:
        assert source_tree.resolve(root).dirty is True
    finally:
        target.write_bytes(original)
    assert source_tree.resolve(root).dirty is False


def test_unknown_export_is_not_served_from_the_view_cache(tmp_path: Path, monkeypatch):
    root = _export(tmp_path / "services")
    views = tmp_path / "views"
    monkeypatch.setattr(source_tree, "VIEWS_DIR", views)
    first = source_tree.repository(source_tree.resolve(root))
    marker = first / "src" / "from-cache.txt"
    marker.write_text("stale", encoding="utf-8")
    second = source_tree.repository(source_tree.resolve(root))
    assert not (second / "src" / "from-cache.txt").exists()
    assert (second / "src" / "app.txt").read_text(encoding="utf-8") == "hello\n"


def test_gitignore_does_not_hide_the_vendored_tree():
    root = Path(__file__).resolve().parents[1]
    tracked = root / "third_party" / "sregym" / "LICENSE.txt"
    completed = subprocess.run(
        ["git", "check-ignore", "-v", "--no-index", "--", str(tracked)],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode != 0
    assert "/third_party" not in completed.stdout
    cache = subprocess.run(
        ["git", "check-ignore", "-v", "--no-index", "--", ".venv/lib"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ".venv/" in cache.stdout


def _export(root: Path) -> Path:
    root.mkdir()
    (root / source_tree.SOURCE_COMMIT_FILE).write_text(_COMMIT + "\n", encoding="utf-8")
    source = root / "src"
    source.mkdir()
    (source / "app.txt").write_text("hello\n", encoding="utf-8")
    return root
