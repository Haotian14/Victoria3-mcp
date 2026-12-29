import io
import zipfile

import pytest

from agent import save

HEADER = b"SAV0103a1b2c3d400001234\n"
TEXT = b'date=1836.1.1\nplayed_country={ name="GBR" }\n'


def write(tmp_path, data):
    p = tmp_path / "test.v3"
    p.write_bytes(data)
    return str(p)


def zipped(gamestate, meta=b"date=1836.1.1\n"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("meta", meta)
        z.writestr("gamestate", gamestate)
    return buf.getvalue()


def test_plain_text_save(tmp_path):
    d = save.load(write(tmp_path, HEADER + TEXT))
    assert d["date"] == "1836.1.1"
    assert d["played_country"] == {"name": "GBR"}


def test_zipped_text_save(tmp_path):
    raw = save.read_raw(write(tmp_path, HEADER + zipped(TEXT)))
    assert raw.header.startswith("SAV")
    assert raw.meta.startswith("date=")
    assert "played_country" in raw.gamestate


def test_binary_save_rejected_with_reason(tmp_path):
    binary = bytes([0x01, 0x00, 0x03, 0x00, 0x0c, 0x00]) * 500
    with pytest.raises(save.SaveFormatError, match="debug_mode"):
        save.read_raw(write(tmp_path, HEADER + zipped(binary)))


def test_not_a_save(tmp_path):
    with pytest.raises(save.SaveFormatError, match="SAV"):
        save.read_raw(write(tmp_path, b"hello"))


QING = dict(date="1841.1.1", country="大清", version="1.15.3")
OPENING = HEADER + 'meta_data={\n game_date=1841.1.1\n name="大清"\n version="1.15.3"\n}\n'.encode()


def test_archive_is_independent_and_never_replaces_a_save(tmp_path):
    original = tmp_path / "autosave.v3"
    original.write_bytes(OPENING)
    result = save.archive_autosave(tmp_path, "qing_1841", **QING)
    dest = tmp_path / "v3mcp_qing_1841.v3"
    assert result["ok"] and result["save"] == dest.stem
    assert dest.read_bytes() == OPENING and not dest.samefile(original)
    original.write_bytes(OPENING + b"rotated")
    with pytest.raises(FileExistsError):
        save.archive_autosave(tmp_path, "qing_1841", **QING)
    assert dest.read_bytes() == OPENING


@pytest.mark.parametrize("changes", [{"date": "1840.1.1"}, {"version": "1.13.11"}, {"country": "英国"}])
def test_archive_requires_the_right_campaign_metadata(tmp_path, changes):
    (tmp_path / "autosave.v3").write_bytes(OPENING)
    with pytest.raises(save.SaveFormatError):
        save.archive_autosave(tmp_path, "other", **{**QING, **changes})
    assert not (tmp_path / "v3mcp_other.v3").exists()


@pytest.mark.parametrize("label", ["", "../outside", "a\\b", "x.v3", "x" * 65])
def test_archive_rejects_unsafe_labels(tmp_path, label):
    with pytest.raises(ValueError):
        save.archive_autosave(tmp_path, label, **QING)


def test_archive_refuses_a_rotating_save_and_cleans_its_temp(tmp_path, monkeypatch):
    original = tmp_path / "autosave_exit.v3"
    original.write_bytes(OPENING)
    copy = save.shutil.copyfile

    def rotate(src, dst):
        copy(src, dst)
        original.write_bytes(OPENING + b"new game")

    monkeypatch.setattr(save.shutil, "copyfile", rotate)
    with pytest.raises(save.SaveFormatError):
        save.archive_autosave(tmp_path, "rotated", source="autosave_exit", **QING)
    assert list(tmp_path.iterdir()) == [original]


def test_archive_cannot_overwrite_a_label_claimed_during_copy(tmp_path, monkeypatch):
    original = tmp_path / "autosave.v3"
    original.write_bytes(OPENING)
    dest = tmp_path / "v3mcp_race.v3"
    copy = save.shutil.copyfile

    def concurrent_writer(src, dst):
        copy(src, dst)
        dest.write_bytes(b"another save")

    monkeypatch.setattr(save.shutil, "copyfile", concurrent_writer)
    with pytest.raises(FileExistsError):
        save.archive_autosave(tmp_path, "race", **QING)
    assert dest.read_bytes() == b"another save"
    assert set(tmp_path.iterdir()) == {original, dest}
