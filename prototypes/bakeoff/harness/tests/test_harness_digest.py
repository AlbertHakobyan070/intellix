"""digest_tree and compare."""
import hashlib

from harness.digest import DigestDiff, canonical, compare, digest_tree


def _tree(root, files):
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def test_digest_tree_is_sorted_relative_posix_sha256(tmp_path):
    _tree(tmp_path, {"b.json": b"2", "a/z.json": b"1", "a/a.json": b"3"})
    d = digest_tree(tmp_path)
    assert list(d) == ["a/a.json", "a/z.json", "b.json"]
    assert d["b.json"] == hashlib.sha256(b"2").hexdigest()


def test_missing_or_empty_root_is_an_empty_tree(tmp_path):
    assert digest_tree(tmp_path / "nope") == {} == digest_tree(tmp_path)


def test_compare_equal_and_each_kind_of_difference(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    _tree(a, {"x": b"1", "y": b"2", "only_a": b"3"})
    _tree(b, {"x": b"1", "y": b"CHANGED", "only_b": b"4"})
    assert compare(digest_tree(a), digest_tree(a)) == DigestDiff(True, [], [], [])
    assert compare(digest_tree(a), digest_tree(b)) == DigestDiff(False, ["only_a"], ["only_b"], ["y"])


def test_canonical_is_sorted_compact_ascii():
    assert canonical({"b": 1, "a": ["é", {"d": 1, "c": 2}]}) == '{"a":["\\u00e9",{"c":2,"d":1}],"b":1}'
