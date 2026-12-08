import pytest

from backend.services.media.errors import InvalidIdentifier, UnsafeInput, UnsupportedSignature
from backend.services.media.models import ContainerClass
from backend.services.media.safety import check_client_filename, safe_join, validate_project_id, validate_video_id
from backend.services.media.signatures import sniff_container


def test_filename_path_components_are_dropped():
    name = check_client_filename("../../etc/passwd.mp4")
    assert name.display_name == "passwd.mp4" and name.extension == ".mp4"


@pytest.mark.parametrize("raw", ["http://x/a.mp4", "file:///etc/passwd", "list.m3u8", "a.ffconcat", "notes.txt"])
def test_url_and_playlist_names_rejected(raw):
    with pytest.raises(UnsafeInput):
        check_client_filename(raw)


@pytest.mark.parametrize("bad", ["", "../x", "a/b", "x" * 65, "a b"])
def test_project_id_rejects(bad):
    with pytest.raises(InvalidIdentifier):
        validate_project_id(bad)


def test_video_id_format():
    assert validate_video_id("vid_" + "a" * 32)
    with pytest.raises(InvalidIdentifier):
        validate_video_id("vid_xyz")


def test_safe_join_blocks_escape(tmp_path):
    with pytest.raises(InvalidIdentifier):
        safe_join(tmp_path, "..", "outside")


def test_sniff_isobmff_matroska():
    assert sniff_container(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16) is ContainerClass.ISOBMFF
    assert sniff_container(b"\x1a\x45\xdf\xa3" + b"\x00" * 16) is ContainerClass.MATROSKA


@pytest.mark.parametrize("head", [b"#EXTM3U\nhttp://x", b"ffconcat version 1.0", b"  <?xml version='1.0'?>", b"https://evil/x"])
def test_sniff_rejects_playlists(head):
    with pytest.raises(UnsafeInput):
        sniff_container(head)


def test_sniff_rejects_unknown_binary():
    with pytest.raises(UnsupportedSignature):
        sniff_container(b"\x00\x01\x02\x03\x04\x05\x06\x07" * 4)
