import pytest

from omega import artifacts, tools
from omega.llm import images


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "DIR", tmp_path)
    monkeypatch.setattr(tools, "SESSION_ID", "s1")


def test_big_result_becomes_a_preview_that_names_a_searchable_file():
    text = "x" * 30_000 + "NEEDLE"
    shown = artifacts.offload_if_large(text, "s1")
    assert len(shown) < 5_000 and "NEEDLE" in shown
    offloaded, artifact_id = tools.offload_info(shown)
    assert offloaded and artifact_id
    assert str(artifacts.path("s1", artifact_id)) in shown
    assert artifacts.path("s1", artifact_id).read_text() == text


def test_pages_join_back_into_the_whole():
    artifact_id = artifacts.save("s1", "abcdefghij")
    assert artifacts.fetch("s1", artifact_id, 0, 4) == "abcd\n[chars 0-4 of 10; next_offset=4]"
    assert artifacts.fetch("s1", artifact_id, 4, 100) == "efghij\n[end]"
    assert artifacts.fetch("s1", "deadbeef").startswith("error:")


def test_update_keeps_the_title():
    artifact_id = artifacts.save("s1", "v1", title="Plan", kind="authored")
    artifacts.update("s1", artifact_id, "version two")
    row, = artifacts.list_artifacts("s1")
    assert (row["title"], row["kind"], row["size"]) == ("Plan", "authored", 11)


def test_only_images_omega_stored_are_ever_sent(tmp_path_factory):
    stored = artifacts.keep_image(b"png-bytes", ".png")
    assert images.find(stored)[0][0] == "image/png"
    outside = tmp_path_factory.mktemp("elsewhere") / "private.png"
    outside.write_bytes(b"secret")
    assert images.find(f"[image {outside}]") == []
